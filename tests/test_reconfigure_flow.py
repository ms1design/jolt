"""The Gold reconfiguration flow: same entry, new address — HA-driven."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.jolt.const import DOMAIN
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    EVENTS_ENDPOINT,
    HOST,
    IDENTITY_ENDPOINT,
    PING_ENDPOINT,
    PORT,
    TOKEN,
    agent_url,
    mock_agent,
)

NEW_HOST = "192.0.2.77"
NEW_PORT = 8721

_FOREIGN_ID = "other-device-0000"


def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    return entry


def _mock_new_host(aioclient_mock: AiohttpClientMocker) -> None:
    """Validate-time probes against the RECONFIGURED address."""
    for path, body in (
        (PING_ENDPOINT, {"ok": True, "agent": "0.1.0", "device_id": DEVICE_ID}),
        (IDENTITY_ENDPOINT, {"device_id": DEVICE_ID, "rev": 0}),
    ):
        aioclient_mock.get(agent_url(path, host=NEW_HOST, port=NEW_PORT), json=body)
    # the reloaded entry's SSE stream reconnects to the new address
    aioclient_mock.get(
        agent_url(EVENTS_ENDPOINT, host=NEW_HOST, port=NEW_PORT),
        params={"interval": "1.0"},
        data=b"",
    )


def _patches():  # noqa: ANN201 — the context-manager tuple
    """The loaded-entry silence: transport + background API mocked."""
    return (
        patch.object(PollTransport, "update_snapshot", AsyncMock(return_value=None)),
        patch("custom_components.jolt.JetsonApi.get_json", AsyncMock(return_value={})),
        patch(
            "custom_components.jolt.JetsonApi.post_services_options",
            AsyncMock(return_value={}),
        ),
    )


async def test_reconfigure_updates_address(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = _setup_entry(hass)
    mock_agent(aioclient_mock)
    _mock_new_host(aioclient_mock)

    p1, p2, p3 = _patches()
    with p1, p2, p3:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            # the token field left empty — the stored one keeps serving
            {"host": NEW_HOST, "port": NEW_PORT, "token": ""},
        )
        await hass.async_block_till_done()  # the reload is scheduled

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == NEW_HOST
    assert entry.data["port"] == NEW_PORT
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure_rejects_foreign_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = _setup_entry(hass)
    mock_agent(aioclient_mock)

    p1, p2, p3 = _patches()
    with p1, p2, p3:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # the re-validate answers with a FOREIGN device
        aioclient_mock.clear_requests()
        mock_agent(aioclient_mock, device_id=_FOREIGN_ID)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": HOST, "port": PORT, "token": TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "different_device"}
