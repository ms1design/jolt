"""Per-entry data coordinator.

One ``JetsonCoordinator`` per config entry. The poll transport is pull-driven
(``update_method`` = ``update_snapshot``); the SSE transport pushes each
stream frame in via ``async_set_updated_data`` — availability semantics are
identical on both paths, so entity code never changes. Jitter comes from the
framework (random microsecond offset on the refresh timer). Availability: no
successful update for ``3×interval`` marks entities unavailable; recovery is
automatic on the next success.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import TimestampDataUpdateCoordinator
from homeassistant.util.dt import utcnow

from .const import (
    CONF_INTERVAL,
    CONF_MODE,
    CONF_STREAM_INTERVAL,
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_MODE,
    DEFAULT_STREAM_INTERVAL_SECONDS,
    DOMAIN,
    MAX_POLL_INTERVAL_SECONDS,
    MAX_STREAM_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    MIN_STREAM_INTERVAL_SECONDS,
    MODE_POLL,
)
from .transport import AgentSnapshot, AgentTransport

_LOGGER = logging.getLogger(__name__)

# No success for 3×interval => entities unavailable.
AVAILABILITY_MULTIPLIER: Final = 3


def resolve_interval(options: Mapping[str, Any]) -> float:
    """Resolve the coordinator interval for the entry's transport mode .

    ``mode: poll`` -> poll interval: default 5 s, floor 2 s (semantics,
    unchanged). Default and ``mode: sse`` -> stream interval clamped to
    1–60 s, default 2.0 s.
    Garbage and non-finite values fall back to the mode's default.
    """
    if options.get(CONF_MODE, DEFAULT_MODE) == MODE_POLL:
        return _resolve_poll_interval(options)
    return _resolve_stream_interval(options)


def _resolve_poll_interval(options: Mapping[str, Any]) -> float:
    """Poll interval: default 5 s, clamped to 2–3600 s.

    Garbage and non-finite values (``NaN``/``inf``) fall back to the default;
    finite values are clamped to the documented floor and ceiling.
    """
    raw = options.get(CONF_INTERVAL, DEFAULT_INTERVAL_SECONDS)
    try:
        seconds = float(raw)
    except OverflowError, TypeError, ValueError:
        return DEFAULT_INTERVAL_SECONDS
    if not math.isfinite(seconds):
        return DEFAULT_INTERVAL_SECONDS
    return max(MIN_INTERVAL_SECONDS, min(MAX_POLL_INTERVAL_SECONDS, seconds))


def _resolve_stream_interval(options: Mapping[str, Any]) -> float:
    """Stream interval: default 2.0 s, clamped to 1–60 s.

    Garbage and non-finite values (``NaN``/``inf``) fall back to the default.
    """
    raw = options.get(CONF_STREAM_INTERVAL, DEFAULT_STREAM_INTERVAL_SECONDS)
    try:
        seconds = float(raw)
    except OverflowError, TypeError, ValueError:
        return DEFAULT_STREAM_INTERVAL_SECONDS
    if not math.isfinite(seconds):
        return DEFAULT_STREAM_INTERVAL_SECONDS
    return max(MIN_STREAM_INTERVAL_SECONDS, min(MAX_STREAM_INTERVAL_SECONDS, seconds))


class JetsonCoordinator(TimestampDataUpdateCoordinator[AgentSnapshot]):
    """Coordinates snapshot fetches for one Jetson config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        transport: AgentTransport,
        *,
        interval: float,
    ) -> None:
        """Set up the coordinator; ``transport`` drives every update."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
            update_method=transport.update_snapshot,
            # Identical consecutive snapshots must not re-fan-out every
            # listener (the SSE timer refresh and poll cycles re-serve the
            # previous sample between real changes): HA only notifies when
            # the data actually compared unequal (or availability flipped,
            # which our refresh-finished hook nudges itself).
            always_update=False,
        )
        self.transport = transport
        self._availability_after = AVAILABILITY_MULTIPLIER * interval
        self._available = False
        self._last_snapshot_monotonic: float | None = None
        # Monotonic sequence for accepted samples: lets observers dedupe the
        # two call paths (listener + sample hook) for one refresh without
        # collapsing distinct refreshes that share a frozen timestamp.
        self._accepted_seq = 0
        # Sample observers run on every accepted success (including an
        # identical-snapshot refresh, where ``always_update=False`` suppresses
        # entity listener notifications — time-integration consumers like
        # economics still need the elapsed sample tick).
        self._sample_listeners: list[Callable[[], None]] = []
        # Dedicated economics listener channel: pricing/feed/economics-only
        # updates nudge economics entities without re-rendering telemetry.
        self._economics_listeners: list[Callable[[], None]] = []
        # Accepted-sample sequence for which the entity listener fan-out most
        # recently ran: lets a sample-only observer defer an economics nudge
        # until it knows HA is not about to fan out anyway.
        self._last_entity_notify_seq = 0
        self._last_economics_notify_seq = 0
        # The SSE transport pushes into its coordinator : bind the push
        # target now that the coordinator exists. The poll transport has no
        # such hook (duck-typed: keeps the coordinator import-cycle free).
        attach = getattr(transport, "attach_coordinator", None)
        if callable(attach):
            attach(self)

    def _transport_snapshot_timestamp(self) -> datetime | None:
        """Wall-clock timestamp of the snapshot source, when it exposes one."""
        stamp = getattr(self.transport, "snapshot_timestamp", None)
        return stamp if isinstance(stamp, datetime) else None

    def _transport_snapshot_monotonic(self) -> float | None:
        """Monotonic timestamp of the snapshot source, when it exposes one."""
        value = getattr(self.transport, "snapshot_monotonic", None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    @property
    def last_snapshot_monotonic(self) -> float | None:
        """Monotonic timestamp of the last successfully accepted snapshot."""
        return self._last_snapshot_monotonic

    @property
    def accepted_seq(self) -> int:
        """Sequence number of accepted snapshots (one per success/push)."""
        return self._accepted_seq

    @property
    def last_entity_notify_seq(self) -> int:
        """Accepted-sample sequence of the last entity listener fan-out."""
        return self._last_entity_notify_seq

    @callback
    def async_update_listeners(self) -> None:
        """Notify entity listeners, recording which sample round ran."""
        self._last_entity_notify_seq = self._accepted_seq
        self._last_economics_notify_seq = self._accepted_seq
        super().async_update_listeners()

    @property
    def last_economics_notify_seq(self) -> int:
        """Accepted-sample sequence of the last economics listener fan-out."""
        return self._last_economics_notify_seq

    @callback
    def async_add_economics_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a listener notified only for economics/derived changes."""
        self._economics_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._economics_listeners:
                self._economics_listeners.remove(listener)

        return _remove

    @callback
    def async_notify_economics_listeners(self) -> None:
        """Notify economics listeners without full telemetry entity fan-out."""
        self._last_economics_notify_seq = self._accepted_seq
        for listener in list(self._economics_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 — one bad listener never kills notify
                _LOGGER.exception("economics listener failed")

    @callback
    def async_add_sample_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback fired on every accepted sample (even unchanged)."""
        self._sample_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._sample_listeners:
                self._sample_listeners.remove(listener)

        return _remove

    @callback
    def _async_notify_sample_listeners(self) -> None:
        for listener in list(self._sample_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 — one bad observer never kills refresh
                _LOGGER.exception("sample listener failed")

    @callback
    def async_set_updated_data(self, data: AgentSnapshot) -> None:
        """Stamp the success time on push updates too (SSE path).

        The framework only stamps ``last_update_success_time`` after a
        refresh; the SSE transport pushes between refreshes, so stamp BEFORE
        the base class notifies listeners — otherwise ``available`` would
        read the stale timestamp mid-push.

        The push path never runs ``_async_refresh_finished`` (a healthy
        stream keeps cancelling the pending refresh), so the availability
        flip — and its once-only log — is checked here too. Redundant with
        the loss-side timer refresh; essential for the recovery log.
        """
        was_available = self.available
        stamp = self._transport_snapshot_timestamp()
        self.last_update_success_time = stamp if stamp is not None else utcnow()
        snap_monotonic = self._transport_snapshot_monotonic()
        self._last_snapshot_monotonic = (
            snap_monotonic if snap_monotonic is not None else monotonic()
        )
        self._accepted_seq += 1
        changed = data != self.data or not self.last_update_success or not was_available
        if changed:
            super().async_set_updated_data(data)
        else:
            # Identical frame: keep refresh scheduling + success stamping but
            # skip the full entity listener fan-out (sample listeners still run
            # so time-integration consumers see the elapsed tick).
            self._async_unsub_refresh()
            self._debounced_refresh.async_cancel()
            self.data = data
            self.last_update_success = True
            if self._listeners:
                self._schedule_refresh()
        self._async_note_availability(notify=False)
        self._async_notify_sample_listeners()

    @property
    def available(self) -> bool:
        """True while the last successful snapshot is within 3×interval.

        ``False`` before the first success and once no success landed within
        the availability window — entities report unavailable meanwhile; the
        next success flips it back automatically.
        """
        if self.last_update_success_time is None:
            return False
        age = (utcnow() - self.last_update_success_time).total_seconds()
        return age <= self._availability_after

    @callback
    def _async_refresh_finished(self) -> None:
        """Nudge listeners when availability flips.

        The framework skips listener notifications during consecutive
        failures, which would hide the available->unavailable flip; firing
        on the flip itself keeps entities honest. The flip is also the
        log point (Silver ``log-when-unavailable``): once on the loss,
        once on the recovery — never per failed refresh.
        """
        super()._async_refresh_finished()
        if self.last_update_success:
            # The SSE snapshot carries its real frame timestamp: stamping
            # ``utcnow()`` on a timer refresh would let a stale frame extend
            # availability another full 3×interval window.
            stamp = self._transport_snapshot_timestamp()
            if stamp is not None:
                self.last_update_success_time = stamp
            snap_monotonic = self._transport_snapshot_monotonic()
            self._last_snapshot_monotonic = (
                snap_monotonic if snap_monotonic is not None else monotonic()
            )
            self._accepted_seq += 1
        self._async_note_availability(notify=True)
        if self.last_update_success:
            self._async_notify_sample_listeners()

    @callback
    def _async_note_availability(self, *, notify: bool) -> None:
        """Log an availability flip once; nudge listeners on the refresh path.

        The push path passes ``notify=False`` — ``async_set_updated_data``
        already notified every listener, so only the bookkeeping and the
        log are missing there.
        """
        if (available := self.available) == self._available:
            return
        self._available = available
        if available:
            _LOGGER.info("%s: connection restored (agent reachable again)", self.name)
        else:
            _LOGGER.warning(
                "%s: connection lost — entities unavailable until the "
                "next successful refresh",
                self.name,
            )
        if notify:
            self.async_update_listeners()
