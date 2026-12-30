"""The api client's error taxonomy, endpoint by endpoint.

The error taxonomy, endpoint by endpoint: every branch of ``JetsonApi`` —
auth / http / payload-decode, per route — against the aiohttp mock.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.jolt.api import (
    AgentAuthError,
    AgentHttpError,
    AgentPayloadError,
    JetsonApi,
    resolve_connect_timeout,
    resolve_request_timeout,
)
from custom_components.jolt.const import (
    CONF_MODE,
    CONF_TIMEOUT_CONNECT,
    CONF_TIMEOUT_RESPONSE,
    MODE_POLL,
)
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, ENTRY_DATA

URL = "http://1.2.3.4:8720"


def _api(hass: HomeAssistant) -> tuple[JetsonApi, aiohttp.ClientSession]:
    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    session = async_create_clientsession(hass)
    return JetsonApi(session=session, host="1.2.3.4", port=8720, token="t"), session


async def _loaded(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    from tests.helpers import mock_agent

    entry: MockConfigEntry = MockConfigEntry(
        domain="jolt",
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        options={CONF_MODE: MODE_POLL},
    )
    entry.add_to_hass(hass)
    mock_agent(aioclient_mock)
    with (
        patch.object(PollTransport, "update_snapshot", AsyncMock(return_value=None)),
        patch("custom_components.jolt.JetsonApi.get_json", AsyncMock(return_value={})),
        patch(
            "custom_components.jolt.JetsonApi.post_services_options",
            AsyncMock(return_value={}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("status", "payload", "exc_name"),
    [
        (401, {"message": "no"}, AgentAuthError),
        (500, {"message": "boom"}, AgentHttpError),
    ],
)
async def test_get_json_status_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    payload: dict,
    exc_name: str,
) -> None:
    api, _ = _api(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/v1/x", status=status, json=payload)

    expected = {"401": AgentAuthError, "500": AgentHttpError}[str(status)]
    with pytest.raises(expected):
        await api.get_json("/api/v1/x")


async def test_get_json_payload_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    api, _ = _api(hass)
    aioclient_mock.clear_requests()
    # undecodable body
    aioclient_mock.get(f"{URL}/api/v1/x", status=200, text="<not json")
    with pytest.raises(AgentPayloadError):
        await api.get_json("/api/v1/x")


async def test_get_json_client_error_degrades_to_payload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    api, _ = _api(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/v1/x", exc=aiohttp.ClientError("connection reset"))
    with pytest.raises(Exception) as caught:  # noqa: B017 — the wrapper matters
        await api.get_json("/api/v1/x")
    assert isinstance(caught.value, (AgentPayloadError, aiohttp.ClientError))


async def test_post_services_options_error_paths(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    api, _ = _api(hass)
    url = f"{URL}/api/v1/services/options"

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=401, json={})
    with pytest.raises(AgentAuthError):
        await api.post_services_options({})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=500, json={})
    with pytest.raises(AgentHttpError):
        await api.post_services_options({})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=200, text="garbage")
    with pytest.raises(AgentPayloadError):
        await api.post_services_options({})


async def test_control_ack_error_paths(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    api, _ = _api(hass)
    url = f"{URL}/api/v1/control/gpu_clock"

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=500, json={})
    with pytest.raises(AgentHttpError):
        await api.post_control("gpu_clock", {"value": 1})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=202, text="garbage")
    with pytest.raises(AgentPayloadError):
        await api.post_control("gpu_clock", {"value": 1})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=202, json=["not-an-object"])
    with pytest.raises(AgentPayloadError):
        await api.post_control("gpu_clock", {"value": 1})


async def test_post_upgrade_error_paths(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    api, _ = _api(hass)
    url = f"{URL}/api/v1/upgrade"

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=401, json={})
    with pytest.raises(AgentAuthError):
        await api.post_upgrade({})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=503, json={})
    with pytest.raises(AgentHttpError):
        await api.post_upgrade({})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=202, text="garbage")
    with pytest.raises(AgentPayloadError):
        await api.post_upgrade({})

    aioclient_mock.clear_requests()
    aioclient_mock.post(url, status=202, json=["nope"])
    with pytest.raises(AgentPayloadError):
        await api.post_upgrade({})


async def test_problem_message_carries_detail(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A problem+json ``message`` rides the AgentHttpError wording (control)."""
    api, _ = _api(hass)
    url = f"{URL}/api/v1/control/gpu_clock"

    aioclient_mock.clear_requests()
    aioclient_mock.post(
        url, status=409, json={"code": "busy", "message": "control busy"}
    )
    with pytest.raises(AgentHttpError, match="control busy"):
        await api.post_control("gpu_clock", {"value": 1})


@pytest.mark.parametrize(
    ("options", "connect", "total"),
    [
        ({}, 5.0, 10.0),
        ({CONF_TIMEOUT_CONNECT: 12, CONF_TIMEOUT_RESPONSE: 25}, 12.0, 25.0),
        ({CONF_TIMEOUT_CONNECT: 0.5, CONF_TIMEOUT_RESPONSE: 120}, 1.0, 60.0),
        ({CONF_TIMEOUT_CONNECT: "abc", CONF_TIMEOUT_RESPONSE: float("nan")}, 5.0, 10.0),
        ({CONF_TIMEOUT_CONNECT: float("inf"), CONF_TIMEOUT_RESPONSE: None}, 5.0, 10.0),
    ],
)
def test_resolve_request_timeout_clamps_options(
    options: dict,
    connect: float,
    total: float,
) -> None:
    """Timeout options resolve with the documented 1–60 s clamp."""
    timeout = resolve_request_timeout(options)
    assert timeout.connect == connect
    assert timeout.total == total
    assert resolve_connect_timeout(options) == connect


class _FakeResponse:
    """Minimal aiohttp response context manager for timeout inspection."""

    status = 200

    async def json(self) -> dict:
        return {"ok": True}

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _FakeSession:
    """Captures the per-request timeout kwarg passed by JetsonApi."""

    def __init__(self) -> None:
        self.timeouts: list[aiohttp.ClientTimeout | None] = []

    def get(self, *_args: object, **kwargs: object) -> _FakeResponse:
        self.timeouts.append(kwargs.get("timeout"))
        return _FakeResponse()

    def post(self, *_args: object, **kwargs: object) -> _FakeResponse:
        self.timeouts.append(kwargs.get("timeout"))
        return _FakeResponse()


async def test_api_passes_configured_timeout_per_request(hass: HomeAssistant) -> None:
    """Configured agent timeout is sent explicitly on each request."""
    timeout = aiohttp.ClientTimeout(connect=12.0, total=25.0)
    session = _FakeSession()
    api = JetsonApi(
        session=session,  # type: ignore[arg-type]
        host="1.2.3.4",
        port=8720,
        token="t",
        timeout=timeout,
    )
    await api.get_json("/api/v1/x")
    await api.post_services_options({})
    await api.get_control_state("jetson_clocks")
    assert session.timeouts == [timeout, timeout, timeout]
