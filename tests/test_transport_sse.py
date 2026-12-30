"""Unit tests for the SSE stream transport.

A real aiohttp web server streams scripted SSE frames at the transport over
a real client session; the coordinator side is a mock sink (push contract),
plus one wiring test against the real ``JetsonCoordinator``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jolt import transport_sse
from custom_components.jolt.api import JetsonApi
from custom_components.jolt.const import (
    CONF_INTERVAL,
    CONF_MODE,
    CONF_STREAM_INTERVAL,
    CONF_TELEMETRY_SECTIONS,
    CONF_TIMEOUT_CONNECT,
    DOMAIN,
    MODE_POLL,
    MODE_SSE,
)
from custom_components.jolt.coordinator import JetsonCoordinator, resolve_interval
from custom_components.jolt.transport import (
    AgentSnapshot,
    AgentTransport,
    SectionErrorWarner,
    create_transport,
)
from custom_components.jolt.transport_poll import PollTransport
from custom_components.jolt.transport_sse import SSETransport
from tests.helpers import DEVICE_ID, ENTRY_DATA, TOKEN, valid_status_payload

_LOGGER_NAME = "custom_components.jolt.transport_sse"


def delta_status_frame(
    patch: dict[str, Any],
    *,
    event_id: int | None = None,
    epoch: str | None = "epoch-1",
    base: int | None = 1,
    seq: int | None = 2,
) -> bytes:
    """One ``event: status`` delta frame (metadata optional for legacy)."""
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    body: dict[str, Any] = {"__delta__": patch}
    if epoch is not None:
        body["__epoch__"] = epoch
    if base is not None:
        body["__base__"] = base
    if seq is not None:
        body["__seq__"] = seq
    return f"{prefix}event: status\ndata: {json.dumps(body)}\n\n".encode()


def status_frame(seq: float, *, event_id: int | None = None) -> bytes:
    """One ``event: status`` frame carrying a full legacy snapshot."""
    payload = valid_status_payload()
    payload["meta"]["uptime"] = seq
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: status\ndata: {json.dumps(payload)}\n\n".encode()


def keyframe_status_frame(
    uptime: float,
    *,
    frame_seq: int,
    epoch: str = "epoch-1",
    event_id: int | None = None,
) -> bytes:
    """One full keyframe carrying the delta-stream epoch/seq metadata."""
    payload = valid_status_payload()
    payload["meta"]["uptime"] = uptime
    payload["__epoch__"] = epoch
    payload["__seq__"] = frame_seq
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: status\ndata: {json.dumps(payload)}\n\n".encode()


HELLO_FRAME = b'event: hello\ndata: {"agent": "0.1.0"}\n\n'
NOTICE_FRAME = b'event: notice\ndata: {"kind": "upgrade"}\n\n'
PING_LINE = b": ping\n\n"
BAD_FRAME = b"event: status\ndata: {not json}\n\n"


class FakeAgentServer:
    """Scripted agent: SSE ``/api/v1/events`` + JSON ``/api/v1/status``."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        # Optional per-connection scripts (connection 1, connection 2, ...);
        # when exhausted, ``frames`` is used.
        self.connection_frames: list[list[bytes]] = []
        self.hold_open = False  # keep the stream open after the frames
        self.events_status = 200  # non-200 -> served instead of a stream
        self.frame_delay = 0.0
        self.ping_interval: float | None = None
        self.event_connections = 0
        self.event_id_headers: list[str | None] = []
        self.auth_headers: list[str | None] = []
        self.query_intervals: list[str | None] = []
        self.connection_times: list[float] = []
        self.status_calls = 0
        self.status_payload: dict[str, Any] = valid_status_payload()
        self._closed = False
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        app = web.Application()
        app.router.add_get("/api/v1/events", self._handle_events)
        app.router.add_get("/api/v1/status", self._handle_status)
        self._runner = web.AppRunner(app)

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        self.event_connections += 1
        self.connection_times.append(time.monotonic())
        self.event_id_headers.append(request.headers.get("Last-Event-ID"))
        self.auth_headers.append(request.headers.get("Authorization"))
        self.query_intervals.append(request.query.get("interval"))
        if self.events_status != 200:
            return web.json_response(
                {"code": "unauthorized", "message": "no", "retryable": False},
                status=self.events_status,
            )
        resp = web.StreamResponse()
        resp.content_type = "text/event-stream"
        await resp.prepare(request)
        connection_idx = self.event_connections - 1
        frames = (
            self.connection_frames[connection_idx]
            if connection_idx < len(self.connection_frames)
            else self.frames
        )
        for frame in frames:
            await resp.write(frame)
            if self.frame_delay:
                await asyncio.sleep(self.frame_delay)
        if self.hold_open:
            # Hold until shutdown() releases us — a bare ``Event().wait()``
            # would wedge ``runner.cleanup()`` on the open connection.
            deadline = time.monotonic() + 20.0
            last_ping = time.monotonic()
            while not self._closed and time.monotonic() < deadline:
                if (
                    self.ping_interval is not None
                    and time.monotonic() - last_ping >= self.ping_interval
                ):
                    try:
                        await resp.write(PING_LINE)
                    except ConnectionError, RuntimeError:
                        break
                    last_ping = time.monotonic()
                await asyncio.sleep(0.05)
        return resp

    async def _handle_status(self, request: web.Request) -> web.Response:
        self.status_calls += 1
        return web.json_response(self.status_payload)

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
        assert self._runner is not None
        await self._runner.cleanup()


