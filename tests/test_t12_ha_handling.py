"""T12: diagnostics redaction, poll bounds, non-blocking switch seed, sensor sync."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.jolt import diagnostics as diagnostics_module
from custom_components.jolt.api import JetsonApi
from custom_components.jolt.const import (
    API_V1_PREFIX,
    DOMAIN,
    IDENTITY_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
)
from custom_components.jolt.coordinator import resolve_interval
from custom_components.jolt.diagnostics import async_get_config_entry_diagnostics
from custom_components.jolt.sensor_base import JetsonSensor
from custom_components.jolt.transport import AgentSnapshot, parse_status_payload
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, ENTRY_DATA, STATUS_URL, TOKEN, agent_url
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    OPTIONS,
    _entity_id,
    _setup_entry,
    _state,
    full_jtop_status_payload,
)


def test_poll_interval_bounds_and_non_finite_defaults() -> None:
    """The poll resolver is finite, bounded, and falls back on garbage."""
    assert resolve_interval({"mode": "poll", "interval": float("nan")}) == 5.0
    assert resolve_interval({"mode": "poll", "interval": float("inf")}) == 5.0
    assert resolve_interval({"mode": "poll", "interval": float("-inf")}) == 5.0
    assert resolve_interval({"mode": "poll", "interval": -3}) == 2.0
    assert resolve_interval({"mode": "poll", "interval": 1}) == 2.0
    assert resolve_interval({"mode": "poll", "interval": 100000}) == 3600.0
    assert resolve_interval({"mode": "poll", "interval": "abc"}) == 5.0
    assert resolve_interval({"mode": "poll", "interval": "inf"}) == 5.0


async def test_diagnostics_redacts_identity_and_snapshot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Secrets in runtime identity and the coordinator payload are masked."""
    identity_payload: dict[str, Any] = {
        **IDENTITY_PAYLOAD,
        "token": "identity-token-secret",
        "serial": "SERIAL-SECRET",
        "hostname": "private-host",
        "api_key": "identity-api-key",
        "access_token": "variant-identity-token",
        "client_secret": "variant-client-secret",
        "bearer": "variant-bearer",
        "credentials": {"password": "nested-password"},
    }
    snapshot = AgentSnapshot(
        agent="0.1.0",
        device_id=DEVICE_ID,
        uptime=3600.5,
        interval=1.0,
        capabilities={"providers": ["jtop"]},
        sections={
            "stats": {
                "token": "snapshot-token",
                "password": "snapshot-pw",
                "access_token": "snapshot-access-token",
                "client_secret": "snapshot-client-secret",
                "Authorization": "Bearer snapshot-bearer",
                "benign": "keep-me",
            },
            "board": {
                "hostname": "snapshot-host",
                "serial": "snapshot-serial",
                "model": "NVIDIA Keep Model",
            },
            "cpu": {"total": {"user": 12.5}},
        },
        errors={},
    )

    async def _get_json(self: Any, path: str, *, params: Any = None) -> Any:
        if path == IDENTITY_ENDPOINT:
            return identity_payload
        if path.endswith("/control/jetson_clocks"):
            return {"boot": False}
        return {}

    entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        options={"mode": "poll", "interval": 60, "litellm_admin_key": "sk-admin"},
    )
    entry.add_to_hass(hass)
    with (
        patch.object(
            PollTransport, "update_snapshot", AsyncMock(return_value=snapshot)
        ),
        patch.object(JetsonApi, "get_json", _get_json),
        patch.object(JetsonApi, "post_services_options", AsyncMock(return_value={})),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diag)
    for secret in (
        "identity-token-secret",
        "SERIAL-SECRET",
        "private-host",
        "identity-api-key",
        "variant-identity-token",
        "variant-client-secret",
        "variant-bearer",
        "nested-password",
        "snapshot-token",
        "snapshot-pw",
        "snapshot-access-token",
        "snapshot-client-secret",
        "snapshot-bearer",
        "snapshot-host",
        "snapshot-serial",
        TOKEN,
        "sk-admin",
    ):
        assert secret not in text, secret
    assert diag["coordinator"]["device_id"] == DEVICE_ID
    assert diag["coordinator"]["sections"]["cpu"] == {"total": {"user": 12.5}}
    assert diag["coordinator"]["sections"]["stats"]["benign"] == "keep-me"
    assert diag["coordinator"]["sections"]["board"]["model"] == "NVIDIA Keep Model"
    assert diag["identity"]["module"] == IDENTITY_PAYLOAD["module"]
    assert not hasattr(diagnostics_module, "SNAPSHOT_MAX_SECTIONS")


async def test_slow_boot_flag_fetch_does_not_block_switch_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Platform setup returns while the boot-flag request is still pending."""
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, json=full_jtop_status_payload())
    aioclient_mock.post(
        agent_url(SERVICES_OPTIONS_ENDPOINT), json={"servers": [], "meta": {}}
    )
    entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title="Jetson test",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    fetched = asyncio.Event()
    release = asyncio.Event()

    async def _slow_fetch(runtime: Any) -> bool | None:
        fetched.set()
        await release.wait()
        return True

    with patch(
        "custom_components.jolt.switch._async_fetch_boot_flag",
        new=_slow_fetch,
    ):
        assert await asyncio.wait_for(
            hass.config_entries.async_setup(entry.entry_id), timeout=2.0
        )
        assert not release.is_set()
        release.set()
        await hass.async_block_till_done()

    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None
    assert state.state == "on"


async def test_offline_boot_flag_fetch_retries_on_coordinator_update(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failed fetch leaves the switch unknown and a later tick fills it."""
    calls = 0

    async def _fetch(runtime: Any) -> bool | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else True

    with patch("custom_components.jolt.switch._async_fetch_boot_flag", new=_fetch):
        entry = await _setup_entry(
            hass,
            aioclient_mock,
            status_payload=full_jtop_status_payload(),
            identity_payload=IDENTITY_PAYLOAD,
            options=OPTIONS,
        )
        state = _state(hass, entry, "jetson_clocks_on_boot")
        assert state is not None and state.state == "unknown"
        assert calls == 1

        coordinator = entry.runtime_data.coordinator
        coordinator.async_set_updated_data(
            parse_status_payload(full_jtop_status_payload())
        )
        await hass.async_block_till_done()

    assert calls == 2
    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None and state.state == "on"


