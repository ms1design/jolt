"""Cross-layer regression sweep: the transport and control layers must
each other — integration-level scenarios (real app, mocked agent) proving
the SSE transport, the coordinator availability semantics, and the control
plane coexist under flaps, control traffic, and load.

Every scenario drives the whole stack — config entry setup → transport →
coordinator → entities — against a scripted agent on a loopback port (the
mocked-agent pattern of ``tests/test_integration_sse.py``, extended with a
live frame queue so a test can flap the stream, gap the snapshots, and
answer control POSTs mid-run). The 5-minute SSE retry window and the
reconnect backoff are shrunk with monkeypatch — the same timer-simulation
technique as ``tests/test_transport_sse.py`` (the constants ARE the
simulated clock; no wall-clock waits).

Scenario map:

1. ``test_sse_flap_fallback_and_retake`` — the stream drops twice ⇒ poll
   fallback serves; entities degrade past the availability window and
   recover; the retry timer returns the entry to SSE; the entity registry
   never churns (no duplicate entity_ids).
2. ``test_control_during_fallback_and_post_recovery`` — a control POST
   mid-fallback surfaces cleanly (error attr + repair issue once, no
   pending hang); the same command succeeds after recovery.
3. ``test_nvpmodel_amber_loop_with_agent_bounce`` — select → amber ack →
   reboot binary on → agent bounce (stream reconnect + snapshot gap) →
   snapshot confirms → the reboot flag persists until the next nvpmodel
   ack, which clears it.
4. ``test_fan_mode_war_last_write_wins`` — rapid preset↔percentage
   alternation:  payloads, one pending slot (no leak), final
   state = the last confirmed command.
5. ``test_capability_change_adjusts_entity_set`` — an upgrade notice
   re-reads identity; the next snapshot carries new capabilities; on
   reload the entity set grows and shrinks accordingly (Ⓓ flags included).
6. ``test_load_two_entries_600_ticks`` — 1 Hz SSE × 2 entries × 600 pushed
   ticks, fast-forwarded (not wall-clock): the jolt task count stays
   bounded and each coordinator keeps exactly one snapshot.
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
from homeassistant.const import ATTR_RESTORED, CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import get_runtime_data, transport_sse
from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    CONF_MODE,
    CONF_STREAM_INTERVAL,
    DOMAIN,
    MODE_SSE,
)
from custom_components.jolt.transport import AgentSnapshot
from custom_components.jolt.transport_sse import SSETransport
from tests.helpers import DEVICE_ID, TOKEN, valid_status_payload
from tests.test_control_entities import (
    AMBER_OPTION,
    ORIN_CAPS,
    PLAIN_OPTION,
    UNKNOWN_CAPS,
    _ack,
    _enable_suffix,
    _fan_payload,
    _identity,
    _push_snapshot,
    control_posts,
    mock_control,
)
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _entity_id,
    _registry_entries,
    _setup_entry,
    full_jtop_status_payload,
)
from tests.test_integration_sse import (
    HELLO_FRAME,
    NOTICE_FRAME,
    _device,
    _wait,
    _wait_state,
)

# The problem+json body every scripted failure endpoint answers with.
_PROBLEM = {"code": "unavailable", "message": "agent is down", "retryable": True}

# The keepalive comment of a real agent stream — written while idle so an
# open-but-silent connection never trips the client's socket-read timeout
# (3×interval) and leaves zombie handlers eating the frame queue.
_PING_FRAME = b": ping\n\n"
_PING_EVERY_SECONDS = 0.4

# The upgraded agent's identity (scenario 5): same device, new module name
# + capabilities that drop every L4T control (unknown-board baseline).
UPGRADED_IDENTITY: dict[str, Any] = {
    **IDENTITY_PAYLOAD,
    "module": "NVIDIA Jetson Orin Nano (upgraded agent)",
    "capabilities": UNKNOWN_CAPS,
}


# ------------------------------------------------------------------ agent --


def _client_gone(request: web.Request) -> bool:
    """True when the peer closed the connection (the zombie-handler probe)."""
    transport = request.transport
    return transport is not None and transport.is_closing()


class _SweepAgent:
    """Scripted agent for the sweep: SSE stream + identity/status/control.

    A REAL loopback server (the integration owns the HTTP client): the
    event-stream handler serves a scripted ``frames`` list on every
    connection, then follows a live ``queue`` — a frame pushed by the test
    is written to the open stream, a ``None`` sentinel ends the connection
    (a scripted flap). Identity, status, and control answers are mutable
    mid-run so a test can gap the snapshots or fail a control POST.
    """

    def __init__(self) -> None:
        self.frames: list[bytes] = [HELLO_FRAME]
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.event_mode = 200  # non-200 -> served instead of a stream
        self.status_mode = 200
        self.status_payload: dict[str, Any] = full_jtop_status_payload()
        self.identity_payload: dict[str, Any] = dict(IDENTITY_PAYLOAD)
        self.control_status = 202
        self.control_acks: dict[str, dict[str, Any]] = {}
        self.control_posts: list[tuple[str, Any]] = []
        self.event_connections = 0
        self.identity_calls = 0
        self.bound_port = 0
        self._closed = False
        app = web.Application()
        app.router.add_get("/api/v1/events", self._handle_events)
        app.router.add_get("/api/v1/identity", self._handle_identity)
        app.router.add_get("/api/v1/status", self._handle_status)
        app.router.add_post("/api/v1/control/{name}", self._handle_control)
        self._runner = web.AppRunner(app)
        self._site: web.TCPSite | None = None

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        self.event_connections += 1
        if self.event_mode != 200:
            return web.json_response(_PROBLEM, status=self.event_mode)
        resp = web.StreamResponse()
        resp.content_type = "text/event-stream"
        await resp.prepare(request)
        deadline = time.monotonic() + 30.0
        last_ping = time.monotonic()
        try:
            for frame in self.frames:
                await resp.write(frame)
            while not self._closed and time.monotonic() < deadline:
                if _client_gone(request):
                    break  # the client hung up — stop eating queue frames
                try:
                    frame = await asyncio.wait_for(self.queue.get(), timeout=0.05)
                except TimeoutError:
                    # Idle: emit the keepalive comment so the open stream
                    # never trips the client's read timeout (a real agent
                    # `: ping`s every 15 s; we ping faster than any window).
                    if time.monotonic() - last_ping >= _PING_EVERY_SECONDS:
                        await resp.write(_PING_FRAME)
                        last_ping = time.monotonic()
                    continue
                if frame is None:  # sentinel — end this connection (a flap)
                    break
                try:
                    await resp.write(frame)
                except ConnectionError, OSError:
                    # The client hung up mid-write: hand the frame back so a
                    # live connection (e.g. after a reload) still gets it.
                    await self.queue.put(frame)
                    break
        except ConnectionError, OSError:
            pass  # the client hung up mid-write — expected during flaps/reloads
        return resp

    async def _handle_identity(self, request: web.Request) -> web.Response:
        self.identity_calls += 1
        return web.json_response(self.identity_payload)

    async def _handle_status(self, request: web.Request) -> web.Response:
        if self.status_mode != 200:
            return web.json_response(_PROBLEM, status=self.status_mode)
        return web.json_response(self.status_payload)

    async def _handle_control(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        body = await request.json()
        self.control_posts.append((name, body))
        if self.control_status != 202:
            return web.json_response(_PROBLEM, status=self.control_status)
        ack = self.control_acks.get(name) or _ack(name)
        return web.json_response(ack, status=202)

    # -- test-side controls -------------------------------------------------

    async def push(self, frame: bytes) -> None:
        """Deliver one live frame on the open stream."""
        await self.queue.put(frame)

    async def flap(self, drops: int = 1) -> None:
        """End ``drops`` event-stream connections in a row (a scripted flap)."""
        for _ in range(drops):
            await self.queue.put(None)

    async def start(self) -> None:
        assert self._runner is not None
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()
        assert self._site._server is not None
        sock = self._site._server.sockets[0]
        self.bound_port = int(sock.getsockname()[1])

    async def shutdown(self) -> None:
        self._closed = True  # release any held stream handlers
        assert self._runner is not None
        await self._runner.cleanup()


@pytest.fixture
async def sweep_agent(socket_enabled: None) -> AsyncGenerator[_SweepAgent]:
    """A scripted agent on an ephemeral loopback port (mocked agent only)."""
    server = _SweepAgent()
    await server.start()
    yield server
    await server.shutdown()


@pytest.fixture
def fast_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the transport timers (this sweep's timer simulation).

    Reconnect backoff ~50 ms and the 5-minute SSE retry window ~400 ms, so
    a whole flap→fallback→retake cycle runs in well under a second — the
    technique of ``tests/test_transport_sse.py``.
    """
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    monkeypatch.setattr(transport_sse, "_RECONNECT_CAP_SECONDS", 0.2)
    monkeypatch.setattr(transport_sse, "_SSE_RETRY_SECONDS", 0.4)


