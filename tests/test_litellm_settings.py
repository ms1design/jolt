"""Global LiteLLM connection settings tests.

The shared store (one per hass, domain storage) + the per-entry source
selector: inheritance by default, device overrides, the no-silent-change
migration seeding, persistence, and the pure resolution.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.jolt.const import (
    CONF_LITELLM_ADMIN_KEY,
    CONF_LITELLM_PORT,
    CONF_LITELLM_SOURCE,
    DOMAIN,
    LITELLM_SOURCE_DEVICE,
    LITELLM_SOURCE_GLOBAL,
)
from custom_components.jolt.litellm_settings import (
    EffectiveLitellm,
    LitellmSettings,
    effective_for_entry,
    normalize_source,
    resolve_litellm,
)
from tests.helpers import DEVICE_ID, ENTRY_DATA

# ------------------------------------------------------------ pure resolve --


def test_resolve_default_is_global_and_inherits_the_store() -> None:
    row = resolve_litellm(
        source=None,
        entry_host="192.168.0.100",
        entry_port=None,
        entry_key=None,
        store={"host": "192.168.0.50", "port": 4000, "key": "master"},
    )
    assert row == EffectiveLitellm(
        "192.168.0.50", 4000, "master", LITELLM_SOURCE_GLOBAL
    )


def test_resolve_device_mode_uses_the_entry_fields() -> None:
    row = resolve_litellm(
        source=LITELLM_SOURCE_DEVICE,
        entry_host="192.168.0.100",
        entry_port=8080,
        entry_key="device-key",
        store={"host": "192.168.0.50", "port": 4000, "key": "master"},
    )
    assert row == EffectiveLitellm(
        "192.168.0.100", 8080, "device-key", LITELLM_SOURCE_DEVICE
    )


def test_resolve_store_host_empty_falls_back_to_entry_host() -> None:
    # The common single-device shape: the store carries port/key only,
    # the host defaults to the device itself.
    row = resolve_litellm(
        source=LITELLM_SOURCE_GLOBAL,
        entry_host="192.168.0.100",
        entry_port=None,
        entry_key=None,
        store={"port": 4000, "key": "master"},
    )
    assert row.host == "192.168.0.100"
    assert row.port == 4000


def test_resolve_garbage_degrades_to_defaults() -> None:
    assert normalize_source("turbo") == LITELLM_SOURCE_GLOBAL
    assert normalize_source(3) == LITELLM_SOURCE_GLOBAL
    row = resolve_litellm(
        source="turbo",
        entry_host="h",
        entry_port="8080",  # string port: garbage
        entry_key=None,
        store={"port": 999999, "key": "  "},
    )
    assert row.source == LITELLM_SOURCE_GLOBAL
    assert row.port is None  # out of band
    assert row.key == ""


def test_resolve_integral_float_ports_are_valid() -> None:
    # The options form validates NumberSelector fields as floats and the
    # JSON storage keeps them — integral floats are valid ports.
    row = resolve_litellm(
        source=LITELLM_SOURCE_DEVICE,
        entry_host="h",
        entry_port=8080.0,
        entry_key=None,
        store={},
    )
    assert row.port == 8080
    assert (
        resolve_litellm(
            source=None,
            entry_host="h",
            entry_port=None,
            entry_key=None,
            store={"port": 4000.5},
        ).port
        is None
    )


def test_effective_for_entry_reads_the_entry_options() -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "host": "10.0.0.9"},
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_SOURCE: LITELLM_SOURCE_DEVICE, CONF_LITELLM_PORT: 4001},
    )
    settings = LitellmSettings.__new__(LitellmSettings)  # data-only probe
    settings._data = {"port": 4000, "key": "master"}  # noqa: SLF001 — test seam
    row = effective_for_entry(entry, settings)
    assert row.source == LITELLM_SOURCE_DEVICE
    assert row.port == 4001
    assert row.host == "10.0.0.9"


# ------------------------------------------------------------- the store --


async def test_store_update_persists_and_a_fresh_instance_reads_it(
    hass: HomeAssistant,
) -> None:
    settings = LitellmSettings(hass)
    await settings.async_load()
    assert dict(settings.data) == {}
    await settings.async_update(host="192.168.0.50", port=4000, key="master")
    assert settings.data["port"] == 4000
    # A fresh instance against the SAME storage path reads the saved row.
    fresh = LitellmSettings(hass)
    await fresh.async_load()
    assert fresh.data == {"host": "192.168.0.50", "port": 4000, "key": "master"}


async def test_seed_migration_from_entry_values(hass: HomeAssistant) -> None:
    """An empty store + stored per-entry values = seeded once (no silent
    behavior change); a NON-empty store is never touched."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_PORT: 4000, CONF_LITELLM_ADMIN_KEY: "master"},
    )
    settings = LitellmSettings(hass)
    await settings.async_load()
    await settings.async_seed_from_entry(entry)
    assert settings.data == {"port": 4000, "key": "master"}

    # Second entry: the store is non-empty — seeding changes nothing.
    other = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id="other-id",
        options={CONF_LITELLM_PORT: 5000},
    )
    await settings.async_seed_from_entry(other)
    assert settings.data == {"port": 4000, "key": "master"}