@pytest.fixture
async def agent_server(socket_enabled: None) -> AsyncGenerator[FakeAgentServer]:
    """A live fake agent on an ephemeral loopback port.

    ``socket_enabled`` (pytest-socket fixture, as PHACC's own client
    fixtures use) lifts the per-test socket block for the real server.
    """
    server = FakeAgentServer()
    await server.start()
    yield server
    await server.shutdown()


@pytest.fixture
async def session() -> AsyncGenerator[aiohttp.ClientSession]:
    """One real client session per test — closed by the fixture."""
    async with aiohttp.ClientSession() as client:
        yield client


@pytest.fixture
async def make_sse(
    agent_server: FakeAgentServer, session: aiohttp.ClientSession
) -> AsyncGenerator[Callable[..., SSETransport]]:
    """Transport factory bound to the fake agent; every instance is stopped."""
    created: list[SSETransport] = []

    def _make(
        *,
        stream_interval: float = 0.5,
        reauth: AsyncMock | None = None,
        identity_refresh: AsyncMock | None = None,
        options_refresh: AsyncMock | None = None,
        coordinator: MagicMock | None = None,
        warner: SectionErrorWarner | None = None,
    ) -> SSETransport:
        transport = SSETransport(
            api=JetsonApi(
                session=session, host="127.0.0.1", port=agent_server.port, token=TOKEN
            ),
            reauth=reauth if reauth is not None else AsyncMock(),
            session=session,
            host="127.0.0.1",
            port=agent_server.port,
            token=TOKEN,
            stream_interval=stream_interval,
            identity_refresh=identity_refresh,
            options_refresh=options_refresh,
            warner=warner,
        )
        if coordinator is not None:
            transport.attach_coordinator(coordinator)
        created.append(transport)
        return transport

    yield _make
    for transport in created:
        await transport.stop()


async def wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    """Poll ``predicate`` until true; raise ``AssertionError`` on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met within the timeout")
        await asyncio.sleep(0.02)


async def test_section_errors_in_status_frames_warn_deduped(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Per-section errors in status frames log the deduped WARNING on the
    SSE path too(never mode-dependent)."""
    clock = {"calls": 0}

    def fake_clock() -> float:
        clock["calls"] += 1
        # warn → deduped inside the hour → window expired → warn again
        return 1000.0 if clock["calls"] <= 2 else 4601.0

    warner = SectionErrorWarner(logging.getLogger(_LOGGER_NAME), clock=fake_clock)
    agent_server.frames = [
        HELLO_FRAME,
        status_frame(1.0),
        status_frame(2.0),
        status_frame(3.0),
    ]
    agent_server.hold_open = True
    transport = make_sse(warner=warner)

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        await transport.start()
        await wait_for(lambda: transport._latest is not None)
        await asyncio.sleep(0.2)  # let the remaining frames dispatch
        records = sum("unavailable" in r.getMessage() for r in caplog.records)

    # The gpu error section of valid_status_payload warns twice: once, then
    # again after the dedupe window — across three frames in one stream.
    assert records == 2


