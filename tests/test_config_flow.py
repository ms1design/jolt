"""Tests for the Jetson config flow."""

from __future__ import annotations

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.config_flow import USER_SCHEMA, build_entry_title
from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    DEFAULT_PORT,
    DOMAIN,
)
from tests.helpers import DEVICE_ID, HOST, PORT, TOKEN, mock_agent


async def _start_user_flow(hass: HomeAssistant) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def _submit(hass: HomeAssistant, flow_id: str) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_HOST: HOST, CONF_PORT: PORT, CONF_TOKEN: TOKEN},
    )


async def test_user_flow_success(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Valid host/port/token creates an entry keyed by the agent device_id.

    the title is the ESPHome-style ``Name <ID8>`` — the identity
    ``module`` (the device-registry name source) plus the first 8 hex
    characters of the device id, uppercased.
    """
    mock_agent(aioclient_mock, identity_module="NVIDIA Jetson AGX Thor (Developer kit)")

    result = await _start_user_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await _submit(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NVIDIA Jetson AGX Thor (Developer kit) 3F2A1B9C"
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: TOKEN,
        CONF_DEVICE_ID: DEVICE_ID,
    }
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID)
    assert entry is not None
    assert entry.data == result["data"]


@pytest.mark.parametrize(
    ("identity", "device_id", "expected"),
    [
        # module wins over model (the device-registry name chain).
        (
            {"module": "Jetson AGX Thor", "model": "PGX60-100"},
            "f1b2c11a-fd7e-41f9-a038-30e4268ace7f",
            "Jetson AGX Thor F1B2C11A",
        ),
        # an empty module falls through to the model.
        ({"module": "", "model": "DGX Spark"}, "abcdef0123", "DGX Spark ABCDEF01"),
        # degraded identity: the Jetson prefix keeps the title unique-ish.
        ({"rev": 0}, "3f2a1b9c7d4e5f60", "Jetson 3F2A1B9C"),
        # hex filtering: dash-separated ids yield their first 8 hex chars.
        ({"module": "X"}, "01234567-89ab-cdef-0123", "X 01234567"),
        # non-string payload values never crash the flow.
        ({"module": 7, "model": ["nope"]}, "abcd", "Jetson ABCD"),
    ],
)
def test_build_entry_title(identity: dict, device_id: str, expected: str) -> None:
    """``Name <ID8>``: identity name + stable hex suffix."""
    assert build_entry_title(identity, device_id) == expected
    # Stable, never random: the same identity always renders the same title.
    assert build_entry_title(identity, device_id) == expected


def test_user_schema_default_port() -> None:
    """The form schema ships the installer's default port (8720)."""
    validated = USER_SCHEMA({CONF_HOST: HOST, CONF_TOKEN: TOKEN})
    assert validated[CONF_PORT] == DEFAULT_PORT


def test_user_schema_token_is_a_secret_field() -> None:
    """The manual-add token renders as a Secret (password)
    field — one contract for the whole flow (zeroconf/reauth already did)."""
    from homeassistant.helpers.selector import TextSelector, TextSelectorType

    field = next(
        value
        for key, value in USER_SCHEMA.schema.items()
        if getattr(key, "schema", None) == CONF_TOKEN
    )
    assert isinstance(field, TextSelector)
    # TextSelector normalizes its config to a dict (HA 2025.1 selector API).
    assert field.config["type"] == TextSelectorType.PASSWORD


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A refused connection reports cannot_connect and keeps the flow alive."""
    mock_agent(aioclient_mock, ping_exc=aiohttp.ClientConnectionError())

    result = await _start_user_flow(hass)
    result = await _submit(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_invalid_auth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 401 from the ping endpoint reports invalid_auth."""
    mock_agent(aioclient_mock, ping_status=401)

    result = await _start_user_flow(hass)
    result = await _submit(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_duplicate_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An agent already configured (same device_id) aborts the flow."""
    mock_agent(aioclient_mock)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: DEVICE_ID,
        },
    ).add_to_hass(hass)

    result = await _start_user_flow(hass)
    result = await _submit(hass, result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def test_option_parser_guards() -> None:
    """The option coercers refuse noise, clamp ranges, never raise."""
    from types import SimpleNamespace

    from custom_components.jolt.config_flow import (  # noqa: F401 — re-exported const
        DEFAULT_PORT,
        _discovery_port,
        _entity_id_default,
        _number,
        _optional_number,
        _optional_port,
    )
    from custom_components.jolt.const import TXT_KEY_API

    info = SimpleNamespace(port=None)
    assert _discovery_port(info, {}) == DEFAULT_PORT
    assert _discovery_port(info, {TXT_KEY_API: "junk"}) == DEFAULT_PORT
    assert _discovery_port(info, {TXT_KEY_API: "9000"}) == 9000

    huge = 10**400
    assert _number({"k": "junk"}, "k", 5.0, 0, 10) == 5.0
    assert _number({"k": float("nan")}, "k", 5.0, 0, 10) == 5.0
    assert _number({"k": 99}, "k", 5.0, 0, 10) == 10.0
    assert _number({"k": huge}, "k", 5.0, 0, 10) == 5.0

    assert _entity_id_default({"k": 42}, "k") is None

    assert _optional_number({}, "k") is None
    assert _optional_number({"k": "junk"}, "k") is None
    assert _optional_number({"k": -1}, "k") is None
    assert _optional_number({"k": float("inf")}, "k") is None
    assert _optional_number({"k": huge}, "k") is None
    assert _optional_number({"k": 3.5}, "k") == 3.5

    assert _optional_port({"k": True}, "k") is None  # bool is not a port
    assert _optional_port({"k": 70000}, "k") is None
    assert _optional_port({"k": 8080.5}, "k") is None
    assert _optional_port({"k": huge}, "k") is None
    assert _optional_port({"k": 7000}, "k") == 7000
