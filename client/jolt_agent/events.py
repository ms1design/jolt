# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""SSE telemetry stream: ``GET /api/v1/events`` — the server half of

Frame contract (mirrors the integration-side reader in ``transport_sse.py``):

- on connect ``event: hello`` carrying ``{agent, device_id, rev, interval}``;
- one ``event: status`` frame per tick with the FULL snapshot JSON — the
  exact payload ``GET /api/v1/status`` serves (single assembly point in
  ``app.py``, so the two transports cannot drift) — with a monotonic
  ``id:``; gaps mean missed ticks, which the client tolerates by design
  (the next full snapshot heals);
- ``: ping`` comments whenever the tick cadence exceeds
 :data:`PING_INTERVAL_SECONDS` (on faster streams data frames carry
  liveness; wording per the keepalive contract);
- ``event: notice`` on agent-level changes (identity rev bump, capabilities
  change, inference-services change) — the integration re-reads
  ``/identity`` on any notice.

Backpressure is keep-last, never a queue: frames are written inline in the
connection's own loop, so a slow consumer is plain TCP backpressure — when
a write stalls, the ticks in between are skipped (the next frame is
assembled only after the stalled write completes, so the consumer always
receives the most recent state, never a backlog). Memory stays bounded
regardless of consumer speed.

Lifecycle: the handler coroutine IS the per-connection loop (no extra
tasks to leak); a client disconnect surfaces as a write failure — or, when
idle, at the next keepalive write — and ends the loop cleanly; server
shutdown cancels the handler and ``finally`` unsubscribes. Multiple
concurrent clients each run their own loop (Nx snapshot-assembly cost at
these rates — accepted; ``registry.snapshot`` is async, so assembly never
blocks the event loop).

Note: TCP-level keepalive is deliberately not set — aiohttp's ``TCPSite``
exposes the listening sockets only through private API; the 15 s ``: ping``
comment plus write-failure monitoring carry the same liveness signal.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Any

from aiohttp import web

from jolt_agent.config import clamp_interval
from jolt_agent.identity import IdentityResolver
from jolt_agent.providers import ProviderRegistry
from jolt_agent.providers.base import SECTIONS

# HTTP constants. Mirrored locally on purpose (same reason as control.py /
# services/probe.py): ``app.py`` imports this module, so importing back
# would be a cycle. Exception: REQUEST_ID_KEY lives HERE — it is a single
# shared web.AppKey object (identity, not name, is its equality) minted in
# the leaf module both sides import; ``app.py`` re-exports it.
API_PREFIX = "/api/v1"
REQUEST_ID_HEADER = "X-Request-Id"
REQUEST_ID_KEY = web.RequestKey("request_id", str)

LOGGER = logging.getLogger("jolt_agent.events")

#: Keepalive comment cadence(``: ping`` every 15 s).
PING_INTERVAL_SECONDS = 15.0

# Notice reasons — the integration re-reads /identity on any of them.
NOTICE_IDENTITY = "identity_changed"
NOTICE_CAPABILITIES = "capabilities_changed"
NOTICE_SERVICES = "services_changed"

#: Builds one full status payload — the exact ``GET /status`` response dict.
StatusPayloadBuilder = Callable[[Sequence[str]], Awaitable[dict[str, Any]]]
#: Reads identity through the app's crash-safe path (fallback on failure).
IdentityReader = Callable[[], Awaitable[dict[str, Any]]]


class _Subscriber:
    """One live stream connection: its write target plus wake/notice channel."""

    def __init__(self, response: web.StreamResponse) -> None:
        self.response = response
        self.wake = asyncio.Event()
        self._notice: str | None = None

    def post(self, reason: str) -> None:
        """Record a notice reason (first one wins until delivered) and wake."""
        if self._notice is None:
            self._notice = reason
        self.wake.set()

    def take_notice(self) -> str | None:
        """Pop the pending notice reason (``None`` when nothing is pending)."""
        reason, self._notice = self._notice, None
        return reason


