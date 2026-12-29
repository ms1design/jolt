"""T07 regressions: services pricing cadence, availability flips, setup push.

Focused coverage for the ticket defects:
- fast metrics ticks do not trigger pricing/FX fetches or cancel in-flight
  pricing; a fresh services snapshot does;
- a services outage flips LLM entities unavailable exactly once with no stale
  available-state write and recovers on the next good scan;
- the setup-time options push is backgrounded (never blocks platform setup),
  logs failures, and retries on the first available snapshot.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant, callback
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.jolt import get_runtime_data
from custom_components.jolt.const import (
    CONF_FX_RATE,
    CONF_LITELLM_ADMIN_KEY,
    CONF_SERVICES_SCAN_INTERVAL,
)
from tests.helpers import HOST, agent_url
from tests.test_economics_entities import (
    ADMIN_KEY,
    PRICE_URL,
    _feed,
    _setup,
    litellm_record,
    model_info_payload,
    vllm_record,
)
from tests.test_entities import OPTIONS, _state
from tests.test_services_ha import (
    _setup_services_entry,
    ollama_record,
    services_payload,
)

SERVICES_OPTIONS_URL = agent_url("/api/v1/services/options")


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 1.0) -> None:
    """Yield to the loop until ``predicate`` is true (bounded)."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_metrics_ticks_do_not_trigger_or_cancel_pricing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Metrics ticks stay out of pricing/FX; only a fresh snapshot triggers."""
    calls: list[str] = []
    started = asyncio.Event()
    release = asyncio.Event()
    completed = asyncio.Event()
    cancelled = False

    async def _price(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        nonlocal cancelled
        calls.append(str(url))
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        completed.set()
        return AiohttpClientMockResponse(
            method="get",
            url=url,
            status=200,
            json=model_info_payload(f"http://{HOST}:6001/v1"),
        )

    aioclient_mock.get(PRICE_URL, side_effect=_price)
    holder: dict[str, Any] = {
        "payload": services_payload(vllm_record(), litellm_record())
    }
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    services = get_runtime_data(entry).services
    assert services is not None

    # The first completed snapshot schedules pricing/FX immediately — an
    # unchanged litellm-only deployment must not stay unpriced forever.
    await asyncio.wait_for(started.wait(), 1.0)
    assert len(calls) == 1

    # Metrics ticks while the pricing request is in flight neither start a
    # second fetch nor cancel the in-flight one.
    for _ in range(3):
        await _feed(hass, entry)
    assert len(calls) == 1
    assert not cancelled
    assert not completed.is_set()

    release.set()
    await asyncio.wait_for(completed.wait(), 1.0)
    await _wait_until(lambda: len(calls) == 1)

    # A fresh services snapshot triggers another pricing fetch.
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await services.async_refresh()
    await _wait_until(lambda: len(calls) == 2)

    holder["payload"] = services_payload(vllm_record(1200.0, 480.0), litellm_record())
    await services.async_refresh()
    await _wait_until(lambda: len(calls) == 3)
    assert not cancelled


async def test_litellm_only_static_scan_prices_once_and_options_reload_rearms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A litellm-only scan (no changing metrics) still prices on setup.

    An unchanged normalized services snapshot must not re-price on every
    scan; a credential/option reload constructs a new setup and re-arms the
    initial pricing fetch.
    """
    calls: list[str] = []

    async def _price(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        calls.append(str(url))
        return AiohttpClientMockResponse(
            method="get",
            url=url,
            status=200,
            json=model_info_payload(f"http://{HOST}:8000/v1"),
        )

    aioclient_mock.get(PRICE_URL, side_effect=_price)
    holder: dict[str, Any] = {"payload": services_payload(litellm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    services = get_runtime_data(entry).services
    assert services is not None
    await _wait_until(lambda: len(calls) == 1)

    # Same litellm-only servers, new last_scan timestamp: normalized equal.
    changed_meta = services_payload(litellm_record())
    changed_meta["meta"]["last_scan"] = "2026-12-29T01:00:00+00:00"
    holder["payload"] = changed_meta
    await services.async_refresh()
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Options reload (new admin key) re-arms the initial pricing fetch.
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_LITELLM_ADMIN_KEY: ADMIN_KEY + "-rotated",
            CONF_FX_RATE: 1.0,
        },
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _wait_until(lambda: len(calls) == 2)


async def test_services_outage_flips_llm_entities_unavailable_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outage flips available false; entities write unavailable exactly once."""
    monkeypatch.setattr(
        "custom_components.jolt.services_entities.SERVICES_GRACE_SECONDS", 0.0
    )
    holder: dict[str, Any] = {
        "payload": services_payload(ollama_record()),
        "status": 200,
    }
    entry = await _setup_services_entry(
        hass,
        aioclient_mock,
        holder,
        options={**OPTIONS, CONF_SERVICES_SCAN_INTERVAL: 30},
    )
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None
    assert services.available

    models = _state(hass, entry, "llm_ollama_11434_models")
    assert models is not None and models.entity_id is not None
    assert models.state == "2"

    events: list[str | None] = []

    @callback
    def _record_state(event: Any) -> None:
        if event.data["entity_id"] != models.entity_id:
            return
        new_state = event.data["new_state"]
        events.append(new_state.state if new_state is not None else None)

    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, _record_state)
    try:
        # Past the 3×interval window, the next failed scan is the flip point.
        freezer.tick(91)
        holder["status"] = 500
        await services.async_refresh()
        await hass.async_block_till_done()

        assert not services.available
        state = _state(hass, entry, "llm_ollama_11434_models")
        assert state is not None and state.state == "unavailable"
        # Exactly one unavailable state write — no stale available-state write.
        assert events == ["unavailable"]

        # Consecutive failures do not re-write state.
        events.clear()
        await services.async_refresh()
        await hass.async_block_till_done()
        assert events == []

        # Recovery flips availability back and renders the fresh snapshot.
        holder["status"] = 200
        events.clear()
        await services.async_refresh()
        await hass.async_block_till_done()
        assert services.available
        recovered = _state(hass, entry, "llm_ollama_11434_models")
        assert recovered is not None and recovered.state == "2"
        assert events == ["2"]
    finally:
        unsub()