async def test_hello_then_status_frames_push_into_coordinator(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
) -> None:
    """hello + status frames parse and push; ping comments are ignored."""
    agent_server.frames = [
        HELLO_FRAME,
        status_frame(1.0, event_id=1),
        status_frame(2.0, event_id=2),
        PING_LINE,
    ]
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator)

    assert isinstance(transport, AgentTransport)
    await transport.start()
    await wait_for(lambda: coordinator.async_set_updated_data.call_count == 2)

    pushed = [c.args[0] for c in coordinator.async_set_updated_data.call_args_list]
    assert all(isinstance(snapshot, AgentSnapshot) for snapshot in pushed)
    assert pushed[0].device_id == DEVICE_ID
    assert pushed[1].uptime == 2.0
    coordinator.async_set_update_error.assert_not_called()
    assert transport.stream_connected
    assert transport.last_event_id == "2"
    assert transport.reconnect_count == 0
    # The request carries the token and the requested stream interval.
    assert agent_server.auth_headers == [f"Bearer {TOKEN}"]
    assert agent_server.query_intervals == ["0.5"]


async def test_notice_triggers_identity_refresh(
    agent_server: FakeAgentServer, make_sse: Callable[..., SSETransport]
) -> None:
    """A ``notice`` frame re-reads identity through the injected hook."""
    agent_server.frames = [HELLO_FRAME, status_frame(1.0), NOTICE_FRAME]
    agent_server.hold_open = True
    identity_refresh = AsyncMock()
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator, identity_refresh=identity_refresh)

    await transport.start()
    # the hello of this fresh stream fires a refresh too — plus the
    # notice: two re-reads for hello+notice.
    await wait_for(lambda: identity_refresh.await_count == 2)
    assert coordinator.async_set_updated_data.call_count == 1


async def test_hello_triggers_identity_refresh(
    agent_server: FakeAgentServer, make_sse: Callable[..., SSETransport]
) -> None:
    """A stream ``hello`` re-reads identity — a fresh
    connection means a (possibly) fresh process, and after an agent
    self-upgrade the cached identity is stale until this converges it."""
    agent_server.frames = [HELLO_FRAME, status_frame(1.0)]
    agent_server.hold_open = True
    identity_refresh = AsyncMock()
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator, identity_refresh=identity_refresh)

    await transport.start()
    await wait_for(lambda: identity_refresh.await_count == 1)
    assert coordinator.async_set_updated_data.call_count == 1


async def test_hello_and_notice_trigger_options_refresh(
    agent_server: FakeAgentServer, make_sse: Callable[..., SSETransport]
) -> None:
    """Every ``hello``/``notice`` idempotently re-pushes services options."""
    agent_server.frames = [HELLO_FRAME, status_frame(1.0), NOTICE_FRAME]
    agent_server.hold_open = True
    options_refresh = AsyncMock()
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator, options_refresh=options_refresh)

    await transport.start()
    await wait_for(lambda: options_refresh.await_count == 2)
    assert coordinator.async_set_updated_data.call_count == 1


