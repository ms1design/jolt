"""App-level SSE integration tests.

The production default path — entry setup → ``SSETransport`` → coordinator
push → ``_SensorSync.sync`` → entities — exercised AS A WHOLE against a
real streaming agent on a loopback port (the pattern of
tests/test_transport_sse.py, pointed at the real app). Plus the
``identity_refresh`` hook wired at the ``create_transport`` call site: an
agent ``notice`` frame re-reads /identity and refreshes runtime data + the
device registry.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jolt import get_runtime_data
from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    CONF_EXTERNAL_ENERGY_ENTITY,
    CONF_LITELLM_ADMIN_KEY,
    CONF_METRICS_INTERVAL,
    CONF_MODE,
    CONF_SERVICES_EXTRA_PORTS,
    CONF_SERVICES_SCAN_INTERVAL,
    DOMAIN,
    MODE_SSE,
)
from tests.helpers import DEVICE_ID, TOKEN, device_by_identifier, valid_status_payload
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _registry_entries,
    full_jtop_status_payload,
)

HELLO_FRAME = b'event: hello\ndata: {"agent": "0.1.0"}\n\n'
NOTICE_FRAME = b'event: notice\ndata: {"kind": "upgrade"}\n\n'


class _AgentServer:
    """Scripted agent: SSE ``/api/v1/events`` + JSON ``/identity``/``/status``.

    The integration under test owns the HTTP client, so this is a REAL
    server — unlike the transport unit tests' mock-sink pattern.
    """

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.hold_open = False  # keep the stream open after the frames
        self.identity_payload: dict[str, Any] = dict(IDENTITY_PAYLOAD)
        self.identity_fail_first = False
        self.identity_calls = 0
        self.event_connections = 0
        self.options_posts: list[dict[str, Any]] = []
        self.release: asyncio.Event | None = None
        self._closed = False
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        app = web.Application()
        app.router.add_get("/api/v1/events", self._handle_events)
        app.router.add_get("/api/v1/identity", self._handle_identity)
        app.router.add_get("/api/v1/status", self._handle_status)
        app.router.add_post("/api/v1/services/options", self._handle_options)
        self._runner = web.AppRunner(app)

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        self.event_connections += 1
        resp = web.StreamResponse()
        resp.content_type = "text/event-stream"
        await resp.prepare(request)
        if self.release is not None:
            await self.release.wait()
        for frame in self.frames:
            await resp.write(frame)
        if self.hold_open:
            # Hold until shutdown() releases us (test_transport_sse pattern —
            # a bare ``Event().wait()`` would wedge ``runner.cleanup()``).
            deadline = time.monotonic() + 20.0
            while not self._closed and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        return resp

    async def _handle_identity(self, request: web.Request) -> web.Response:
        self.identity_calls += 1
        if self.identity_fail_first and self.identity_calls == 1:
            return web.json_response({"code": "unavailable"}, status=503)
        return web.json_response(self.identity_payload)

    async def _handle_status(self, request: web.Request) -> web.Response:
        return web.json_response(valid_status_payload())

    async def _handle_options(self, request: web.Request) -> web.Response:
        self.options_posts.append(await request.json())
        return web.json_response({"servers": [], "meta": {}})

    @property
    def port(self) -> int:
        """The ephemeral port the site bound to."""
        assert self._site is not None and self._site._server is not None
        sock = self._site._server.sockets[0]
        return int(sock.getsockname()[1])

    async def start(self) -> None:
        assert self._runner is not None
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()

    async def shutdown(self) -> None:
        self._closed = True  # release any held stream handlers
        if self.release is not None:
            self.release.set()
        assert self._runner is not None
        await self._runner.cleanup()


@pytest.fixture
async def agent(socket_enabled: None) -> AsyncGenerator[_AgentServer]:
    """A live fake agent on an ephemeral loopback port."""
    server = _AgentServer()
    await server.start()
    yield server
    await server.shutdown()


def status_frame(seq: float, cpu_user: float, *, event_id: int | None = None) -> bytes:
    """One ``event: status`` frame carrying a full snapshot."""
    payload = full_jtop_status_payload()
    # Fresh meta per frame — never mutate the shared META of test_entities.
    payload["meta"] = {
        "agent": "0.1.0",
        "device_id": DEVICE_ID,
        "uptime": seq,
        "interval": 1.0,
        "capabilities": IDENTITY_PAYLOAD["capabilities"],
    }
    payload["sections"]["cpu"]["total"]["user"] = cpu_user
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: status\ndata: {json.dumps(payload)}\n\n".encode()


def _make_entry(
    server: _AgentServer,
    *,
    title: str = "Jetson sse",
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """An entry pointing at the live server; default mode is sse."""
    merged: dict[str, Any] = {CONF_MODE: MODE_SSE}
    if options is not None:
        merged.update(options)
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PORT: server.port,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: DEVICE_ID,
        },
        unique_id=DEVICE_ID,
        title=title,
        options=merged,
    )


def _state(hass: HomeAssistant, entry: MockConfigEntry, suffix: str):
    """The state of ``<device_id>-<suffix>`` (None until registered)."""
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    if reg is None or reg.entity_id is None:
        return None
    return hass.states.get(reg.entity_id)


def _device(hass: HomeAssistant):
    device = device_by_identifier(hass, (DOMAIN, DEVICE_ID))
    assert device is not None
    return device


async def _wait(predicate, timeout: float = 10.0) -> None:
    """Poll ``predicate`` until true; raise ``AssertionError`` on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met within the timeout")
        await asyncio.sleep(0.02)