async def test_setup_slow_options_push_does_not_block_platform_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A slow options POST never delays platform forwarding."""
    push_started = asyncio.Event()
    release = asyncio.Event()
    completed = asyncio.Event()
    sent: list[Any] = []

    async def _slow_post(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent.append(data)
        push_started.set()
        await release.wait()
        completed.set()
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    aioclient_mock.post(SERVICES_OPTIONS_URL, side_effect=_slow_post)
    holder: dict[str, Any] = {"payload": services_payload(ollama_record())}

    entry = await _setup_services_entry(hass, aioclient_mock, holder)

    assert entry.state is ConfigEntryState.LOADED
    # Platforms were forwarded while the push is still blocked.
    assert _state(hass, entry, "cpu_utilization") is not None
    await asyncio.wait_for(push_started.wait(), 1.0)
    assert not completed.is_set()
    assert sent

    release.set()
    await asyncio.wait_for(completed.wait(), 1.0)


async def test_options_push_failure_logged_and_retried_on_first_snapshot(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Options wait for a snapshot, log failures, and retry on the next one."""
    calls: list[Any] = []
    second_done = asyncio.Event()

    async def _post(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        calls.append(data)
        if len(calls) == 1:
            return AiohttpClientMockResponse(
                method="post", url=url, status=500, json={}
            )
        second_done.set()
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    aioclient_mock.post(SERVICES_OPTIONS_URL, side_effect=_post)
    holder: dict[str, Any] = {
        "payload": services_payload(ollama_record()),
        "status": 500,
    }
    with caplog.at_level(logging.WARNING):
        entry = await _setup_services_entry(hass, aioclient_mock, holder)
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None
    assert services.data is None
    assert entry.state is ConfigEntryState.LOADED
    assert calls == []  # no snapshot yet — the push waits for one

    # The first available snapshot receives the options attempt; its failure
    # is logged and retried on the next fresh snapshot.
    holder["status"] = 200
    await services.async_refresh()
    await hass.async_block_till_done()
    await _wait_until(
        lambda: any(
            "services options push failed" in record.getMessage()
            for record in caplog.records
        )
    )
    assert len(calls) == 1

    await services.async_refresh()
    await hass.async_block_till_done()
    await asyncio.wait_for(second_done.wait(), 1.0)
    assert len(calls) == 2


async def test_services_scan_interval_reaches_agent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """HA ``services_scan_interval`` is pushed as the agent's ``interval``."""
    sent: list[Any] = []

    async def _post(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent.append(data)
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    aioclient_mock.post(SERVICES_OPTIONS_URL, side_effect=_post)
    holder: dict[str, Any] = {"payload": services_payload(ollama_record())}
    await _setup_services_entry(
        hass,
        aioclient_mock,
        holder,
        options={**OPTIONS, CONF_SERVICES_SCAN_INTERVAL: 30},
    )
    await _wait_until(lambda: bool(sent))
    body = sent[-1]
    if isinstance(body, (str, bytes)):
        body = json.loads(body)
    assert body["services"]["interval"] == 30.0
