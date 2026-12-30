"""T11 regressions: single reload owner in config flows + invalid /identity JSON."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import (
    API_V1_PREFIX,
    CONF_CLUSTER_FORCE_SOLO,
    DOMAIN,
    EVENTS_ENDPOINT,
    IDENTITY_ENDPOINT,
    PING_ENDPOINT,
    SERVICES_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
    STATUS_ENDPOINT,
)
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    HOST,
    PORT,
    TOKEN,
    agent_url,
    valid_status_payload,
)
from tests.test_cluster_ha import (
    DEVICE_ID_A,
    DEVICE_ID_B,
    HOST_A,
    HOST_B,
    confirmed_pair,
    setup_host,
)

ROTATED_TOKEN = "rotated-token-value"
NEW_HOST = "192.0.2.77"
NEW_PORT = 8721
REANNOUNCE_HOST = "192.168.1.77"
REANNOUNCE_PORT = 8721
OPTIONS: dict[str, Any] = {"mode": "poll", "interval": 60}


def _mock_host(
    aioclient_mock: AiohttpClientMocker,
    host: str = HOST,
    port: int = PORT,
    *,
    device_id: str = DEVICE_ID,
) -> None:
    """Ping/identity/status/services/events mocks for one host."""
    base = f"http://{host}:{port}"
    aioclient_mock.get(
        f"{base}{PING_ENDPOINT}",
        json={"ok": True, "agent": "0.1.0", "device_id": device_id},
    )
    aioclient_mock.get(
        f"{base}{IDENTITY_ENDPOINT}", json={"device_id": device_id, "rev": 0}
    )
    aioclient_mock.get(f"{base}{STATUS_ENDPOINT}", json=valid_status_payload())
    aioclient_mock.get(f"{base}{EVENTS_ENDPOINT}", params={"interval": "2.0"}, data=b"")
    aioclient_mock.get(f"{base}{SERVICES_ENDPOINT}", json={"servers": [], "meta": {}})
    aioclient_mock.post(
        f"{base}{SERVICES_OPTIONS_ENDPOINT}", json={"servers": [], "meta": {}}
    )
    aioclient_mock.get(
        f"{base}{API_V1_PREFIX}/control/jetson_clocks", json={"boot": False}
    )


async def _setup_loaded_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *,
    host: str = HOST,
    port: int = PORT,
    token: str = TOKEN,
) -> MockConfigEntry:
    """A loaded poll-mode entry with full agent mocks."""
    _mock_host(aioclient_mock, host, port)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        title="Jetson test",
        data={
            **ENTRY_DATA,
            CONF_HOST: host,
            CONF_PORT: port,
            CONF_TOKEN: token,
        },
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _count_reload_calls(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """Record every scheduled reload without running it (double-trigger guard)."""
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    return reloads


def _count_reload_cycles(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], list[str], list[str]]:
    """Record reload calls plus the unload/setup cycles each reload performs."""
    original_reload = hass.config_entries.async_reload
    original_unload = hass.config_entries.async_unload
    original_setup = hass.config_entries.async_setup
    reloads: list[str] = []
    unloads: list[str] = []
    setups: list[str] = []

    async def _reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return await original_reload(entry_id)

    async def _unload(entry_id: str, *args: Any, **kwargs: Any) -> bool:
        unloads.append(entry_id)
        return await original_unload(entry_id, *args, **kwargs)

    async def _setup(entry_id: str, *args: Any, **kwargs: Any) -> bool:
        setups.append(entry_id)
        return await original_setup(entry_id, *args, **kwargs)

    monkeypatch.setattr(hass.config_entries, "async_reload", _reload)
    monkeypatch.setattr(hass.config_entries, "async_unload", _unload)
    monkeypatch.setattr(hass.config_entries, "async_setup", _setup)
    return reloads, unloads, setups


async def test_reauth_triggers_exactly_one_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reauth updates the entry and reloads through one path only."""
    entry = await _setup_loaded_entry(hass, aioclient_mock, token="old-token")
    reloads = _count_reload_calls(hass, monkeypatch)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: ROTATED_TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id]
    assert entry.data[CONF_TOKEN] == ROTATED_TOKEN
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_unchanged_token_triggers_exactly_one_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rotation-grace reauth with the stored token still reloads once."""
    entry = await _setup_loaded_entry(hass, aioclient_mock)
    reloads = _count_reload_calls(hass, monkeypatch)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id]
    assert entry.data[CONF_TOKEN] == TOKEN


async def test_reconfigure_triggers_exactly_one_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconfigure moves the entry and reloads through one path only."""
    entry = await _setup_loaded_entry(hass, aioclient_mock)
    _mock_host(aioclient_mock, NEW_HOST, NEW_PORT)
    reloads = _count_reload_calls(hass, monkeypatch)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: NEW_HOST, CONF_PORT: NEW_PORT, CONF_TOKEN: ""},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id]
    assert entry.data[CONF_HOST] == NEW_HOST
    assert entry.data[CONF_PORT] == NEW_PORT
    assert entry.state is ConfigEntryState.LOADED


