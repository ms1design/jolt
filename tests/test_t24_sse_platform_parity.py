"""T24 regression: SSE first-frame platform setup matches the poll path.

The integration defaults to SSE, while most entity-matrix tests exercise the
poll transport. This pins the platform-setup contract for a fresh SSE entry:
setup loads before the first frame without creating snapshot-gated entities,
and the first pushed status frame creates exactly the same registry entity
set (across sensor, binary_sensor, switch, select, fan, button, number and
update) as the same payload through the poll path.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    CONF_MODE,
    DOMAIN,
    MODE_POLL,
    MODE_SSE,
)
from tests.helpers import DEVICE_ID, TOKEN
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _registry_entries,
    full_jtop_status_payload,
)

SSE_DEVICE_ID = "9f8e7d6c5b4a3210"


class _ScriptedAgent:
    """Minimal real loopback agent: identity/status/control + optional SSE."""

    def __init__(self, device_id: str, status_payload: dict[str, Any]) -> None:
        self.identity_payload: dict[str, Any] = dict(
            IDENTITY_PAYLOAD, device_id=device_id
        )
        self.status_payload = status_payload
        self.frames: list[bytes] = []
        self.hold_open = False
        self.release: asyncio.Event | None = None
        self._closed = False
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        app = web.Application()
        app.router.add_get("/api/v1/events", self._handle_events)
        app.router.add_get("/api/v1/identity", self._handle_identity)
        app.router.add_get("/api/v1/status", self._handle_status)
        app.router.add_get("/api/v1/services", self._handle_services)
        app.router.add_get("/api/v1/ping", self._handle_ping)
        app.router.add_get("/api/v1/control/jetson_clocks", self._handle_boot)
        app.router.add_post("/api/v1/services/options", self._handle_options)
        self._runner = web.AppRunner(app)

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse()
        resp.content_type = "text/event-stream"
        await resp.prepare(request)
        if self.release is not None:
            await self.release.wait()
        for frame in self.frames:
            await resp.write(frame)
        if self.hold_open:
            deadline = time.monotonic() + 20.0
            while not self._closed and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        return resp

    async def _handle_identity(self, _request: web.Request) -> web.Response:
        return web.json_response(self.identity_payload)

    async def _handle_status(self, _request: web.Request) -> web.Response:
        return web.json_response(self.status_payload)

    async def _handle_services(self, _request: web.Request) -> web.Response:
        return web.json_response({"servers": [], "meta": {}})

    async def _handle_ping(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "agent": "0.1.0"})

    async def _handle_boot(self, _request: web.Request) -> web.Response:
        return web.json_response({"boot": False})

    async def _handle_options(self, _request: web.Request) -> web.Response:
        return web.json_response({"servers": [], "meta": {}})

    @property
    def port(self) -> int:
        assert self._site is not None and self._site._server is not None
        return int(self._site._server.sockets[0].getsockname()[1])

    async def start(self) -> None:
        assert self._runner is not None
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()

    async def shutdown(self) -> None:
        self._closed = True
        if self.release is not None:
            self.release.set()
        assert self._runner is not None
        await self._runner.cleanup()


@pytest.fixture
async def scripted_agent(socket_enabled: None) -> AsyncIterator[_ScriptedAgent]:
    server = _ScriptedAgent(DEVICE_ID, _payload(DEVICE_ID))
    await server.start()
    yield server
    await server.shutdown()


def _payload(device_id: str) -> dict[str, Any]:
    payload = full_jtop_status_payload()
    payload["meta"] = {
        "agent": "0.1.0",
        "device_id": device_id,
        "uptime": 1.0,
        "interval": 1.0,
        "capabilities": IDENTITY_PAYLOAD["capabilities"],
    }
    payload["sections"]["stats"]["3d_scaling"] = 62.0
    return payload


def _suffixes(keys: set[str], device_id: str) -> set[str]:
    prefix = f"{device_id}-"
    return {key[len(prefix) :] for key in keys if key.startswith(prefix)}


def _entry(server: _ScriptedAgent, device_id: str, mode: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PORT: server.port,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: device_id,
        },
        unique_id=device_id,
        title="Jetson setup parity",
        options={CONF_MODE: mode},
    )


async def _wait(predicate: Any, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met within the timeout")
        await asyncio.sleep(0.02)


# Every platform family the SSE first frame must bring up, one representative
# suffix each (sensor, binary_sensor, switch, select, fan, button, number,
# update).
PLATFORM_SUFFIXES = (
    "cpu_utilization",
    "agent_connected",
    "jetson_clocks_switch",
    "power_mode",
    "fan",
    "drop_cache",
    "gpu_scaling_3d",
    "agent",
)

# Snapshot-gated entities: absent until the first SSE frame arrives.
SNAPSHOT_GATED_SUFFIXES = ("cpu_utilization", "fan", "gpu_scaling_3d")


async def test_sse_first_frame_platform_setup_matches_poll_entity_matrix(
    hass: HomeAssistant, scripted_agent: _ScriptedAgent
) -> None:
    """A fresh SSE entry's first frame yields the poll setup's entity matrix."""
    poll_entry = _entry(scripted_agent, DEVICE_ID, MODE_POLL)
    poll_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(poll_entry.entry_id)
    await hass.async_block_till_done()
    assert poll_entry.state is ConfigEntryState.LOADED
    poll_suffixes = _suffixes(set(_registry_entries(hass, poll_entry)), DEVICE_ID)
    for suffix in PLATFORM_SUFFIXES:
        assert suffix in poll_suffixes, f"poll fixture missing {suffix}"

    sse_server = _ScriptedAgent(SSE_DEVICE_ID, _payload(SSE_DEVICE_ID))
    await sse_server.start()
    try:
        frame = (
            b"event: status\ndata: "
            + json.dumps(_payload(SSE_DEVICE_ID)).encode()
            + b"\n\n"
        )
        sse_server.frames = [frame]
        sse_server.hold_open = True
        sse_server.release = asyncio.Event()

        entry = _entry(sse_server, SSE_DEVICE_ID, MODE_SSE)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        # No snapshot-gated platform entities exist before the first frame.
        before = _suffixes(set(_registry_entries(hass, entry)), SSE_DEVICE_ID)
        for suffix in SNAPSHOT_GATED_SUFFIXES:
            assert suffix not in before, f"{suffix} created before first frame"

        sse_server.release.set()
        await _wait(
            lambda: (
                _suffixes(set(_registry_entries(hass, entry)), SSE_DEVICE_ID)
                >= set(PLATFORM_SUFFIXES)
            )
        )
        await hass.async_block_till_done()

        sse_suffixes = _suffixes(set(_registry_entries(hass, entry)), SSE_DEVICE_ID)
        assert sse_suffixes == poll_suffixes
    finally:
        await sse_server.shutdown()
