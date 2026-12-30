"""SSE stream transport: push telemetry from ``GET /api/v1/events``.

v1's primary transport : one ``event: status`` frame per tick carrying
the FULL snapshot JSON (self-healing — no delta reassembly), ``event: hello``
on connect, ``: ping`` keepalive comments, and ``event: notice`` for
agent-level changes (upgrade/capabilities ⇒ the integration re-reads
``/identity``). Hand-rolled reader on the shared aiohttp session — **no new
dependency**.

The transport implements the SAME ``AgentTransport`` interface as the poll
transport, but push-style: every status frame runs through the single
``parse_status_payload`` extraction point and is pushed into the coordinator
via ``async_set_updated_data``. Availability stays coordinator-owned: a frame
gap of ``3×interval`` drives the coordinator's failure path
(``async_set_update_error``) exactly like a failed poll, and a stale
``update_snapshot`` raises ``UpdateFailed`` so the coordinator's own timer can
never miss a dead stream.

Failure handling:

- reconnect with exponential backoff; ``Last-Event-ID`` is sent on reconnect
  (a gap just means missed ticks — the next full snapshot heals; no replay
  buffer client-side);
- 401 ends the stream ⇒ reauth hook, deduped once per episode;
- 2 failed connects in a row ⇒ automatic fallback to ``PollTransport`` (the
  same failure taxonomy), with the SSE stream retried every 5 minutes;
- malformed frames are skipped and counted (``malformed_frames``);
- no internal queue: frames are consumed straight off the aiohttp stream
  iterator — a slow consumer is TCP backpressure, not our buffer;
- a frame-gap watchdog task runs beside the reader and is independent of
  the socket read timeout / ``: ping`` keepalive: a stream with pings but no
  status frame for ``3×interval`` is torn down and reconnected (then poll
  fallback after repeated failures). Listener dispatch exceptions are
  isolated per frame and surface as a stream end so they can never kill the
  stream task.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Protocol, runtime_checkable

import aiohttp
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.dt import utcnow

from .api import AgentApi, AgentPayloadError
from .const import EVENTS_ENDPOINT, TIMEOUT_CONNECT_SECONDS
from .coordinator import AVAILABILITY_MULTIPLIER
from .transport import AgentSnapshot, SectionErrorWarner, parse_status_payload
from .transport_poll import PollTransport, ReauthTrigger

_LOGGER = logging.getLogger(__name__)

# Reconnect backoff between stream attempts (retryable errors back off; one-way).
_RECONNECT_BASE_SECONDS = 1.0
_RECONNECT_CAP_SECONDS = 60.0
# After this many consecutive failed connects: fall back to polling.
_FAILED_CONNECT_LIMIT = 2
# While in poll fallback, retry the SSE stream every 5 minutes.
_SSE_RETRY_SECONDS = 300.0
# Bound one background services-options re-push (POST + agent re-scan).
_OPTIONS_REFRESH_TIMEOUT_SECONDS = 15.0


def _apply_delta_node(current: Any, node: Any) -> Any:
    """Apply one recursive delta node; returns a sentinel on malformed input."""
    if not isinstance(node, dict):
        raise AgentPayloadError("delta node must be an object")
    kind = node.get("t")
    if kind == "v":
        if "v" not in node:
            raise AgentPayloadError("delta value node missing 'v'")
        return node["v"]
    if kind != "d" or not isinstance(current, dict):
        raise AgentPayloadError("delta dict node needs a mapping base")
    result = dict(current)
    removed = node.get("r", [])
    setters = node.get("s", {})
    if not isinstance(removed, list) or not isinstance(setters, dict):
        raise AgentPayloadError("delta node fields malformed")
    for key in removed:
        if not isinstance(key, str):
            raise AgentPayloadError("delta removal key must be a string")
        result.pop(key, None)
    for key, child in setters.items():
        if not isinstance(key, str):
            raise AgentPayloadError("delta setter key must be a string")
        if isinstance(child, dict) and child.get("t") == "d":
            if key not in result or not isinstance(result[key], dict):
                raise AgentPayloadError("delta dict patch needs an object base")
            result[key] = _apply_delta_node(result[key], child)
        else:
            result[key] = _apply_delta_node(None, child)
    return result


def _apply_delta_payload(
    base: dict[str, Any] | None, node: Any
) -> dict[str, Any] | None:
    """Merge a delta node onto the last full payload; ``None`` when invalid."""
    if base is None:
        return None
    try:
        merged = _apply_delta_node(base, node)
    except AgentPayloadError:
        return None
    return merged if isinstance(merged, dict) else None


@runtime_checkable
class SnapshotSink(Protocol):
    """The coordinator surface the SSE transport pushes into (DIP).

    ``JetsonCoordinator`` satisfies this; tests bind a mock. Push updates go
    through ``async_set_updated_data``; stream loss drives the coordinator's
    public failure path ``async_set_update_error``.
    """

    def async_set_updated_data(self, data: AgentSnapshot) -> None:
        """Push one validated snapshot into the coordinator."""
        ...

    def async_set_update_error(self, err: Exception) -> None:
        """Record a failed update (stream loss ⇒ unavailable path)."""
        ...


class _StreamError(Exception):
    """The event stream connection failed with a non-200 HTTP status."""


class _ListenerDispatchError(Exception):
    """A coordinator/listener dispatch raised while handling a status frame."""


class _DeltaResyncError(Exception):
    """The delta base diverged or a delta frame was malformed — reconnect."""


class SSETransport:
    """Consumes the agent's SSE telemetry stream and pushes snapshots.

    Lifecycle: ``start()`` arms the stream loop (``update_snapshot`` also
    ensures it lazily, so a single-call wiring keeps working); ``stop()``
    cancels the stream and retry tasks. The shared session belongs to the
    entry (HA auto-cleanup) — this transport never closes it.
    """

    def __init__(
        self,
        api: AgentApi,
        *,
        reauth: ReauthTrigger,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        token: str,
        stream_interval: float,
        identity_refresh: Callable[[], Awaitable[None]] | None = None,
        options_refresh: Callable[[], Awaitable[None]] | None = None,
        sections: str | None = None,
        connect_timeout: float = TIMEOUT_CONNECT_SECONDS,
        warner: SectionErrorWarner | None = None,
    ) -> None:
        """Bind the stream endpoint, the poll fallback surface, and hooks."""
        self._api = api
        self._reauth = reauth
        self._session = session
        self._base_url = f"http://{host}:{port}"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._stream_interval = stream_interval
        self._connect_timeout = connect_timeout
        self._sections = sections
        self._identity_refresh = identity_refresh
        self._options_refresh = options_refresh
        # Shared deduped section warnings: the default mode
        # never silently loses the per-section-per-hour WARNING the poll
        # transport always had. Injectable for tests.
        self._warner = warner if warner is not None else SectionErrorWarner(_LOGGER)

        self._coordinator: SnapshotSink | None = None
        self._fallback: PollTransport | None = None
        self._fallback_active = False

        self._latest: AgentSnapshot | None = None
        # Last accepted full status payload — base for opt-in delta frames
        # (reset per connection so a reconnect always starts from the full
        # first frame).
        self._last_payload: dict[str, Any] | None = None
        self._payload_seq: int | None = None
        self._payload_epoch: str | None = None
        self._last_frame_at = 0.0
        self._last_event_id: str | None = None
        self._reauth_pending = False

        self._stream_task: asyncio.Task[None] | None = None
        self._retry_task: asyncio.Task[None] | None = None
        self._options_refresh_task: asyncio.Task[None] | None = None
        self._options_refresh_rerun = False
        self._options_refresh_origin = ""
        self._stopping = False

        # Diagnostics state (exposed read-only below).
        self._connected = False
        self._reconnects = 0
        self._failed_connects = 0
        self._malformed_frames = 0

    # -- diagnostics (read-only surface for future diagnostics entity) ----

    @property
    def reconnect_count(self) -> int:
        """Number of times the stream was re-established after a loss."""
        return self._reconnects

    @property
    def fallback_active(self) -> bool:
        """True while polling drives updates after failed SSE connects."""
        return self._fallback_active

    @property
    def malformed_frames(self) -> int:
        """Count of skipped status frames (bad JSON / contract violation)."""
        return self._malformed_frames

    @property
    def last_event_id(self) -> str | None:
        """Last ``id:`` seen — sent as ``Last-Event-ID`` on reconnect."""
        return self._last_event_id

    @property
    def stream_connected(self) -> bool:
        """True while an event-stream connection is open."""
        return self._connected

    @property
    def snapshot_timestamp(self) -> datetime | None:
        """Wall-clock time of the last status frame (``None`` in fallback).

        Derived from the monotonic frame age so a timer refresh can never
        advance the coordinator's success timestamp past the real frame time.
        """
        if self._fallback_active or self._latest is None:
            return None
        age = max(0.0, monotonic() - self._last_frame_at)
        return utcnow() - timedelta(seconds=age)

    @property
    def snapshot_monotonic(self) -> float | None:
        """Monotonic time of the last status frame (``None`` in fallback)."""
        if self._fallback_active or self._latest is None:
            return None
        return self._last_frame_at

    def _reset_payload_state(self) -> None:
        """Forget the delta base (new connection / forced resync)."""
        self._last_payload = None
        self._payload_seq = None
        self._payload_epoch = None

    # -- AgentTransport interface ----------------------------------------

    def attach_coordinator(self, coordinator: SnapshotSink) -> None:
        """Bind the push target — called by ``JetsonCoordinator.__init__``."""
        self._coordinator = coordinator

    async def start(self) -> None:
        """Arm the stream loop (idempotent)."""
        self._ensure_stream_loop()

    async def stop(self) -> None:
        """Disarm: cancel stream/retry/options-refresh; shared session stays open."""
        self._stopping = True
        for task in (
            self._retry_task,
            self._stream_task,
            self._options_refresh_task,
        ):
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self._retry_task = None
        self._stream_task = None
        self._options_refresh_task = None
        self._options_refresh_rerun = False
        self._connected = False

    async def update_snapshot(self) -> AgentSnapshot:
        """Return the latest snapshot; delegate to polling in fallback mode.

        Raises ``UpdateFailed`` before the first frame and while the stream
        is stale (no frame for ``3×interval``) — the coordinator's own timer
        rides on this to keep availability semantics identical to polling.
        """
        if self._fallback_active and self._fallback is not None:
            return await self._fallback.update_snapshot()
        self._ensure_stream_loop()
        snapshot = self._latest
        if snapshot is None:
            raise UpdateFailed("SSE stream has not delivered a snapshot yet")
        age = monotonic() - self._last_frame_at
        if age > AVAILABILITY_MULTIPLIER * self._stream_interval:
            raise UpdateFailed(f"SSE stream stale: no frame for {age:.1f}s")
        return snapshot

    # -- stream loop ------------------------------------------------------

    def _ensure_stream_loop(self) -> None:
        """Start the stream loop once — safe from any coroutine."""
        if self._stopping or self._fallback_active:
            return
        if self._stream_task is None or self._stream_task.done():
            self._stream_task = asyncio.create_task(
                self._run_stream_loop(), name="jolt-sse-stream"
            )

    async def _run_stream_loop(self) -> None:
        """Connect, consume, and reconnect with backoff until stopped."""
        first = True
        while not self._stopping:
            if not first:
                self._reconnects += 1
            first = False
            try:
                await self._consume_stream()
                self._note_stream_end("server closed the event stream")
            except asyncio.CancelledError:
                raise
            except _DeltaResyncError as err:
                _LOGGER.warning("SSE delta resync required: %s", err)
                self._reset_payload_state()
                self._note_stream_end(str(err))
                if self._stopping:
                    break
                await self._sleep_backoff()
                continue
            except TimeoutError:
                window = AVAILABILITY_MULTIPLIER * self._stream_interval
                self._note_stream_end(f"no frame for {window:.1f}s — stream stale")
            except (_StreamError, aiohttp.ClientError, OSError) as err:
                self._note_stream_end(str(err))
            except Exception as err:  # noqa: BLE001 — never kill the stream task
                _LOGGER.warning(
                    "event stream failed unexpectedly: %s", err, exc_info=True
                )
                self._note_stream_end(f"stream error: {err}")
            if self._stopping:
                break
            self._failed_connects += 1
            if self._failed_connects >= _FAILED_CONNECT_LIMIT:
                self._enter_fallback()
                return
            await self._sleep_backoff()

    async def _consume_stream(self) -> None:
        """One connection: fetch the stream and consume frames until it ends."""
        headers = dict(self._headers)
        if self._last_event_id is not None:
            headers["Last-Event-ID"] = self._last_event_id
        self._reset_payload_state()  # new connection starts from a full frame
        timeout = aiohttp.ClientTimeout(
            connect=self._connect_timeout,
            total=None,  # a live stream must not hit the response timeout
            sock_read=AVAILABILITY_MULTIPLIER * self._stream_interval,
        )
        async with self._session.get(
            f"{self._base_url}{EVENTS_ENDPOINT}",
            headers=headers,
            params={
                "interval": str(self._stream_interval),
                "delta": "1",
                **({"sections": self._sections} if self._sections else {}),
            },
            timeout=timeout,
        ) as resp:
            if resp.status == 401:
                await self._handle_auth_error()
                raise _StreamError("agent rejected the token (401)")
            if resp.status != 200:
                raise _StreamError(f"event stream returned HTTP {resp.status}")
            self._connected = True
            await self._consume_connection(resp, monotonic())

    async def _consume_connection(
        self, resp: aiohttp.ClientResponse, connection_started: float
    ) -> None:
        """Read frames while an independent watchdog enforces the frame gap."""
        reader = asyncio.create_task(self._read_frames(resp), name="sse-reader")
        watchdog = asyncio.create_task(
            self._frame_gap_watchdog(connection_started), name="sse-frame-watchdog"
        )
        try:
            done, _pending = await asyncio.wait(
                {reader, watchdog}, return_when=asyncio.FIRST_COMPLETED
            )
            if reader in done:
                if not watchdog.done():
                    watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
                reader.result()
                return
            if not reader.done():
                reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            watchdog.result()
            raise TimeoutError("event stream frame-gap watchdog ended")
        finally:
            for task in (reader, watchdog):
                if not task.done():
                    task.cancel()
            await asyncio.gather(reader, watchdog, return_exceptions=True)

    async def _frame_gap_watchdog(self, connection_started: float) -> None:
        """Reconnect when status frames stop even if pings keep TCP alive."""
        window = AVAILABILITY_MULTIPLIER * self._stream_interval
        while True:
            anchor = max(connection_started, self._last_frame_at)
            remaining = window - (monotonic() - anchor)
            if remaining <= 0.0:
                raise TimeoutError(f"no status frame for {window:.1f}s — stream stale")
            step = min(remaining, max(0.05, self._stream_interval / 4.0), 1.0)
            await asyncio.sleep(step)

    async def _sleep_backoff(self) -> None:
        """Exponential backoff between reconnect attempts."""
        delay = min(
            _RECONNECT_BASE_SECONDS * 2 ** (self._failed_connects - 1),
            _RECONNECT_CAP_SECONDS,
        )
        await asyncio.sleep(delay)

    def _enter_fallback(self) -> None:
        """Switch to the poll transport after repeated connect failures."""
        _LOGGER.info(
            "event stream failed %d times in a row; falling back to polling "
            "(SSE retried every %.0f s)",
            self._failed_connects,
            _SSE_RETRY_SECONDS,
        )
        self._fallback_active = True
        if self._fallback is None:
            self._fallback = PollTransport(
                api=self._api, reauth=self._reauth, sections=self._sections
            )
        self._retry_task = asyncio.create_task(
            self._retry_sse_later(), name="jolt-sse-retry"
        )

    async def _retry_sse_later(self) -> None:
        """Give SSE another chance after the retry window while polling."""
        try:
            await asyncio.sleep(_SSE_RETRY_SECONDS)
        except asyncio.CancelledError:
            return
        if self._stopping:
            return
        _LOGGER.info("retrying the SSE event stream after poll fallback")
        self._fallback_active = False
        self._failed_connects = 0
        self._stream_task = asyncio.create_task(
            self._run_stream_loop(), name="jolt-sse-stream"
        )

    # -- SSE frame parsing (the hand-rolled reader) -------------------------

    async def _read_frames(self, resp: aiohttp.ClientResponse) -> None:
        """Parse SSE frames straight off the stream iterator — no buffering."""
        event: str | None = None
        data: list[str] = []
        async for raw in resp.content:
            line = raw.decode(errors="replace").removesuffix("\n").removesuffix("\r")
            if not line:
                await self._dispatch(event, data)
                event, data = None, []
                continue
            if line.startswith(":"):
                continue  # comment — the 15 s `: ping` keepalive
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)
            elif field == "id":
                self._last_event_id = value
        # Clean close with a buffered but unterminated frame: dispatch it —
        # a server flushing its last event without the trailing blank line
        # is still a complete event by the SSE grammar's spirit.
        await self._dispatch(event, data)

    async def _dispatch(self, event: str | None, data: list[str]) -> None:
        """Handle one complete SSE frame (a blank line dispatches)."""
        if event == "status":
            self._handle_status(data)
        elif event == "hello":
            _LOGGER.debug("agent hello on event stream: %s", "; ".join(data))
            await self._refresh_identity("hello")
            self._schedule_options_refresh("hello")
        elif event == "notice":
            await self._refresh_identity("notice")
            self._schedule_options_refresh("notice")
        elif event is not None or data:
            _LOGGER.debug("ignoring unknown SSE event %r", event)

    @staticmethod
    def _valid_frame_meta(value: object, *, integer: bool) -> bool:
        """Validate one delta-envelope metadata field."""
        if integer:
            return isinstance(value, int) and not isinstance(value, bool) and value >= 0
        return isinstance(value, str) and bool(value)

    def _merge_delta_frame(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Validate one delta envelope against the accepted base and merge it."""
        if self._last_payload is None:
            raise AgentPayloadError("delta frame without a mergeable base")
        has_meta = any(key in raw for key in ("__epoch__", "__base__", "__seq__"))
        if has_meta:
            epoch = raw.get("__epoch__")
            base = raw.get("__base__")
            seq = raw.get("__seq__")
            if (
                not self._valid_frame_meta(epoch, integer=False)
                or not self._valid_frame_meta(base, integer=True)
                or not self._valid_frame_meta(seq, integer=True)
            ):
                raise AgentPayloadError("delta envelope metadata malformed")
            assert (
                isinstance(epoch, str)
                and isinstance(base, int)
                and isinstance(seq, int)
            )
            if (
                self._payload_epoch != epoch
                or self._payload_seq != base
                or seq != base + 1
            ):
                raise AgentPayloadError(
                    "delta base mismatch "
                    f"(expected epoch={self._payload_epoch!r} "
                    f"seq={self._payload_seq!r}, got epoch={epoch!r} "
                    f"base={base!r} seq={seq!r})"
                )
        elif self._payload_seq is not None:
            raise AgentPayloadError("delta frame missing envelope metadata")
        merged = _apply_delta_payload(self._last_payload, raw["__delta__"])
        if merged is None:
            raise AgentPayloadError("delta frame failed to merge")
        return merged

    def _handle_status(self, data: list[str]) -> None:
        """Parse one status frame (full or delta) and push it.

        Delta frames carry ``__epoch__``/``__base__``/``__seq__``: the base
        must be the exact accepted payload. Any parse/merge/base failure on
        a frame that would otherwise keep a divergent base forces a reconnect
        (the next connection starts from a full keyframe). Full frames without
        metadata are still accepted (legacy agents that do not opt into
        deltas); a delta without metadata is accepted only against a legacy
        full frame that also had none.
        """
        envelope: dict[str, Any] | None = None
        try:
            parsed = json.loads("\n".join(data))
            if isinstance(parsed, dict) and "__delta__" in parsed:
                envelope = parsed
                raw = self._merge_delta_frame(parsed)
            elif isinstance(parsed, dict):
                raw = parsed
                has_meta = any(
                    key in parsed for key in ("__epoch__", "__seq__", "__base__")
                )
                if has_meta:
                    epoch = parsed.get("__epoch__")
                    seq = parsed.get("__seq__")
                    if not (
                        self._valid_frame_meta(epoch, integer=False)
                        and self._valid_frame_meta(seq, integer=True)
                    ):
                        raise AgentPayloadError("full frame metadata malformed")
            else:
                raise AgentPayloadError("status payload is not a JSON object")
            snapshot = parse_status_payload(raw)
        except (ValueError, AgentPayloadError) as err:
            self._malformed_frames += 1
            _LOGGER.debug("malformed status frame: %s", err)
            if self._last_payload is not None or envelope is not None:
                raise _DeltaResyncError(f"malformed status frame: {err}") from err
            return
        # Store the base payload without the envelope metadata: deltas are
        # diffed against the pure payload.
        self._last_payload = {
            key: value
            for key, value in raw.items()
            if key not in ("__epoch__", "__seq__", "__base__", "__delta__")
        }
        if envelope is not None:
            if "__seq__" in envelope:
                self._payload_seq = int(envelope["__seq__"])
                self._payload_epoch = str(envelope["__epoch__"])
        elif "__seq__" in raw:
            self._payload_seq = int(raw["__seq__"])
            self._payload_epoch = str(raw["__epoch__"])
        else:
            self._payload_seq = None
            self._payload_epoch = None
        self._latest = snapshot
        self._last_frame_at = monotonic()
        self._reauth_pending = False
        # Per-section degradation logging, identical to the poll path
        # (the warning never depends on mode).
        self._warner.warn_section_errors(snapshot)
        if self._coordinator is not None:
            try:
                self._coordinator.async_set_updated_data(snapshot)
            except Exception as err:  # noqa: BLE001 — listener isolation
                _LOGGER.warning(
                    "coordinator listener dispatch failed on status frame: %s",
                    err,
                    exc_info=True,
                )
                raise _ListenerDispatchError(
                    "coordinator listener dispatch failed"
                ) from err
        self._failed_connects = 0

    async def _refresh_identity(self, origin: str) -> None:
        """Re-read ``/identity`` through the injected hook (``__init__`` owns
        the refresh — this side only knows the trigger).

        ``hello`` fires it too: a fresh stream means a
        (possibly) fresh process — after an agent self-upgrade the cached
        identity is stale, and this re-read is what converges
        ``installed_version`` before the availability flag settles. The
        hook failure must never kill the stream (owns the hook).
        """
        if self._identity_refresh is None:
            return
        try:
            await self._identity_refresh()
        except Exception:
            # A hook failure must never kill the stream (owns the hook).
            _LOGGER.debug("identity refresh after %s failed", origin, exc_info=True)

    def _schedule_options_refresh(self, origin: str) -> None:
        """Queue the options re-push off the frame reader (single-flight).

        A slow hook (POST + agent re-scan) must never stall SSE frame
        reading or trip the frame-gap watchdog. Triggers while a refresh is
        running coalesce into at most one follow-up run; ``stop()`` cancels
        the task and each run is bounded by ``_OPTIONS_REFRESH_TIMEOUT_SECONDS``.
        """
        if self._options_refresh is None or self._stopping:
            return
        self._options_refresh_origin = origin
        if self._options_refresh_task is None or self._options_refresh_task.done():
            self._options_refresh_task = asyncio.create_task(
                self._run_options_refresh(), name="jolt-sse-options-refresh"
            )
        else:
            self._options_refresh_rerun = True

    async def _run_options_refresh(self) -> None:
        """Drain queued options re-pushes in the background (bounded)."""
        try:
            while not self._stopping:
                try:
                    await asyncio.wait_for(
                        self._refresh_options(self._options_refresh_origin),
                        timeout=_OPTIONS_REFRESH_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    _LOGGER.debug(
                        "services options re-push timed out after %.1fs",
                        _OPTIONS_REFRESH_TIMEOUT_SECONDS,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 — background must not die noisily
                    _LOGGER.debug("services options re-push failed", exc_info=True)
                if not self._options_refresh_rerun:
                    break
                self._options_refresh_rerun = False
        finally:
            self._options_refresh_task = None

    async def _refresh_options(self, origin: str) -> None:
        """Idempotently re-push services options after a fresh connection/notice.

        An agent restart/self-upgrade loses in-memory runtime options; the
        stored block is re-POSTed on every ``hello``/``notice``. The hook
        failure must never kill the stream (owns the hook).
        """
        if self._options_refresh is None:
            return
        try:
            await self._options_refresh()
        except Exception:
            _LOGGER.debug(
                "services options re-push after %s failed", origin, exc_info=True
            )

    async def _handle_auth_error(self) -> None:
        """Signal the reauth hook once per auth-error episode (as poll)."""
        if self._reauth_pending:
            return
        self._reauth_pending = True
        await self._reauth()

    def _note_stream_end(self, reason: str) -> None:
        """Drive the coordinator's failure path when the stream goes down."""
        self._connected = False
        _LOGGER.debug("event stream ended: %s", reason)
        if self._coordinator is not None:
            try:
                self._coordinator.async_set_update_error(UpdateFailed(reason))
            except Exception:  # noqa: BLE001 — listener isolation
                _LOGGER.debug(
                    "coordinator error dispatch failed while ending stream",
                    exc_info=True,
                )