async def test_seed_skips_entries_without_values(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    settings = LitellmSettings(hass)
    await settings.async_load()
    await settings.async_seed_from_entry(entry)
    assert dict(settings.data) == {}


# ------------------------------------------------------- setup integration --


async def test_setup_seeds_then_inherits(
    hass: HomeAssistant, aioclient_mock: Any
) -> None:
    """The setup path: the first entry with stored litellm values seeds the
    shared store; its effective row then resolves from the store (global
    default) with the SAME values — no silent behavior change."""
    from tests.helpers import STATUS_URL, mock_agent, valid_status_payload

    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_PORT: 4000, CONF_LITELLM_ADMIN_KEY: "master"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    runtime = entry.runtime_data
    assert runtime.litellm is not None
    assert runtime.litellm.source == LITELLM_SOURCE_GLOBAL
    assert runtime.litellm.port == 4000  # from the seeded store
    assert runtime.litellm.key == "master"
    assert runtime.litellm.host == ENTRY_DATA["host"]  # store host empty ⇒ entry


async def test_concurrent_async_load_shares_one_load(hass: HomeAssistant) -> None:
    """A second caller waits for the in-flight load instead of seeing {}."""
    settings = LitellmSettings(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    class DelayedStore:
        async def async_load(self) -> dict[str, Any]:
            started.set()
            await release.wait()
            return {"host": "192.168.0.50", "port": 8000, "key": "sk-test"}

        async def async_save(self, _data: dict[str, Any]) -> None:
            pass

    object.__setattr__(settings, "_store", DelayedStore())
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)

    async def resolve() -> EffectiveLitellm:
        await settings.async_load()
        return effective_for_entry(entry, settings)

    first = asyncio.create_task(resolve())
    await started.wait()
    second = asyncio.create_task(resolve())
    await asyncio.sleep(0)
    assert not second.done()
    assert not settings._loaded  # noqa: SLF001 — the seam under test
    assert dict(settings.data) == {}

    release.set()
    rows = await asyncio.gather(first, second)

    expected = EffectiveLitellm("192.168.0.50", 8000, "sk-test", LITELLM_SOURCE_GLOBAL)
    assert rows == [expected, expected]
    assert settings._loaded  # noqa: SLF001 — the seam under test


async def test_failed_load_stays_unloaded_and_is_retryable(
    hass: HomeAssistant,
) -> None:
    """A storage failure leaves the store retryable; the next load succeeds."""
    settings = LitellmSettings(hass)
    attempts = 0

    class FlakyStore:
        async def async_load(self) -> dict[str, Any]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("disk gone")
            return {"host": "192.168.0.50", "port": 8000, "key": "sk-test"}

        async def async_save(self, _data: dict[str, Any]) -> None:
            pass

    object.__setattr__(settings, "_store", FlakyStore())

    await settings.async_load()  # must not raise; defaults stand
    assert not settings._loaded  # noqa: SLF001 — the seam under test
    assert dict(settings.data) == {}

    await settings.async_load()
    assert settings._loaded  # noqa: SLF001 — the seam under test
    assert dict(settings.data) == {
        "host": "192.168.0.50",
        "port": 8000,
        "key": "sk-test",
    }
    assert attempts == 2


async def test_update_waits_for_in_flight_load(hass: HomeAssistant) -> None:
    """An update cannot be overwritten by a load that was already running."""
    settings = LitellmSettings(hass)
    started = asyncio.Event()
    release = asyncio.Event()
    saved: list[dict[str, Any]] = []

    class DelayedStore:
        async def async_load(self) -> dict[str, Any]:
            started.set()
            await release.wait()
            return {"port": 8000, "key": "sk-test"}

        async def async_save(self, data: dict[str, Any]) -> None:
            saved.append(data)

    object.__setattr__(settings, "_store", DelayedStore())
    load = asyncio.create_task(settings.async_load())
    await started.wait()
    update = asyncio.create_task(settings.async_update(host="192.168.0.50"))
    await asyncio.sleep(0)
    assert not update.done()

    release.set()
    await asyncio.gather(load, update)

    assert dict(settings.data) == {
        "host": "192.168.0.50",
        "port": 8000,
        "key": "sk-test",
    }
    assert saved == [{"host": "192.168.0.50", "port": 8000, "key": "sk-test"}]


async def test_seed_waits_for_in_flight_load(hass: HomeAssistant) -> None:
    """Seeding cannot race an in-flight load and overwrite stored values."""
    settings = LitellmSettings(hass)
    started = asyncio.Event()
    release = asyncio.Event()
    saved: list[dict[str, Any]] = []

    class DelayedStore:
        async def async_load(self) -> dict[str, Any]:
            started.set()
            await release.wait()
            return {"port": 8000, "key": "sk-test"}

        async def async_save(self, data: dict[str, Any]) -> None:
            saved.append(data)

    object.__setattr__(settings, "_store", DelayedStore())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_PORT: 4000, CONF_LITELLM_ADMIN_KEY: "device-key"},
    )
    load = asyncio.create_task(settings.async_load())
    await started.wait()
    seed = asyncio.create_task(settings.async_seed_from_entry(entry))
    await asyncio.sleep(0)
    assert not seed.done()

    release.set()
    await asyncio.gather(load, seed)

    assert dict(settings.data) == {"port": 8000, "key": "sk-test"}
    assert saved == []