class EventBroker:
    """Fan-out hub for ``notice`` frames (services/identity changes).

    Streams subscribe on connect; agent-level changes publish a reason to
    every live subscriber. ``publish`` never touches the network — it only
    sets each subscriber's wake event; the connection's own loop writes the
    frame, so a stalled stream can never block the publisher.

    ``arm_notice`` is the one-shot variant for changes that land while NO
    stream can be live: a post-upgrade restart completes
    its boot handshake before aiohttp accepts any connection, so a
    ``publish`` at that moment would reach nobody. The armed reason rides
    the FIRST ``subscribe`` instead — its stream writes the notice right
    after ``hello``.
    """

    def __init__(self) -> None:
        self._subscribers: set[_Subscriber] = set()
        self._armed: str | None = None

    @property
    def active_streams(self) -> int:
        """Number of live stream connections (diagnostics + tests)."""
        return len(self._subscribers)

    def arm_notice(self, reason: str) -> None:
        """Arm a one-shot notice for the next stream connection.

        Last arm wins until consumed; ``subscribe`` delivers it to the
        first connection and clears it — one consumer acting on the change
        is the point (the integration re-reads ``/identity``), a second
        stream sees a plain hello.
        """
        self._armed = reason

    def subscribe(self, response: web.StreamResponse) -> _Subscriber:
        """Register one prepared stream response (consuming any armed notice)."""
        subscriber = _Subscriber(response)
        self._subscribers.add(subscriber)
        if self._armed is not None:
            reason, self._armed = self._armed, None
            subscriber.post(reason)
        return subscriber

    def unsubscribe(self, subscriber: _Subscriber) -> None:
        """Drop one stream (idempotent — safe to call from ``finally``)."""
        self._subscribers.discard(subscriber)

    async def publish(self, reason: str) -> None:
        """Wake every subscriber with a notice reason."""
        for subscriber in tuple(self._subscribers):
            subscriber.post(reason)


KEY_EVENTS = web.AppKey("jolt_events", EventBroker)


def register_events_routes(
    app: web.Application,
    *,
    broker: EventBroker,
    status_payload: StatusPayloadBuilder,
    registry: ProviderRegistry,
    identity: IdentityResolver,
    identity_reader: IdentityReader,
    default_interval: float,
) -> None:
    """Attach ``GET /api/v1/events`` (called once from ``create_app``).

    ``status_payload`` builds the frame payload — ``app.py`` injects the
    very same assembly the ``/status`` route uses, so the two transports
    cannot drift. ``default_interval`` is the config interval used when the
    request omits ``?interval=``; the query value is clamped into the jtop
    band per connection.
    """

    async def handler(request: web.Request) -> web.StreamResponse:
        return await _serve_event_stream(
            request,
            broker=broker,
            status_payload=status_payload,
            registry=registry,
            identity=identity,
            identity_reader=identity_reader,
            default_interval=default_interval,
        )

    app.router.add_get(f"{API_PREFIX}/events", handler)


def parse_sections(raw: str | None) -> list[str]:
    """Parse ``?sections=a,b`` into a deduplicated, ordered list.

    Unknown names are dropped by the registry snapshot path; missing or
    empty query falls back to the full canonical SECTIONS — a partial
    request can narrow, never silently serve nothing.
    """
    sections: list[str] = []
    for candidate in (raw or "").split(","):
        candidate = candidate.strip()
        if candidate and candidate not in sections:
            sections.append(candidate)
    return sections or list(SECTIONS)


def _requested_interval(request: web.Request, default_interval: float) -> float:
    """Parse ``?interval=`` into the clamped band; missing/empty => default."""
    raw = request.query.get("interval")
    if raw is None or not raw.strip():
        return default_interval
    try:
        value = float(raw)
    except ValueError:
        raise web.HTTPBadRequest(reason="interval must be a number") from None
    return clamp_interval(value)


async def _write_event(
    response: web.StreamResponse,
    event: str,
    payload: dict[str, Any] | None,
    event_id: int | None = None,
) -> None:
    """Write one SSE frame (CRLF line endings).

    ``payload=None`` writes a keepalive comment frame (``: <event>``).
    """
    if payload is None:
        frame = f": {event}\r\n\r\n"
    else:
        head = f"event: {event}\r\n"
        if event_id is not None:
            head += f"id: {event_id}\r\n"
        frame = f"{head}data: {json.dumps(payload)}\r\n\r\n"
    await response.write(frame.encode("utf-8"))


def _caps_digest(capabilities: dict[str, Any]) -> str:
    """Stable digest of a capabilities block (change detection)."""
    return json.dumps(capabilities, sort_keys=True, default=str)