# ---------------------------------------------------------------- helpers --


def _frame(
    *,
    uptime: float = 1.0,
    user: float = 8.0,
    stats: dict[str, Any] | None = None,
    caps: dict[str, Any] | None = None,
    event_id: int | None = None,
) -> bytes:
    """One ``event: status`` frame — a full snapshot with test overrides."""
    payload = full_jtop_status_payload()
    # Fresh meta per frame — never mutate the shared META of test_entities.
    payload["meta"] = {
        "agent": "0.1.0",
        "device_id": DEVICE_ID,
        "uptime": uptime,
        "interval": 1.0,
        "capabilities": ORIN_CAPS if caps is None else caps,
    }
    if stats:
        payload["sections"]["stats"].update(stats)
    payload["sections"]["cpu"]["total"]["user"] = user
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: status\ndata: {json.dumps(payload)}\n\n".encode()


def _entry(
    server: _SweepAgent,
    *,
    device_id: str = DEVICE_ID,
    title: str = "Jetson stage3",
    stream_interval: float = 0.5,
) -> MockConfigEntry:
    """An SSE-mode entry pointing at the scripted agent."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PORT: server.bound_port,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: device_id,
        },
        unique_id=device_id,
        title=title,
        options={CONF_MODE: MODE_SSE, CONF_STREAM_INTERVAL: stream_interval},
    )


def _transport_of(entry: MockConfigEntry) -> SSETransport:
    """The entry's SSE transport (the diagnostics surface under test)."""
    transport = get_runtime_data(entry).coordinator.transport
    assert isinstance(transport, SSETransport)
    return transport