async def test_zeroconf_reannounce_triggers_exactly_one_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured entry re-announcing elsewhere updates and reloads once."""
    entry = await _setup_loaded_entry(hass, aioclient_mock)
    _mock_host(aioclient_mock, REANNOUNCE_HOST, REANNOUNCE_PORT)
    reloads = _count_reload_calls(hass, monkeypatch)

    info = SimpleNamespace(
        host=REANNOUNCE_HOST,
        port=REANNOUNCE_PORT,
        hostname="agx-orin-dev.local.",
        properties={
            "id": DEVICE_ID,
            "api": str(REANNOUNCE_PORT),
            "board": "NVIDIA Jetson AGX Orin Developer Kit",
        },
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id]
    assert entry.data[CONF_HOST] == REANNOUNCE_HOST
    assert entry.data[CONF_PORT] == REANNOUNCE_PORT
    assert entry.state is ConfigEntryState.LOADED


async def test_options_cluster_confirm_triggers_one_cycle_per_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Options-flow confirm reloads each member once (no double cycle)."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
    )
    reloads, unloads, setups = _count_reload_cycles(hass, monkeypatch)

    result = await hass.config_entries.options.async_init(entry_a.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"cluster": {"cluster_confirm": entry_b.entry_id}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert sorted(reloads) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert sorted(unloads) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert sorted(setups) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED


async def test_options_force_solo_triggers_one_cycle_per_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Options-flow disband reloads each member once (no double cycle)."""
    entry_a, entry_b, _group = await confirmed_pair(hass, aioclient_mock)
    reloads, unloads, setups = _count_reload_cycles(hass, monkeypatch)

    result = await hass.config_entries.options.async_init(entry_a.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"advanced": {CONF_CLUSTER_FORCE_SOLO: True}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert sorted(reloads) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert sorted(unloads) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert sorted(setups) == sorted([entry_a.entry_id, entry_b.entry_id])
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        pytest.param(
            b'{"device_id": }',
            {"Content-Type": "application/json"},
            id="malformed-json",
        ),
        pytest.param(
            b"<html>502 Bad Gateway</html>",
            {"Content-Type": "text/html"},
            id="non-json-body",
        ),
        pytest.param(
            b'{"device_id": "3f2a1b9c7d4e5f60"',
            {"Content-Type": "application/json"},
            id="truncated-body",
        ),
    ],
)
async def test_invalid_identity_json_returns_cannot_connect(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    body: bytes,
    headers: dict[str, str],
) -> None:
    """Malformed/non-JSON/truncated /identity never escapes the flow."""
    aioclient_mock.get(
        agent_url(PING_ENDPOINT),
        json={"ok": True, "agent": "0.1.0", "device_id": DEVICE_ID},
    )
    aioclient_mock.get(
        agent_url(IDENTITY_ENDPOINT),
        data=body,
        headers=headers,
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: HOST, CONF_PORT: PORT, CONF_TOKEN: TOKEN},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_invalid_identity_json_zeroconf_confirm_reports_cannot_connect(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A malformed /identity reported on discovery confirm surfaces cannot_connect."""
    aioclient_mock.get(
        agent_url(PING_ENDPOINT),
        json={"ok": True, "agent": "0.1.0", "device_id": DEVICE_ID},
    )
    aioclient_mock.get(
        agent_url(IDENTITY_ENDPOINT),
        data=b'{"device_id": ',
        headers={"Content-Type": "application/json"},
    )
    info = SimpleNamespace(
        host=HOST,
        port=PORT,
        hostname="agx-orin-dev.local.",
        properties={
            "id": DEVICE_ID,
            "api": str(PORT),
            "board": "NVIDIA Jetson AGX Orin Developer Kit",
            "tk": TOKEN,
        },
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: HOST, CONF_PORT: PORT, CONF_TOKEN: TOKEN},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