async def test_slow_options_refresh_does_not_stall_frames_or_trip_watchdog(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
) -> None:
    """A slow options hook runs in the background; status frames keep flowing."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_options_refresh() -> None:
        started.set()
        await release.wait()

    agent_server.frames = [
        HELLO_FRAME,
        *(status_frame(float(i)) for i in range(1, 8)),
    ]
    agent_server.frame_delay = 0.3
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(
        stream_interval=0.5,
        coordinator=coordinator,
        options_refresh=slow_options_refresh,
    )

    await transport.start()
    await wait_for(started.is_set)
    # Watchdog window is 1.5 s; statuses arrive every 0.3 s while the hook is
    # still blocked — the reader must keep draining frames without reconnecting.
    await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 3, 5.0)
    assert agent_server.event_connections == 1
    assert transport.reconnect_count == 0
    release.set()


async def test_options_refresh_coalesces_triggers_and_stop_cancels_hook(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
) -> None:
    """Concurrent hello/notice triggers coalesce; stop cancels a blocked hook."""
    calls = 0
    first_started = asyncio.Event()
    release = asyncio.Event()

    async def slow_options_refresh() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_started.set()
            await release.wait()

    agent_server.frames = [
        HELLO_FRAME,
        NOTICE_FRAME,
        NOTICE_FRAME,
        NOTICE_FRAME,
    ]
    agent_server.hold_open = True
    transport = make_sse(options_refresh=slow_options_refresh)

    await transport.start()
    await wait_for(first_started.is_set)
    await asyncio.sleep(0.1)  # let all notice frames dispatch while blocked
    assert calls == 1
    release.set()
    await wait_for(lambda: calls == 2)
    await asyncio.sleep(0.1)
    assert calls == 2  # one coalesced follow-up, not one per notice

    # A hook blocked forever is still cancelled promptly by stop().
    stuck = asyncio.Event()

    async def stuck_options_refresh() -> None:
        stuck.set()
        await forever.wait()

    forever = asyncio.Event()
    agent_server.frames = [HELLO_FRAME]
    agent_server.hold_open = True
    another = make_sse(options_refresh=stuck_options_refresh)
    await another.start()
    await wait_for(stuck.is_set)
    await asyncio.wait_for(another.stop(), timeout=2.0)
    assert another._options_refresh_task is None


async def test_last_event_id_sent_on_reconnect(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconnect resumes with ``Last-Event-ID`` (gap heals via next frame)."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.01)
    agent_server.frames = [status_frame(1.0, event_id=7)]  # hold_open False
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: agent_server.event_connections >= 2, 15.0)

    assert agent_server.event_id_headers[:2] == [None, "7"]
    assert transport.reconnect_count == 1
    assert coordinator.async_set_updated_data.call_count >= 1


async def test_frame_gap_marks_unavailable_and_reconnects(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No frame for 3×interval ⇒ failure path + reconnect that heals."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    monkeypatch.setattr(transport_sse, "_RECONNECT_CAP_SECONDS", 0.2)
    agent_server.frames = [HELLO_FRAME, status_frame(1.0)]
    agent_server.hold_open = True  # silence after the first frame
    coordinator = MagicMock()
    transport = make_sse(stream_interval=0.5, coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: coordinator.async_set_update_error.call_count >= 1, 8.0)

    err = coordinator.async_set_update_error.call_args.args[0]
    assert isinstance(err, UpdateFailed)
    assert "stale" in str(err)
    # The reconnect replays the frames — the coordinator recovers by push.
    await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 2, 8.0)
    assert transport.reconnect_count >= 1


async def test_fallback_after_two_failed_connects_and_poll_delegation(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2 failed connects ⇒ poll fallback with growing backoff; polls delegate."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    monkeypatch.setattr(transport_sse, "_RECONNECT_CAP_SECONDS", 0.5)
    monkeypatch.setattr(transport_sse, "_SSE_RETRY_SECONDS", 300.0)
    agent_server.events_status = 500
    transport = make_sse()

    await transport.start()
    await wait_for(lambda: transport.fallback_active)

    assert agent_server.event_connections == 2  # exactly the two failures
    # The backoff grew between attempts (base 0.05 s, first exponent).
    gap = agent_server.connection_times[1] - agent_server.connection_times[0]
    assert gap >= 0.04
    # Polling now drives updates through the delegated PollTransport.
    snapshot = await transport.update_snapshot()
    assert isinstance(snapshot, AgentSnapshot)
    assert agent_server.status_calls >= 1
    # No further event-stream attempts while the fallback holds.
    await asyncio.sleep(0.15)
    assert agent_server.event_connections == 2


async def test_sse_retry_after_fallback_restores_stream(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 5-min retry timer (shrunk here) returns the transport to SSE."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    monkeypatch.setattr(transport_sse, "_SSE_RETRY_SECONDS", 0.2)
    agent_server.events_status = 500
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: transport.fallback_active)

    # The agent heals: the stream is healthy again.
    agent_server.events_status = 200
    agent_server.frames = [status_frame(3.0, event_id=9)]
    agent_server.hold_open = True
    await wait_for(
        lambda: not transport.fallback_active and transport.stream_connected, 6.0
    )
    await wait_for(lambda: coordinator.async_set_updated_data.call_count == 1)
    assert transport.last_event_id == "9"


async def test_401_mid_stream_reauth_once_per_episode(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stream ending in 401 dispatches the reauth hook once per episode."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    monkeypatch.setattr(transport_sse, "_SSE_RETRY_SECONDS", 300.0)
    agent_server.events_status = 401
    reauth = AsyncMock()
    transport = make_sse(reauth=reauth)

    await transport.start()
    await wait_for(lambda: agent_server.event_connections >= 2)
    await asyncio.sleep(0.1)  # give a second (deduped) dispatch room to occur

    assert reauth.await_count == 1


async def test_malformed_frame_skipped_and_counted(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A bad status frame is skipped, counted, and debug-logged."""
    agent_server.frames = [BAD_FRAME, status_frame(5.0)]
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
        await transport.start()
        await wait_for(lambda: coordinator.async_set_updated_data.call_count == 1)

    assert transport.malformed_frames == 1
    assert coordinator.async_set_updated_data.call_args.args[0].uptime == 5.0
    assert any("malformed" in record.getMessage() for record in caplog.records)