async def test_two_config_entries_starting_together_get_the_loaded_settings(
    hass: HomeAssistant,
    aioclient_mock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two entries setting up simultaneously both resolve the populated store."""
    from custom_components.jolt.const import (
        CONF_DEVICE_ID,
        EVENTS_ENDPOINT,
        IDENTITY_ENDPOINT,
        PING_ENDPOINT,
        SERVICES_ENDPOINT,
        SERVICES_OPTIONS_ENDPOINT,
        STATUS_ENDPOINT,
    )
    from tests.helpers import PORT, valid_status_payload

    pushed: list[dict[str, Any]] = []

    async def _capture(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        body = json.loads(data) if isinstance(data, (str, bytes)) else data
        pushed.append(body)
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    hosts = [
        ("10.20.0.1", "cafe00000000000a"),
        ("10.20.0.2", "cafe00000000000b"),
    ]
    for host, device_id in hosts:
        base = f"http://{host}:{PORT}"
        status = valid_status_payload()
        status["meta"]["device_id"] = device_id
        aioclient_mock.get(
            f"{base}{PING_ENDPOINT}",
            json={"ok": True, "agent": "0.1.0", "device_id": device_id},
        )
        aioclient_mock.get(
            f"{base}{IDENTITY_ENDPOINT}", json={"device_id": device_id, "rev": 0}
        )
        aioclient_mock.get(f"{base}{STATUS_ENDPOINT}", json=status)
        aioclient_mock.get(
            f"{base}{EVENTS_ENDPOINT}", params={"interval": "1.0"}, data=b""
        )
        aioclient_mock.get(
            f"{base}{SERVICES_ENDPOINT}", json={"servers": [], "meta": {}}
        )
        aioclient_mock.post(f"{base}{SERVICES_OPTIONS_ENDPOINT}", side_effect=_capture)

    settings = LitellmSettings.get(hass)
    release = asyncio.Event()

    class DelayedStore:
        async def async_load(self) -> dict[str, Any]:
            await release.wait()
            return {"host": "192.168.0.50", "port": 8000, "key": "sk-test"}

        async def async_save(self, _data: dict[str, Any]) -> None:
            pass

    object.__setattr__(settings, "_store", DelayedStore())

    calls = 0
    both_loading = asyncio.Event()
    original_load = LitellmSettings.async_load

    async def tracking_load(self: LitellmSettings) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            both_loading.set()
        await original_load(self)

    monkeypatch.setattr(LitellmSettings, "async_load", tracking_load)

    entries = []
    for host, device_id in hosts:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                **ENTRY_DATA,
                "host": host,
                CONF_DEVICE_ID: device_id,
            },
            unique_id=device_id,
        )
        entry.add_to_hass(hass)
        entries.append(entry)

    tasks = [
        asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        for entry in entries
    ]
    await both_loading.wait()
    release.set()
    results = await asyncio.gather(*tasks)
    await hass.async_block_till_done()

    assert all(results)
    expected = EffectiveLitellm("192.168.0.50", 8000, "sk-test", LITELLM_SOURCE_GLOBAL)
    for entry in entries:
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data.litellm == expected

    assert len(pushed) == 2
    assert [p["services"]["litellm_key"] for p in pushed] == ["sk-test", "sk-test"]
    assert [p["services"]["litellm_port"] for p in pushed] == [8000, 8000]


async def test_store_load_and_save_failure_degrade(hass: HomeAssistant) -> None:
    """Storage exceptions degrade to warnings; the memory view stays live."""
    from custom_components.jolt.litellm_settings import LitellmSettings

    settings = LitellmSettings(hass)

    class BrokenStore:
        async def async_load(self):
            raise OSError("disk gone")

        async def async_save(self, _data):
            raise OSError("disk full")

    object.__setattr__(settings, "_store", BrokenStore())

    await settings.async_load()  # must not raise; defaults stand
    settings._loaded = True  # noqa: SLF001 — the seam under test
    await settings.async_update(host="10.0.0.9")  # save fails quietly
    assert settings.data["host"] == "10.0.0.9"  # the memory view lives