async def _hello_payload(
    identity: IdentityResolver,
    identity_reader: IdentityReader,
    interval: float,
) -> dict[str, Any]:
    """The ``hello`` frame data: identity digest + effective stream interval."""
    resolved = await identity_reader()
    return {
        "agent": resolved.get("agent"),
        "device_id": resolved.get("device_id"),
        "rev": identity.rev,
        "interval": interval,
    }


async def _serve_event_stream(
    request: web.Request,
    *,
    broker: EventBroker,
    status_payload: StatusPayloadBuilder,
    registry: ProviderRegistry,
    identity: IdentityResolver,
    identity_reader: IdentityReader,
    default_interval: float,
) -> web.StreamResponse:
    """Serve one ``GET /api/v1/events`` connection (the route handler)."""
    interval = _requested_interval(request, default_interval)
    sections = parse_sections(request.query.get("sections"))
    response = web.StreamResponse(
        status=200,
        reason="OK",
        headers={
            "Content-Type": "text/event-stream",
            # The request-id middleware echoes AFTER the handler returns —
            # too late once a prepared stream's headers are on the wire —
            # so the echo happens here instead. The AppKey is authoritative
            # (the middleware minted it before this handler ran); the uuid
            # fallback only covers bare-app tests without the middleware.
            REQUEST_ID_HEADER: request.get(REQUEST_ID_KEY)
            or request.headers.get(REQUEST_ID_HEADER)
            or uuid.uuid4().hex,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
    await response.prepare(request)
    subscriber = broker.subscribe(response)
    try:
        await _run_stream(
            response,
            subscriber,
            status_payload,
            registry,
            identity,
            identity_reader,
            interval,
            sections,
        )
    except OSError:
        # The peer went away and a write failed — the stream is simply over.
        LOGGER.debug("event stream ended: client disconnected")
    finally:
        broker.unsubscribe(subscriber)
    return response


async def _run_stream(
    response: web.StreamResponse,
    subscriber: _Subscriber,
    status_payload: StatusPayloadBuilder,
    registry: ProviderRegistry,
    identity: IdentityResolver,
    identity_reader: IdentityReader,
    interval: float,
    sections: Sequence[str],
) -> None:
    """The per-connection emission loop: hello -> status ticks + pings + notices.

    Each iteration wakes on the earliest of (next tick, keepalive deadline,
    a published notice). A wake that lands while a frame is being written is
    not lost — the notice rides the next iteration, which then runs
    immediately. Writes are inline: a stalled write delays (and thereby
    coalesces away) the ticks between, never queues them.
    """
    # Change-detection baselines are taken BEFORE hello: a capability or
    # identity change landing during connect must not be swallowed.
    last_rev = identity.rev
    last_caps = _caps_digest(registry.capabilities)
    await _write_event(response, "hello", await _hello_payload(identity, identity_reader, interval))
    seq = 0
    next_tick = 0.0  # first snapshot immediately after hello
    next_ping = time.monotonic() + PING_INTERVAL_SECONDS
    while True:
        now = time.monotonic()
        wait_for = min(max(next_tick - now, 0.0), max(next_ping - now, 0.0))
        # distinct TimeoutError classes on py3.10 — suppress both
        with suppress(TimeoutError, asyncio.TimeoutError):
            await asyncio.wait_for(subscriber.wake.wait(), wait_for)
        subscriber.wake.clear()
        now = time.monotonic()
        pending = subscriber.take_notice()
        if pending is None and now >= next_ping and now < next_tick:
            # Idle window: keepalive comment only — the tick cadence is untouched.
            await _write_event(response, "ping", None)
            next_ping = time.monotonic() + PING_INTERVAL_SECONDS
            continue
        if pending is not None:
            await _write_event(response, "notice", {"reason": pending})
        if identity.rev != last_rev:
            last_rev = identity.rev
            await _write_event(response, "notice", {"reason": NOTICE_IDENTITY, "rev": last_rev})
        caps = _caps_digest(registry.capabilities)
        if caps != last_caps:
            last_caps = caps
            await _write_event(response, "notice", {"reason": NOTICE_CAPABILITIES})
        seq += 1
        await _write_event(response, "status", await status_payload(sections), seq)
        stamped = time.monotonic()
        next_tick = stamped + interval
        next_ping = stamped + PING_INTERVAL_SECONDS


__all__ = [
    "KEY_EVENTS",
    "NOTICE_CAPABILITIES",
    "NOTICE_IDENTITY",
    "NOTICE_SERVICES",
    "PING_INTERVAL_SECONDS",
    "EventBroker",
    "register_events_routes",
]