async def test_rapid_frames_all_pushed_in_order_slow_consumer(
    agent_server: FakeAgentServer, make_sse: Callable[..., SSETransport]
) -> None:
    """No internal queue: 200 rapid frames all arrive, in order, under a
    slow consumer — the server's write position keeps advancing (TCP
    backpressure), nothing is coalesced away or buffered unboundedly."""
    agent_server.frames = [status_frame(float(i), event_id=i) for i in range(200)]
    agent_server.hold_open = True
    coordinator = MagicMock()
    coordinator.async_set_updated_data.side_effect = lambda snapshot: time.sleep(
        0.001
    )  # slow consumer
    transport = make_sse(coordinator=coordinator)

    await transport.start()
    await wait_for(
        lambda: coordinator.async_set_updated_data.call_count == 200, timeout=15.0
    )

    uptimes = [
        c.args[0].uptime for c in coordinator.async_set_updated_data.call_args_list
    ]
    assert uptimes == [float(i) for i in range(200)]
    assert transport.last_event_id == "199"


async def test_update_snapshot_raises_before_first_frame_and_when_stale(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``update_snapshot`` arms the loop lazily and reports staleness."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(transport_sse, "monotonic", lambda: clock["now"])
    agent_server.frames = [status_frame(9.0, event_id=1)]
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(coordinator=coordinator)

    # Lazy start: no ``start()`` call — the first refresh still arms the loop.
    with pytest.raises(UpdateFailed, match="not delivered"):
        await transport.update_snapshot()
    await wait_for(lambda: coordinator.async_set_updated_data.call_count == 1)

    snapshot = await transport.update_snapshot()
    assert snapshot.uptime == 9.0

    clock["now"] += 3 * 0.5 + 0.5  # past the 3×interval availability window
    with pytest.raises(UpdateFailed, match="stale"):
        await transport.update_snapshot()


async def test_stop_is_idempotent_and_keeps_shared_session(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    session: aiohttp.ClientSession,
) -> None:
    """Stop disarms the stream; the entry-owned session is never closed."""
    agent_server.frames = [status_frame(1.0)]
    agent_server.hold_open = True
    transport = make_sse()

    await transport.start()
    await wait_for(lambda: transport.stream_connected)
    await transport.stop()
    await transport.stop()  # idempotent

    assert not transport.stream_connected
    assert not session.closed


async def test_coordinator_init_binds_sse_transport_as_push_sink(
    hass: Any,
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
) -> None:
    """``JetsonCoordinator.__init__`` attaches the sink; frames reach ``data``."""
    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA))
    transport = make_sse(stream_interval=1.0)
    coordinator = JetsonCoordinator(hass, entry, transport, interval=1.0)

    agent_server.frames = [status_frame(4.0)]
    agent_server.hold_open = True
    await transport.start()
    await wait_for(lambda: coordinator.data is not None)

    assert coordinator.available
    assert coordinator.last_update_success_time is not None
    assert isinstance(coordinator.data, AgentSnapshot)
    assert coordinator.data.uptime == 4.0


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, SSETransport),  # default mode is sse
        ({CONF_MODE: MODE_SSE}, SSETransport),
        ({CONF_MODE: MODE_POLL}, PollTransport),
    ],
)
async def test_factory_selects_transport_by_mode(
    options: dict[str, Any],
    expected: type[AgentTransport],
    agent_server: FakeAgentServer,
    session: aiohttp.ClientSession,
) -> None:
    """The factory reads ``entry.options`` mode and builds the right class."""
    entry = MockConfigEntry(domain=DOMAIN, options=options)
    api = JetsonApi(
        session=session, host="127.0.0.1", port=agent_server.port, token=TOKEN
    )
    transport = create_transport(
        entry,
        api,
        reauth=AsyncMock(),
        session=session,
        host="127.0.0.1",
        port=agent_server.port,
        token=TOKEN,
    )

    assert isinstance(transport, expected)
    if isinstance(transport, SSETransport):
        await transport.stop()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, 2.0),  # default mode sse -> default stream interval
        ({CONF_STREAM_INTERVAL: 0.1}, 1.0),  # lower clamp
        ({CONF_STREAM_INTERVAL: 120}, 60.0),  # upper clamp
        ({CONF_STREAM_INTERVAL: "3"}, 3.0),  # coerced
        ({CONF_STREAM_INTERVAL: "abc"}, 2.0),  # garbage -> default
        ({CONF_STREAM_INTERVAL: None}, 2.0),
        ({CONF_STREAM_INTERVAL: float("nan")}, 2.0),  # NaN -> default
        ({CONF_STREAM_INTERVAL: float("inf")}, 2.0),  # inf -> default
        ({CONF_STREAM_INTERVAL: float("-inf")}, 2.0),
        ({CONF_STREAM_INTERVAL: -2}, 1.0),  # negative -> lower clamp
        ({CONF_MODE: MODE_POLL}, 5.0),  # poll default
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: 1}, 2.0),  # poll floor only
    ],
)
def test_resolve_interval_mode_aware(options: dict[str, Any], expected: float) -> None:
    """Interval resolution: sse clamps 1–60 (2 s default), poll keeps its 2 s floor."""
    assert resolve_interval(options) == expected