async def test_boot_flag_retry_backoff_bounds_requests(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Repeated failures back off instead of issuing one GET per tick."""
    fetch = AsyncMock(return_value=None)
    with patch("custom_components.jolt.switch._async_fetch_boot_flag", new=fetch):
        entry = await _setup_entry(
            hass,
            aioclient_mock,
            status_payload=full_jtop_status_payload(),
            identity_payload=IDENTITY_PAYLOAD,
            options=OPTIONS,
        )
        coordinator = entry.runtime_data.coordinator
        assert coordinator.data is not None
        assert fetch.await_count == 1
        for _ in range(10):
            coordinator.async_set_updated_data(replace(coordinator.data))
            await hass.async_block_till_done()

    assert 2 <= fetch.await_count <= 5


async def test_boot_flag_command_ack_detaches_refresh_listener(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A command ack settles the flag and removes the coordinator listener."""
    fetch = AsyncMock(return_value=None)
    with patch("custom_components.jolt.switch._async_fetch_boot_flag", new=fetch):
        entry = await _setup_entry(
            hass,
            aioclient_mock,
            status_payload=full_jtop_status_payload(),
            identity_payload=IDENTITY_PAYLOAD,
            options=OPTIONS,
        )
        coordinator = entry.runtime_data.coordinator
        assert coordinator.data is not None
        entity_id = _entity_id(hass, entry, "jetson_clocks_on_boot")
        assert entity_id is not None
        listeners_before = len(coordinator._sample_listeners)

        aioclient_mock.post(
            agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"),
            status=202,
            json={
                "accepted": True,
                "control": "jetson_clocks",
                "request_id": None,
                "journal_id": "test",
                "enabled": False,
                "boot": True,
            },
        )
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True
        )
        await hass.async_block_till_done()

        assert len(coordinator._sample_listeners) == listeners_before - 1
        coordinator.async_set_updated_data(replace(coordinator.data))
        await hass.async_block_till_done()
        assert fetch.await_count == 1

    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None and state.state == "on"


async def test_sensor_sync_steady_tick_reuses_existing_objects(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, monkeypatch: Any
) -> None:
    """A coordinator tick reuses entities and refreshes served values."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=IDENTITY_PAYLOAD,
        options=OPTIONS,
    )
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data is not None
    existing_uptime_id = _entity_id(hass, entry, "uptime")
    existing_cpu_id = _entity_id(hass, entry, "cpu_utilization")
    assert existing_uptime_id is not None
    assert existing_cpu_id is not None
    before_uptime = _state(hass, entry, "uptime")
    assert before_uptime is not None and before_uptime.state == "5100.0"

    created: list[str] = []
    original_init = JetsonSensor.__init__

    def _counting_init(self: Any, *args: Any, **kwargs: Any) -> None:
        created.append(type(self).__name__)
        original_init(self, *args, **kwargs)

    snapshot = coordinator.data
    sections = dict(snapshot.sections)
    stats = dict(sections["stats"])
    stats["uptime"] = 6123.0
    sections["stats"] = stats
    cpu = dict(sections["cpu"])
    cpu["total"] = {**cpu["total"], "user": 99.0}
    sections["cpu"] = cpu
    monkeypatch.setattr(JetsonSensor, "__init__", _counting_init)
    coordinator.async_set_updated_data(
        replace(snapshot, uptime=4000.0, sections=sections)
    )
    await hass.async_block_till_done()

    assert created == []
    assert _entity_id(hass, entry, "uptime") == existing_uptime_id
    assert _entity_id(hass, entry, "cpu_utilization") == existing_cpu_id
    uptime = _state(hass, entry, "uptime")
    assert uptime is not None and uptime.state == "6120.0"
    cpu_state = _state(hass, entry, "cpu_utilization")
    assert cpu_state is not None and cpu_state.state == "99.0"


async def test_reused_disk_sensor_refreshes_from_current_snapshot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A reused disk entity reports the second tick's value and attributes."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=IDENTITY_PAYLOAD,
        options=OPTIONS,
    )
    coordinator = entry.runtime_data.coordinator
    existing_id = _entity_id(hass, entry, "disk_usage")
    assert existing_id is not None
    before = _state(hass, entry, "disk_usage")
    assert before is not None
    assert before.state == "12.7"
    assert "mount" not in before.attributes
    assert coordinator.data is not None

    sections = dict(coordinator.data.sections)
    sections["disk"] = {
        "mounts": [
            {
                "device": "/dev/nvme0n1p1",
                "mount": "/",
                "total_bytes": 100 * 1024**3,
                "used_bytes": 40 * 1024**3,
                "used_percent": 40.0,
            }
        ]
    }
    coordinator.async_set_updated_data(replace(coordinator.data, sections=sections))
    await hass.async_block_till_done()

    assert _entity_id(hass, entry, "disk_usage") == existing_id
    after = _state(hass, entry, "disk_usage")
    assert after is not None
    assert after.state == "40.0"
    assert after.attributes["total_gib"] == 100.0
    assert after.attributes["percent"] == 40.0
    assert after.attributes["mount"] == "/"