async def _wait_state(
    hass: HomeAssistant, entry: MockConfigEntry, suffix: str, expected: str
) -> None:
    """Wait until ``<suffix>``'s state equals ``expected``."""
    await _wait(
        lambda: (
            (state := _state(hass, entry, suffix)) is not None
            and state.state == expected
        )
    )


async def test_sse_stream_updates_entities_end_to_end(
    hass: HomeAssistant, agent: _AgentServer
) -> None:
    """Setup → SSETransport → pushed frames → coordinator → entities update."""
    agent.frames = [
        HELLO_FRAME,
        status_frame(1.0, 42.0, event_id=1),
        status_frame(2.0, 43.0, event_id=2),
    ]
    agent.hold_open = True
    entry = _make_entry(agent)
    entry.add_to_hass(hass)

    # The first refresh races the stream (no frame yet) — the entry must
    # still load (ConfigEntryNotReady degrade path) and the push must heal.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _wait_state(hass, entry, "cpu_utilization", "43.0")
    await _wait_state(hass, entry, "agent_connected", "on")

    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.available
    assert coordinator.data is not None
    assert coordinator.data.uptime == 2.0  # the LAST pushed frame wins
    assert _device(hass).name == IDENTITY_PAYLOAD["module"]


async def test_notice_frame_refreshes_identity_and_device(
    hass: HomeAssistant, agent: _AgentServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``notice`` frame re-reads /identity; runtime data + device follow."""

    # The degraded setup identity makes the first refresh schedule a
    # capability reload; isolate this test from the reload by stubbing it
    # (capability-reload behavior is covered in test_t08_identity_device_info).
    async def _fake_reload(_entry_id: str) -> bool:
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    agent.identity_fail_first = True  # the setup identity fetch degrades to {}
    agent.frames = [
        HELLO_FRAME,
        status_frame(1.0, 7.0, event_id=1),
        NOTICE_FRAME,
    ]
    agent.hold_open = True
    entry = _make_entry(agent, title="Jetson notice")
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Degraded identity at setup: the device wears the entry title. NOTE: the
    # stream may already have processed the NOTICE frame by the time setup
    # returns (race), so accept either phase here; the _wait
    # below pins the final state.
    assert _device(hass).name in ("Jetson notice", IDENTITY_PAYLOAD["module"])
    assert get_runtime_data(entry).identity in ({}, IDENTITY_PAYLOAD)

    # The notice fires the wired hook: /identity re-read, runtime_data +
    # device registry refreshed (the create_transport call-site wiring).
    # The stream ``hello`` fires the same hook — a fresh connection
    # means a (possibly) fresh process — so the scripted hello+notice
    # sequence re-reads identity twice on top of the setup fetch. Wait
    # for the settled count (the device name alone can heal on the hello
    # refresh before the notice frame is processed).
    await _wait(
        lambda: (
            _device(hass).name == IDENTITY_PAYLOAD["module"]
            and agent.identity_calls == 3
        )
    )
    await hass.async_block_till_done()
    runtime = get_runtime_data(entry)
    assert runtime.identity["module"] == IDENTITY_PAYLOAD["module"]
    assert agent.identity_calls == 3


async def test_fresh_sse_setup_defers_migrations_and_entities_to_first_frame(
    hass: HomeAssistant, agent: _AgentServer
) -> None:
    """Fresh SSE setup must not run snapshot-gated work while data is None."""
    payload = full_jtop_status_payload()
    payload["meta"] = {
        "agent": "0.1.0",
        "device_id": DEVICE_ID,
        "uptime": 1.0,
        "interval": 1.0,
        "capabilities": IDENTITY_PAYLOAD["capabilities"],
    }
    payload["sections"]["stats"]["3d_scaling"] = 62.0
    fan = payload["sections"]["fan"]
    fan["pwmfan1"] = {**fan["pwmfan"], "speed": [55.0], "rpm": [2300.0]}
    agent.frames = [b"event: status\ndata: " + json.dumps(payload).encode() + b"\n\n"]
    agent.hold_open = True
    agent.release = asyncio.Event()

    entry = _make_entry(agent)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    core = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-cpu_core_1_utilization",
        config_entry=entry,
    )
    assert core.entity_id is not None
    registry.async_update_entity(
        core.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
    )
    legacy_disk = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-disk_usage_0",
        config_entry=entry,
    )
    assert legacy_disk.entity_id is not None

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.data is None

    # No snapshot-gated entities or migrations before the first frame.
    before = {
        reg.unique_id
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert f"{DEVICE_ID}-cpu_utilization" not in before
    assert f"{DEVICE_ID}-fan" not in before
    assert f"{DEVICE_ID}-fan_pwmfan" not in before
    assert f"{DEVICE_ID}-gpu_scaling_3d" not in before
    # Data-independent economics entities and the legacy disk ghost survive.
    assert f"{DEVICE_ID}-energy" in before
    assert f"{DEVICE_ID}-token_spend_total" in before
    assert f"{DEVICE_ID}-disk_usage_0" in before
    assert (
        registry.async_get(core.entity_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )

    agent.release.set()
    await _wait(
        lambda: (
            {
                reg.unique_id
                for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
            }
            >= {
                f"{DEVICE_ID}-cpu_utilization",
                f"{DEVICE_ID}-fan_pwmfan",
                f"{DEVICE_ID}-fan_pwmfan1",
                f"{DEVICE_ID}-gpu_scaling_3d",
            }
        )
    )
    await hass.async_block_till_done()

    after = {
        reg.unique_id: reg
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert after[f"{DEVICE_ID}-cpu_utilization"].disabled_by is None
    # Detail rows are opt-in since entry v2: the pre-seeded integration-
    # disabled core row stays disabled after the first frame.
    assert (
        after[f"{DEVICE_ID}-cpu_core_1_utilization"].disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert after[f"{DEVICE_ID}-fan_pwmfan"].entity_id is not None
    assert after[f"{DEVICE_ID}-fan_pwmfan1"].entity_id is not None
    assert after[f"{DEVICE_ID}-gpu_scaling_3d"].entity_id is not None
    assert f"{DEVICE_ID}-disk_usage_0" not in after


async def test_fresh_sse_setup_preserves_configured_external_energy_row(
    hass: HomeAssistant, agent: _AgentServer
) -> None:
    """Data-less SSE setup keeps a configured external-energy registry row."""
    agent.hold_open = True
    agent.release = asyncio.Event()
    entry = _make_entry(
        agent, options={CONF_EXTERNAL_ENERGY_ENTITY: "sensor.wall_meter"}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    pre = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-external_energy",
        config_entry=entry,
        suggested_object_id="custom_wall_energy",
    )
    assert pre.entity_id == "sensor.custom_wall_energy"
    registry.async_update_entity(
        pre.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert get_runtime_data(entry).coordinator.data is None

    survived = _registry_entries(hass, entry).get(f"{DEVICE_ID}-external_energy")
    assert survived is not None
    assert survived.entity_id == "sensor.custom_wall_energy"
    assert survived.disabled_by is er.RegistryEntryDisabler.USER


async def test_sse_reconnect_re_pushes_services_options(
    hass: HomeAssistant,
    agent: _AgentServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reconnect ``hello`` idempotently re-POSTs the stored options block.

    Simulates an agent restart/upgrade: each new stream connection emits a
    fresh ``hello``; the integration must restore key/interval/ports/cadence.
    """
    from custom_components.jolt import transport_sse

    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.01)
    agent.frames = [HELLO_FRAME]
    agent.hold_open = False  # closes after hello -> reconnect loop
    entry = _make_entry(
        agent,
        title="Jetson reconnect",
        options={
            CONF_SERVICES_SCAN_INTERVAL: 30,
            CONF_METRICS_INTERVAL: 15,
            CONF_SERVICES_EXTRA_PORTS: "6001",
            CONF_LITELLM_ADMIN_KEY: "sk-test",
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _wait(lambda: agent.event_connections >= 2 and len(agent.options_posts) >= 2)
    expected = {
        "services": {
            "interval": 30.0,
            "metrics_interval": 15.0,
            "litellm_key": "sk-test",
            "litellm_port": None,
            "extra_ports": [6001],
        }
    }
    assert all(post == expected for post in agent.options_posts)
    assert agent.event_connections >= 2