@pytest.mark.parametrize(
    ("options", "expected_section"),
    [
        ({CONF_TELEMETRY_SECTIONS: ["cpu", "health"]}, "cpu,health"),
        # absent option -> no sections param => agent serves legacy full set
        ({}, None),
        ({CONF_TELEMETRY_SECTIONS: []}, None),
        ({CONF_MODE: MODE_POLL, CONF_TELEMETRY_SECTIONS: ["gpu"]}, "gpu"),
    ],
)
async def test_factory_threads_telemetry_sections(
    options: dict[str, Any],
    expected_section: str | None,
    agent_server: FakeAgentServer,
    session: aiohttp.ClientSession,
) -> None:
    """Both transports carry the ``?sections=`` narrowing from options."""
    entry = MockConfigEntry(domain=DOMAIN, options=dict(options))
    api = JetsonApi(
        session=session, host="127.0.0.1", port=agent_server.port, token=TOKEN
    )
    transport = create_transport(
        entry,
        api,
        reauth=AsyncMock(),
        session=session,
        host="127.0.0.1",
        port=agent_server.port,
        token=TOKEN,
    )

    assert transport._sections == expected_section  # noqa: SLF001 — wiring check
    if isinstance(transport, SSETransport):
        # the poll fallback inherits the narrowing too
        transport._enter_fallback()
        assert transport._fallback is not None
        assert transport._fallback._sections == expected_section  # noqa: SLF001
        await transport.stop()