def _entity_map(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str | None]:
    """unique_id → entity_id of the entry (the registry-stability probe)."""
    return {
        unique_id: reg.entity_id
        for unique_id, reg in _registry_entries(hass, entry).items()
    }


def _entity_ids(entry_map: dict[str, str | None]) -> list[str]:
    """The non-None entity_ids of a registry map (duplicate-id probe)."""
    return [entity_id for entity_id in entry_map.values() if entity_id is not None]


def _unprovided(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> bool:
    """True when no platform serves the suffixed entity any more.

    HA 2025.1 keeps the registry entry and writes an ``unavailable`` +
    ``restored`` placeholder state when a platform stops serving an entity
    (``Entity.async_on_remove``) — the restored marker (or no state at
    all) is the user-visible "gone" signal.
    """
    entity_id = _entity_id(hass, entry, suffix)
    if entity_id is None:
        return True
    state = hass.states.get(entity_id)
    return state is None or bool(state.attributes.get(ATTR_RESTORED))


def _served(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> bool:
    """True when the suffixed entity currently has a live (non-restored) state."""
    entity_id = _entity_id(hass, entry, suffix)
    if entity_id is None:
        return False
    state = hass.states.get(entity_id)
    return state is not None and not state.attributes.get(ATTR_RESTORED)


async def _setup_loaded(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """Set up an entry and assert it loaded (the sweep's setup contract)."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


# ------------------------------------------------------- 1 · flap & retake --


async def test_sse_flap_fallback_and_retake(
    hass: HomeAssistant, sweep_agent: _SweepAgent, fast_timers: None
) -> None:
    """Flap → fallback serves → degrade/recover → SSE retake; registry stable.

       The stream drops twice in a row ⇒ the transport falls back to polling
    . With the snapshot source gapped too, entities degrade past
       the 3×interval window and recover when the fallback polls heal; the
       shrunk retry timer then returns the entry to SSE. The entity registry
       never churns: same unique_ids, same entity_ids, no duplicates.
    """
    agent = sweep_agent
    agent.frames = [HELLO_FRAME, _frame(uptime=1.0, user=42.0)]
    entry = await _setup_loaded(hass, _entry(agent))
    transport = _transport_of(entry)

    await _wait_state(hass, entry, "cpu_utilization", "42.0")
    before = _entity_map(hass, entry)
    assert before, "the entry registered entities"

    # -- flap: the stream drops twice ⇒ poll fallback ------------------------
    # Only hello on reconnect: a replayed status frame would reset the
    # transport's consecutive-failure counter and mask the fallback.
    agent.frames = [HELLO_FRAME]
    agent.event_mode = 500  # retake attempts fail too — the fallback holds
    agent.status_mode = 503  # and the polled snapshots gap as well
    await agent.flap(drops=2)
    await _wait(lambda: transport.fallback_active)

    # Past the 3×interval window with no success: entities degrade.
    await _wait_state(hass, entry, "agent_connected", "off")
    await _wait_state(hass, entry, "cpu_utilization", "unavailable")
    assert _entity_map(hass, entry) == before  # registry stable through the flap

    # -- the fallback transport serves: healed polls recover the entities ---
    agent.status_mode = 200
    await _wait_state(hass, entry, "agent_connected", "on")
    await _wait_state(hass, entry, "cpu_utilization", "8.0")  # the golden poll
    assert _entity_map(hass, entry) == before

    # -- SSE retake after the (shrunk) 5-min retry timer ---------------------
    agent.frames = [HELLO_FRAME]
    agent.event_mode = 200
    await _wait(lambda: not transport.fallback_active and transport.stream_connected)
    await agent.push(_frame(uptime=9.0, user=99.0))
    await _wait_state(hass, entry, "cpu_utilization", "99.0")
    await _wait_state(hass, entry, "agent_connected", "on")

    # -- the entry is back on SSE and the registry never moved ---------------
    assert not transport.fallback_active
    assert transport.stream_connected
    assert transport.reconnect_count >= 1
    after = _entity_map(hass, entry)
    assert after == before
    ids = _entity_ids(after)
    assert len(ids) == len(set(ids))  # no duplicate entity_ids


# --------------------------------------------- 2 · control during fallback --


async def test_control_during_fallback_and_post_recovery(
    hass: HomeAssistant, sweep_agent: _SweepAgent, fast_timers: None
) -> None:
    """POST mid-fallback ⇒ clean error surface; the retry succeeds post-heal.

    A failed control POST never darkens the entity and never leaves a
    pending state hanging (the 202 ack IS the pending trigger); the repair
    issue lands once per failure class. After the SSE retake, the same
    command succeeds: pending → snapshot-confirmed.
    """
    agent = sweep_agent
    agent.event_mode = 500  # the stream is down from the start
    entry = await _setup_loaded(hass, _entry(agent, title="Jetson mid-fallback"))
    transport = _transport_of(entry)

    await _wait(lambda: transport.fallback_active)
    await _wait_state(hass, entry, "agent_connected", "on")  # polls keep it healthy
    switch_id = _entity_id(hass, entry, "jetson_clocks_switch")
    assert switch_id is not None
    assert hass.states.get(switch_id).state == "off"  # the served stats flag

    # -- POST while the transport is mid-fallback: the agent answers 503 ----
    agent.control_status = 503
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.state == "off"  # reverted to served, never darkened
    detail = state.attributes["last_action"]
    assert detail["status"] == "error"  # no pending hang
    assert "503" in detail["detail"]
    assert agent.control_posts == [("jetson_clocks", {"enabled": True})]

    # Repair-once per failure class: a second failed POST updates, not spams.
    # (Scoped to the control class — the energy-price issue is a separate
    # concern living in the same registry.)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch_id}, blocking=True
    )
    issues = [
        i
        for i in ir.async_get(hass).issues.values()
        if i.domain == DOMAIN and i.issue_id.startswith("control_failed_")
    ]
    assert len(issues) == 1
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
    assert issue is not None and issue.translation_key == "control_failed"
    assert issues[0] is issue
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.attributes["last_action"]["status"] == "error"  # still no pending

    # -- recovery: the shrunk retry timer retakes the stream ----------------
    agent.frames = [HELLO_FRAME]
    agent.event_mode = 200
    await _wait(lambda: not transport.fallback_active and transport.stream_connected)
    await agent.push(_frame(uptime=2.0, user=11.0))
    await _wait_state(hass, entry, "cpu_utilization", "11.0")

    # -- the retry succeeds post-recovery: 202 → pending → confirmed --------
    agent.control_status = 202
    agent.control_acks["jetson_clocks"] = _ack("jetson_clocks", enabled=True)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["last_action"]["status"] == "pending"
    await agent.push(_frame(uptime=3.0, user=11.0, stats={"jetson_clocks": "ON"}))
    await _wait(
        lambda: (
            (st := hass.states.get(switch_id)) is not None
            and (st.attributes.get("last_action") or {}).get("status") == "confirmed"
        )
    )
    assert hass.states.get(switch_id).state == "on"
    assert agent.control_posts == [
        ("jetson_clocks", {"enabled": True}),
        ("jetson_clocks", {"enabled": False}),
        ("jetson_clocks", {"enabled": True}),
    ]


# ------------------------------------------------ 3 · nvpmodel amber loop --


async def test_nvpmodel_amber_loop_with_agent_bounce(
    hass: HomeAssistant, sweep_agent: _SweepAgent, fast_timers: None
) -> None:
    """Amber full loop: select → ack → binary on → bounce → confirm → clear.

    The Ⓓ reboot-required binary mirrors the last nvpmodel ack; an agent
    bounce (stream reconnect + snapshot gap) leaves the flag and the pending
    confirmation intact; the next nvpmodel ack (a non-amber mode) is what
    finally clears the flag(the integration surfaces the
    reboot demand, never acts on it).
    """
    agent = sweep_agent
    agent.frames = [
        HELLO_FRAME,
        _frame(uptime=1.0, user=8.0, stats={"nvp model": "MAXN SUPER"}),
    ]
    entry = await _setup_loaded(hass, _entry(agent, title="Jetson amber"))
    # The Ⓓ binary needs a registry-enable + reload to materialise.
    binary_id = await _enable_suffix(hass, entry, "reboot_required")
    select_id = _entity_id(hass, entry, "power_mode")
    assert select_id is not None
    await _wait_state(hass, entry, "power_mode", PLAIN_OPTION)
    before = _entity_map(hass, entry)

    # -- select → amber ack → the reboot flag surfaces -----------------------
    agent.control_acks["nvpmodel"] = _ack(
        "nvpmodel", id=0, name="MODE_0W", requires_reboot=True
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    assert agent.control_posts == [("nvpmodel", {"id": 0})]  #  payload
    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == AMBER_OPTION  # optimistic pending label
    assert state.attributes["reboot_required"] is True
    assert state.attributes["last_action"]["status"] == "pending"
    assert hass.states.get(binary_id).state == "on"  # the Ⓓ binary mirrors it

    # -- agent bounce: the stream reconnects, the snapshots gap --------------
    # Hello-only replays: a status frame on reconnect would reset the
    # failure counter and mask the fallback (same as the flap above).
    agent.frames = [HELLO_FRAME]
    agent.status_mode = 503
    agent.event_mode = 500
    await agent.flap(drops=2)
    transport = _transport_of(entry)
    await _wait(lambda: transport.fallback_active)
    await _wait_state(hass, entry, "agent_connected", "off")  # the gap darkens
    await _wait_state(hass, entry, "power_mode", "unavailable")
    assert _entity_map(hass, entry) == before  # registry stable through the bounce

    # -- heal: the poll fallback serves; the flag survives the bounce --------
    agent.status_mode = 200
    await _wait_state(hass, entry, "agent_connected", "on")
    state = hass.states.get(select_id)
    assert state is not None
    assert state.attributes["reboot_required"] is True  # persists — no new ack
    assert hass.states.get(binary_id).state == "on"

    # -- SSE retake; the confirming snapshot lands ---------------------------
    agent.frames = [HELLO_FRAME]
    agent.event_mode = 200
    await _wait(lambda: not transport.fallback_active and transport.stream_connected)
    await agent.push(_frame(uptime=2.0, user=12.0, stats={"nvp model": "MODE_0W"}))
    await _wait(
        lambda: (
            (st := hass.states.get(select_id)) is not None
            and (st.attributes.get("last_action") or {}).get("status") == "confirmed"
        )
    )
    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == AMBER_OPTION  # now served, not pending
    assert hass.states.get(binary_id).state == "on"  # still no ack since

    # -- the flag persists until the NEXT nvpmodel ack — which clears it -----
    agent.control_acks["nvpmodel"] = _ack(
        "nvpmodel", id=1, name="MAXN SUPER", requires_reboot=False
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": PLAIN_OPTION},
        blocking=True,
    )
    assert agent.control_posts == [
        ("nvpmodel", {"id": 0}),
        ("nvpmodel", {"id": 1}),
    ]
    assert hass.states.get(binary_id).state == "off"
    state = hass.states.get(select_id)
    assert state is not None
    assert state.attributes["reboot_required"] is False


# --------------------------------------------- 4 · fan mode war (no timers --


async def test_fan_mode_war_last_write_wins(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Rapid preset↔percentage alternation: last write wins, no pending leak.

    Alternating ``set_percentage`` / ``set_preset_mode`` without intervening
    snapshots replaces the single pending slot (the served value stays
    visible, never a stale optimistic one); each payload lands on
    the wire; the final state is the last CONFIRMED command.
    """
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_fan_payload(ORIN_CAPS, speed=[35.0], profile="quiet"),
        identity_payload=_identity(ORIN_CAPS),
    )
    fan_id = _entity_id(hass, entry, "fan")
    assert fan_id is not None
    mock_control(aioclient_mock, "fan", json=_ack("fan"))

    # Leg 1 — manual speed 70, then IMMEDIATELY a preset (no snapshot
    # between): the preset replaces the pending slot; the served 35 stays
    # visible as the percentage (a leaked speed-pending would show 70).
    await hass.services.async_call(
        "fan",
        "set_percentage",
        {"entity_id": fan_id, "percentage": 70},
        blocking=True,
    )
    await hass.services.async_call(
        "fan",
        "set_preset_mode",
        {"entity_id": fan_id, "preset_mode": "quiet"},
        blocking=True,
    )
    state = hass.states.get(fan_id)
    assert state is not None
    assert state.attributes["percentage"] == 35  # served — no speed pending left
    assert state.attributes["preset_mode"] == "quiet"  # the surviving pending

    # The snapshot confirms the profile pending (the last write wins).
    await _push_snapshot(
        hass, entry, _fan_payload(ORIN_CAPS, speed=[35.0], profile="quiet")
    )
    state = hass.states.get(fan_id)
    assert state is not None
    assert state.attributes["last_action"]["status"] == "confirmed"
    assert state.attributes["percentage"] == 35

    # Leg 2 — one more alternation, confirmed: the final state is the LAST
    # confirmed command (speed 55), never a stale pending from an earlier command.
    await hass.services.async_call(
        "fan",
        "set_percentage",
        {"entity_id": fan_id, "percentage": 55},
        blocking=True,
    )
    await hass.services.async_call(
        "fan",
        "set_preset_mode",
        {"entity_id": fan_id, "preset_mode": "quiet"},
        blocking=True,
    )
    await hass.services.async_call(
        "fan",
        "set_percentage",
        {"entity_id": fan_id, "percentage": 44},
        blocking=True,
    )
    await _push_snapshot(
        hass, entry, _fan_payload(ORIN_CAPS, speed=[44.0], profile=None)
    )
    state = hass.states.get(fan_id)
    assert state is not None
    assert state.attributes["percentage"] == 44  # the last confirmed command
    assert state.attributes["preset_mode"] is None  # manual mode: no profile served
    assert state.attributes["last_action"]["status"] == "confirmed"

    #  payloads on the wire, in order.
    assert control_posts(aioclient_mock, "fan") == [
        {"mode": "speed", "value": 70},
        {"mode": "profile", "value": "quiet"},
        {"mode": "speed", "value": 55},
        {"mode": "profile", "value": "quiet"},
        {"mode": "speed", "value": 44},
    ]


# ------------------------------------------------ 5 · capability change --


async def test_capability_change_adjusts_entity_set(
    hass: HomeAssistant, sweep_agent: _SweepAgent
) -> None:
    """Upgrade notice → identity_refresh → new caps ⇒ the set adjusts on reload.

    An agent ``notice`` frame re-reads ``/identity`` (the wired hook); the
    next snapshot carries the new capabilities. On entry reload the entity
    set follows the capability matrix: the L4T controls drop
    when the upgrade lands on an unknown board, and come back — Ⓓ flags and
    all — when it is reverted.
    """
    agent = sweep_agent
    agent.frames = [HELLO_FRAME, _frame(uptime=1.0, user=8.0)]
    # A wide availability window: this scenario is about the entity SET,
    # not about availability timing — no staleness cycle may interleave.
    entry = await _setup_loaded(
        hass, _entry(agent, title="Jetson caps", stream_interval=5.0)
    )

    # The Orin set is up: L4T controls + the reboot flag binary (
    # default-enabled — it materialises with the entry, no registry flip).
    select_id = _entity_id(hass, entry, "power_mode")
    fan_id = _entity_id(hass, entry, "fan")
    drop_id = _entity_id(hass, entry, "drop_cache")
    # The fan entity waits for the first SSE snapshot; setup no longer
    # blocks on the switch boot-flag fetch, so wait for the frame.
    if fan_id is None:
        await _wait(lambda: _entity_id(hass, entry, "fan") is not None)
        fan_id = _entity_id(hass, entry, "fan")
    assert {select_id, fan_id, drop_id} <= set(_entity_map(hass, entry).values())
    await _wait(lambda: hass.states.get(select_id) is not None)
    reboot_reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-reboot_required"]
    assert reboot_reg.disabled_by is None  # default-enabled
    assert reboot_reg.entity_id is not None
    binary_id = reboot_reg.entity_id
    await _wait(lambda: hass.states.get(binary_id) is not None)
    select_id = _entity_id(hass, entry, "power_mode")
    fan_id = _entity_id(hass, entry, "fan")
    # The reloaded entry's stream is up before the next frame is pushed.
    await _wait(lambda: _transport_of(entry).stream_connected)

    # -- the upgrade notice: identity re-read + capabilities in the snapshot --
    agent.identity_payload = dict(UPGRADED_IDENTITY)
    await agent.push(NOTICE_FRAME)
    await _wait(lambda: _device(hass).name == UPGRADED_IDENTITY["module"])
    await agent.push(_frame(uptime=2.0, user=9.0, caps=UNKNOWN_CAPS))

    # -- reload: the L4T set drops to the unknown-board baseline -------------
    agent.frames = [HELLO_FRAME]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    await _wait(lambda: _unprovided(hass, entry, "power_mode"))
    for suffix in ("power_mode", "fan", "reboot_required", "jetson_clocks_switch"):
        assert _unprovided(hass, entry, suffix), suffix
    # The baseline controls survive the downgrade (served, never restored).
    for suffix in ("drop_cache", "restart", "shutdown"):
        assert _served(hass, entry, suffix), suffix

    # -- revert the upgrade: the L4T set comes back ---------------------------
    agent.identity_payload = dict(IDENTITY_PAYLOAD)
    agent.frames = [HELLO_FRAME, _frame(uptime=3.0, user=8.0)]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    await _wait(lambda: _served(hass, entry, "power_mode"))
    await _wait(lambda: _served(hass, entry, "fan"))
    await _wait(lambda: _served(hass, entry, "reboot_required"))
    # The gating survived the round trip: the flag binary is still
    # capability-gated (it vanished with the L4T set and came back).
    reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-reboot_required"]
    assert reg.entity_id == binary_id


# ---------------------------------------------------------- 6 · load run --


def _tick_frame(tick: int) -> bytes:
    """One small 1-Hz status frame (the light payload keeps 1200 parses cheap)."""
    payload = valid_status_payload()
    payload["meta"]["uptime"] = float(tick)
    payload["sections"]["cpu"]["total"]["user"] = float(tick % 100)
    prefix = f"id: {tick}\n"
    return f"{prefix}event: status\ndata: {json.dumps(payload)}\n\n".encode()


async def test_load_two_entries_600_ticks(
    hass: HomeAssistant, socket_enabled: None
) -> None:
    """1 Hz SSE × 2 entries × 600 ticks, fast-forwarded — bounded tasks.

    Two entries stream 600 pushed ticks each as fast as the loop allows
    (simulated, not wall-clock). After the flood: exactly one live stream
    task per entry (no retry/leak growth), every coordinator holds exactly
    ONE snapshot (the last tick wins), and the entity/state counts never
    grew — the memory-sane proxy for the load run.
    """
    ticks = 600
    frames = [_tick_frame(i) for i in range(1, ticks + 1)]
    devices = ("dead0000000000a1", "dead0000000000b2")
    agents = [_SweepAgent() for _ in devices]
    entries: list[MockConfigEntry] = []
    try:
        for agent, device_id in zip(agents, devices, strict=True):
            await agent.start()
            agent.frames = frames
            entries.append(
                MockConfigEntry(
                    domain=DOMAIN,
                    data={
                        CONF_HOST: "127.0.0.1",
                        CONF_PORT: agent.bound_port,
                        CONF_TOKEN: TOKEN,
                        CONF_DEVICE_ID: device_id,
                    },
                    unique_id=device_id,
                    title=f"Jetson load {device_id}",
                    # 2 s stream interval: the 3× watchdog leaves headroom
                    # while the frames still represent 1-Hz ticks.
                    options={CONF_MODE: MODE_SSE, CONF_STREAM_INTERVAL: 2.0},
                )
            )

        for entry in entries:
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for entry in entries:
            assert entry.state is ConfigEntryState.LOADED

        # Fast-forward: every coordinator ends on the LAST pushed tick.
        def _all_done() -> bool:
            for entry in entries:
                data = get_runtime_data(entry).coordinator.data
                if data is None or data.uptime != float(ticks):
                    return False
            return True

        await _wait(_all_done, timeout=30.0)
        await hass.async_block_till_done()

        # Steady-state baseline: the dynamic sensors already landed with the
        # first data; from here NOTHING may grow.
        registry_before = [_entity_map(hass, entry) for entry in entries]
        states_before = len(hass.states.async_all())

        # Two more coordinator cycles over the same (exhausted) stream:
        # the snapshot is re-served, the entity set must not move.
        for entry in entries:
            await get_runtime_data(entry).coordinator.async_refresh()
        await hass.async_block_till_done()

        # Task count bounded: one live stream task per entry, no retry tasks.
        jolt_tasks = [
            task for task in asyncio.all_tasks() if task.get_name().startswith("jolt-")
        ]
        assert len(jolt_tasks) == len(entries)
        assert all(not task.done() for task in jolt_tasks)
        assert not [t for t in jolt_tasks if t.get_name() == "jolt-sse-retry"]

        # Memory-sane proxy: one snapshot per coordinator, last tick wins,
        # stable section shape; registry + state counts never grew.
        for entry, registry_before_entry in zip(entries, registry_before, strict=True):
            coordinator = get_runtime_data(entry).coordinator
            data = coordinator.data
            assert isinstance(data, AgentSnapshot)
            assert data.uptime == float(ticks)
            assert len(data.sections) == len(valid_status_payload()["sections"])
            assert coordinator.available
            assert _entity_map(hass, entry) == registry_before_entry
        assert len(hass.states.async_all()) == states_before
    finally:
        for agent in agents:
            await agent.shutdown()
