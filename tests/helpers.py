"""Shared helpers for the Jetson test suite."""

from __future__ import annotations

from typing import Any

from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    EVENTS_ENDPOINT,
    IDENTITY_ENDPOINT,
    PING_ENDPOINT,
    STATUS_ENDPOINT,
)

HOST = "192.168.1.50"
PORT = 8720
TOKEN = "test-token-32-bytes-urlsafe-token!"
DEVICE_ID = "3f2a1b9c7d4e5f60"

# Standard entry data for MockConfigEntry-based tests.
ENTRY_DATA: dict[str, Any] = {
    CONF_HOST: HOST,
    CONF_PORT: PORT,
    CONF_TOKEN: TOKEN,
    CONF_DEVICE_ID: DEVICE_ID,
}


def agent_url(path: str, *, host: str = HOST, port: int = PORT) -> str:
    """Agent API URL; the default mock host unless overridden."""
    return f"http://{host}:{port}{path}"


STATUS_URL = agent_url(STATUS_ENDPOINT)


def valid_status_payload() -> dict[str, Any]:
    """A ``schema/agent-v1.json``-conformant ``GET /api/v1/status`` payload.

    Exercises the interesting shapes at once: a filled section, a ``null``
    section with an ``errors`` entry, and empty ``errors`` elsewhere.
    """
    return {
        "meta": {
            "agent": "0.1.0",
            "device_id": DEVICE_ID,
            "uptime": 3600.5,
            "interval": 1.0,
            "capabilities": {
                "providers": ["jtop"],
                "controls": ["fan"],
                "nvpmodel_models": [],
            },
        },
        "sections": {
            "stats": None,
            "cpu": {"total": {"user": 12.5}},
            "gpu": None,
            "memory": {"used": 1024},
            "temperature": None,
            "power": None,
            "fan": None,
            "engines": None,
            "disk": None,
            "board": {"model": "Orin"},
        },
        "errors": {
            "gpu": {
                "code": "not_detected",
                "message": "gpu: not detected",
                "retryable": False,
            },
        },
    }


def mock_agent(
    aioclient_mock: AiohttpClientMocker,
    *,
    ping_status: int = 200,
    identity_status: int = 200,
    device_id: str = DEVICE_ID,
    ping_exc: BaseException | None = None,
    identity_module: str | None = None,
    identity_model: str | None = None,
    host: str = HOST,
    port: int = PORT,
) -> None:
    """Register ping + identity mocks for one host."""
    aioclient_mock.get(
        agent_url(PING_ENDPOINT, host=host, port=port),
        status=ping_status,
        exc=ping_exc,
        json={"ok": True, "agent": "0.1.0", "device_id": device_id},
    )
    identity: dict[str, Any] = {"device_id": device_id, "rev": 0}
    # the entry title names itself from the identity payload —
    # tests opt into the naming fields; the bare mock keeps the degraded shape.
    if identity_module is not None:
        identity["module"] = identity_module
    if identity_model is not None:
        identity["model"] = identity_model
    aioclient_mock.get(
        agent_url(IDENTITY_ENDPOINT, host=host, port=port),
        status=identity_status,
        json=identity,
    )
    # Default mode is sse — a created entry arms the stream on setup.
    # The mock returns an empty body: the reader EOFs, backs off, and stays
    # idle for the remainder of the test (bounded retries, no real socket).
    aioclient_mock.get(
        agent_url(EVENTS_ENDPOINT, host=host, port=port),
        params={"interval": "1.0"},
        data=b"",
    )


def device_by_identifier(hass: HomeAssistant, identifier: tuple[str, str]) -> Any:
    """Registry lookup by identifier, version-neutral.

    ``async_get_device`` is deprecated on 2026.12 (identifiers are no
    longer unique across config entries); the per-entry getter needs the
    owning entry, and tests own several — scan them.
    """
    registry = dr.async_get(hass)
    for entry in hass.config_entries.async_entries():
        device = registry.async_get_device_by_identifier(identifier, entry.entry_id)
        if device is not None:
            return device
    return None
