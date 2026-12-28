"""Diagnostics: the Platinum criterion — redacted, standard-hook shaped."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.jolt.const import CONF_MODE, MODE_POLL
from custom_components.jolt.diagnostics import async_get_config_entry_diagnostics
from custom_components.jolt.transport import AgentSnapshot
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, ENTRY_DATA, TOKEN

_SNAPSHOT = AgentSnapshot(
    agent="0.1.0",
    device_id=DEVICE_ID,
    uptime=3600.5,
    interval=1.0,
    capabilities={"providers": ["jtop"]},
    sections={"cpu": {"total": {"user": 12.5}}},
    errors={},
)


async def test_diagnostics_redacts_token_and_carries_snapshot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry: MockConfigEntry = MockConfigEntry(
        domain="jolt",
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        options={CONF_MODE: MODE_POLL, "litellm_admin_key": "sk-admin-123"},
    )
    entry.add_to_hass(hass)

    with (
        patch.object(
            PollTransport, "update_snapshot", AsyncMock(return_value=_SNAPSHOT)
        ),
        patch("custom_components.jolt.JetsonApi.get_json", AsyncMock(return_value={})),
        patch(
            "custom_components.jolt.JetsonApi.post_services_options",
            AsyncMock(return_value={}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, entry)

    entry_block = diag["entry"]
    # the token never leaks verbatim — async_redact_data masks the value
    assert TOKEN not in str(entry_block["data"][CONF_TOKEN])
    # the LiteLLM admin key rides in options — masked like the token
    assert "sk-admin-123" not in str(entry_block["options"]["litellm_admin_key"])
    assert entry_block["state"] == ConfigEntryState.LOADED.value
    assert entry_block["domain"] == "jolt"

    # the runtime block names the target without credentials
    assert diag["runtime"]["device_id"] == ENTRY_DATA["device_id"]

    # the coordinator payload rides along (the point of a support dump)
    assert diag["coordinator"]["device_id"] == DEVICE_ID
    assert diag["coordinator"]["sections"]["cpu"] == {"total": {"user": 12.5}}


async def test_diagnostics_degrades_on_unloaded_entry(hass: HomeAssistant) -> None:
    """No runtime (never set up) — empty coordinator block, no crash."""
    entry = MockConfigEntry(domain="jolt", data=dict(ENTRY_DATA), unique_id=DEVICE_ID)
    entry.add_to_hass(hass)

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["coordinator"] == {}
    assert diag["entry"]["state"] == ConfigEntryState.NOT_LOADED.value