async def test_ping_only_keepalive_triggers_frame_gap_watchdog(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pings keep TCP alive but do not count as status frames."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    agent_server.frames = [HELLO_FRAME]
    agent_server.hold_open = True
    agent_server.ping_interval = 0.2  # < sock_read 1.5 s — pings reset the socket
    coordinator = MagicMock()
    transport = make_sse(stream_interval=0.5, coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: coordinator.async_set_update_error.call_count >= 1, 5.0)
    err = coordinator.async_set_update_error.call_args.args[0]
    assert isinstance(err, UpdateFailed)
    assert "stale" in str(err)
    await wait_for(lambda: agent_server.event_connections >= 2, 5.0)


async def test_listener_exception_triggers_reconnect_not_task_death(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A listener exception is isolated and ends the connection to reconnect."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    agent_server.frames = [status_frame(1.0, event_id=1)]
    agent_server.hold_open = True
    calls = {"n": 0}

    def push(snapshot: AgentSnapshot) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("listener boom")

    coordinator = MagicMock()
    coordinator.async_set_updated_data.side_effect = push
    transport = make_sse(coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 2, 5.0)
    assert coordinator.async_set_update_error.call_count >= 1
    assert agent_server.event_connections >= 2
    assert transport._stream_task is not None
    assert not transport._stream_task.done()


async def test_listener_exception_falls_back_to_poll_after_repeated_failures(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated listener failures fall back to polling instead of killing."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    agent_server.frames = [status_frame(1.0, event_id=1)]
    agent_server.hold_open = True
    coordinator = MagicMock()
    coordinator.async_set_updated_data.side_effect = RuntimeError("listener boom")
    transport = make_sse(coordinator=coordinator)

    await transport.start()
    await wait_for(lambda: transport.fallback_active, 5.0)
    assert transport._retry_task is not None
    assert not transport._retry_task.done()
    snapshot = await transport.update_snapshot()
    assert isinstance(snapshot, AgentSnapshot)


async def test_delta_status_frames_merge_onto_last_full_payload(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opt-in delta frames merge onto the last full snapshot before parsing."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.05)
    patch = {
        "t": "d",
        "s": {
            "meta": {"t": "d", "s": {"uptime": {"t": "v", "v": 99.0}}},
            "sections": {
                "t": "d",
                "s": {
                    "cpu": {
                        "t": "d",
                        "s": {
                            "total": {
                                "t": "d",
                                "s": {"user": {"t": "v", "v": 37.5}},
                            }
                        },
                    }
                },
            },
        },
    }
    agent_server.frames = [
        HELLO_FRAME,
        keyframe_status_frame(1.0, frame_seq=1, epoch="e1", event_id=1),
        delta_status_frame(patch, event_id=2, epoch="e1", base=1, seq=2),
    ]
    coordinator = MagicMock()
    transport = make_sse(stream_interval=0.5, coordinator=coordinator)
    await transport.start()
    try:
        await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 2, 5.0)
        snapshot = coordinator.async_set_updated_data.call_args_list[-1].args[0]
        assert snapshot.uptime == 99.0
        assert snapshot.sections["cpu"] == {"total": {"user": 37.5}}
        assert transport._payload_seq == 2  # noqa: SLF001 — seq advanced
        assert transport._payload_epoch == "e1"  # noqa: SLF001
        assert "__seq__" not in (transport._last_payload or {})  # noqa: SLF001
    finally:
        await transport.stop()


async def test_legacy_delta_without_metadata_still_merges(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
) -> None:
    """Backward compat: a metadata-less legacy full+delta pair merges."""
    patch = {
        "t": "d",
        "s": {"meta": {"t": "d", "s": {"uptime": {"t": "v", "v": 42.0}}}},
    }
    agent_server.frames = [
        HELLO_FRAME,
        status_frame(1.0, event_id=1),
        delta_status_frame(patch, event_id=2, epoch=None, base=None, seq=None),
    ]
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(stream_interval=0.5, coordinator=coordinator)
    await transport.start()
    try:
        await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 2, 5.0)
        snapshot = coordinator.async_set_updated_data.call_args_list[-1].args[0]
        assert snapshot.uptime == 42.0
        assert agent_server.event_connections == 1
        assert transport.malformed_frames == 0
    finally:
        await transport.stop()


@pytest.mark.parametrize(
    ("bad_delta", "label"),
    [
        (
            lambda: delta_status_frame(
                {
                    "t": "d",
                    "s": {"meta": {"t": "d", "s": {"uptime": {"t": "v", "v": 5.0}}}},
                },
                event_id=2,
                epoch="e1",
                base=99,
                seq=2,
            ),
            "base-mismatch",
        ),
        (
            lambda: delta_status_frame(
                {"t": "bogus"}, event_id=2, epoch="e1", base=1, seq=2
            ),
            "malformed-node",
        ),
        (
            lambda: delta_status_frame(
                {
                    "t": "d",
                    "s": {"meta": {"t": "d", "s": {"uptime": {"t": "v", "v": "bad"}}}},
                },
                event_id=2,
                epoch="e1",
                base=1,
                seq=2,
            ),
            "parse-failure",
        ),
        (
            lambda: delta_status_frame(
                {
                    "t": "d",
                    "s": {"meta": {"t": "d", "s": {"uptime": {"t": "v", "v": 5.0}}}},
                },
                event_id=2,
                epoch=None,
                base=None,
                seq=None,
            ),
            "missing-metadata",
        ),
    ],
)
async def test_bad_delta_forces_reconnect_and_full_keyframe_heals(
    agent_server: FakeAgentServer,
    make_sse: Callable[..., SSETransport],
    monkeypatch: pytest.MonkeyPatch,
    bad_delta: Callable[[], bytes],
    label: str,
) -> None:
    """A bad delta must reset the base and reconnect; the next keyframe heals."""
    monkeypatch.setattr(transport_sse, "_RECONNECT_BASE_SECONDS", 0.01)
    agent_server.connection_frames = [
        [
            HELLO_FRAME,
            keyframe_status_frame(1.0, frame_seq=1, epoch="e1", event_id=1),
            bad_delta(),
        ],
        [
            HELLO_FRAME,
            keyframe_status_frame(7.0, frame_seq=1, epoch="e2", event_id=10),
        ],
    ]
    agent_server.hold_open = True
    coordinator = MagicMock()
    transport = make_sse(stream_interval=0.5, coordinator=coordinator)
    try:
        await transport.start()
        await wait_for(lambda: agent_server.event_connections >= 2, 10.0)
        await wait_for(lambda: coordinator.async_set_updated_data.call_count >= 2, 10.0)
        snapshot = coordinator.async_set_updated_data.call_args_list[-1].args[0]
        assert snapshot.uptime == 7.0, label
        assert transport.malformed_frames >= 1
        assert transport.reconnect_count >= 1
    finally:
        await transport.stop()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, 5.0),
        ({CONF_TIMEOUT_CONNECT: 12}, 12.0),
        ({CONF_TIMEOUT_CONNECT: 0.5}, 1.0),
        ({CONF_TIMEOUT_CONNECT: 120}, 60.0),
        ({CONF_TIMEOUT_CONNECT: "junk"}, 5.0),
    ],
)
async def test_factory_threads_connect_timeout(
    options: dict[str, Any],
    expected: float,
    agent_server: FakeAgentServer,
    session: aiohttp.ClientSession,
) -> None:
    """The SSE transport receives the resolved connect timeout option."""
    entry = MockConfigEntry(domain=DOMAIN, options=dict(options))
    api = JetsonApi(
        session=session, host="127.0.0.1", port=agent_server.port, token=TOKEN
    )
    transport = create_transport(
        entry,
        api,
        reauth=AsyncMock(),
        session=session,
        host="127.0.0.1",
        port=agent_server.port,
        token=TOKEN,
    )
    assert isinstance(transport, SSETransport)
    assert transport._connect_timeout == expected  # noqa: SLF001 — wiring check
    await transport.stop()
