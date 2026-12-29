"""The second, slow coordinator for inference services.

One ``ServicesCoordinator`` per config entry polls ``GET /api/v1/services``
(the agent's cached loopback probe snapshot). It is deliberately SEPARATE
from :class:`~.coordinator.JetsonCoordinator`: a services outage — or a slow
scan — must never touch the telemetry cadence, and telemetry
failures never mask the service list. Failed refreshes keep the last good
snapshot (framework semantics), so entities keep serving known servers
while the agent is briefly unreachable.

The module also carries the two pure pieces the entity platforms share:

- :func:`parse_services_payload` — the single validate-once point for the
   payload shape.
- :class:`ServerGraceTracker` — the 30 s port-flap grace: a
  server only gains entities after being present for the grace window, and
  its entities only disappear after it has been absent for one.

Detection is the discovery half of the metrics read (user revision
2026-12-13): the detected servers are the source of the per-server
performance metrics (tokens/s etc.).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic
from typing import Any, Protocol

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util.dt import utcnow

from .api import AgentAuthError, AgentHttpError, AgentPayloadError
from .const import (
    CONF_METRICS_INTERVAL,
    CONF_SERVICES_SCAN_INTERVAL,
    DEFAULT_METRICS_INTERVAL,
    DEFAULT_SERVICES_SCAN_INTERVAL,
    DOMAIN,
    MAX_METRICS_INTERVAL,
    MAX_SERVICES_SCAN_INTERVAL,
    MIN_METRICS_INTERVAL,
    MIN_SERVICES_SCAN_INTERVAL,
    SERVICES_GRACE_SECONDS,
)
from .coordinator import AVAILABILITY_MULTIPLIER

_LOGGER = logging.getLogger(__name__)

ServerKey = tuple[str, int]  # (kind, port) — one record per probed server.


class ServicesApi(Protocol):
    """The GET surface the services coordinator depends on (dependency inversion)."""

    async def get_services(self) -> Any:
        """Return the agent's cached services payload."""
        ...


@dataclass(frozen=True, slots=True)
class ServerRecord:
    """One detected inference server (payload row).

    ``models`` entries stay loosely typed mappings — per-server details
    (ollama ``loaded``/``details``, Triton ``state``) ride through untouched.
    ``metrics`` is the engine's cumulative token-counter
    block when the agent scraped one — ``None`` means the engine has no
    counters (honest absence, never zeros).
    """

    kind: str
    port: int
    version: str | None
    auth_required: bool
    models: tuple[Mapping[str, Any], ...]
    api: str
    metrics: Mapping[str, Any] | None = None

    @property
    def key(self) -> ServerKey:
        """The grace-tracker identity of this server."""
        return (self.kind, self.port)


def _stable_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    """Meta view ignoring the always-changing scan timestamp."""
    return {key: value for key, value in meta.items() if key != "last_scan"}


def _stable_metrics(metrics: Mapping[str, Any] | None) -> Any:
    """Metrics view for snapshot equality, ignoring volatile scrape stamps.

    ``sampled_at`` changes on every metrics scrape even when the counters
    are unchanged; stripping it (including the nested ``live`` stamp) keeps
    an idle or litellm-only snapshot equal across scans so the slow
    coordinator does not re-price or re-reconcile registry rows needlessly.
    """
    if metrics is None:
        return None

    def _strip(value: Any) -> Any:
        if isinstance(value, Mapping):
            return tuple(
                (key, _strip(item))
                for key, item in value.items()
                if key != "sampled_at"
            )
        if isinstance(value, list | tuple):
            return tuple(_strip(item) for item in value)
        return value

    return _strip(metrics)


def _stable_server(server: ServerRecord) -> Any:
    """Equality key of one server row with volatile metrics stamps stripped."""
    return (
        server.kind,
        server.port,
        server.version,
        server.auth_required,
        server.models,
        server.api,
        _stable_metrics(server.metrics),
    )


@dataclass(frozen=True, slots=True, eq=False)
class ServicesSnapshot:
    """Typed view of ``GET /api/v1/services``.

    Equality ignores the volatile ``meta.last_scan`` timestamp (and tracks
    the placeholder/completed distinction through ``scan_completed``) so an
    unchanged scan never fans out listeners or re-prices the proxy.
    """

    servers: tuple[ServerRecord, ...]
    meta: Mapping[str, Any]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ServicesSnapshot):
            return NotImplemented
        return (
            self.scan_completed == other.scan_completed
            and tuple(_stable_server(server) for server in self.servers)
            == tuple(_stable_server(server) for server in other.servers)
            and _stable_meta(self.meta) == _stable_meta(other.meta)
        )

    # Unhashable: servers/meta carry mapping values.
    __hash__ = None  # type: ignore[assignment]

    @property
    def scan_completed(self) -> bool:
        """Whether the snapshot comes from a completed agent scan.

        The agent serves a pre-scan placeholder with ``last_scan: None``
        until its first scan finishes; its empty server list is not
        authoritative.
        """
        last_scan = self.meta.get("last_scan")
        return isinstance(last_scan, str) and bool(last_scan.strip())


def find_record(
    snapshot: ServicesSnapshot | None, kind: str, port: int
) -> ServerRecord | None:
    """The current record for one server, or ``None`` when not served."""
    if snapshot is None:
        return None
    for server in snapshot.servers:
        if server.kind == kind and server.port == port:
            return server
    return None


def find_record_by_kind(
    snapshot: ServicesSnapshot | None, kind: str
) -> ServerRecord | None:
    """The first record of one kind (any port), or ``None`` (the
    litellm pricing poll needs "the detected proxy", port-agnostic)."""
    if snapshot is None:
        return None
    for server in snapshot.servers:
        if server.kind == kind:
            return server
    return None


def parse_extra_ports(raw: str) -> list[int]:
    """Parse the options comma list into deduplicated, ordered ports.

    Junk entries (non-int, out of band, duplicates) are dropped — the agent
    re-validates anyway; this is the HA-side pre-filter.
    """
    ports: list[int] = []
    for chunk in raw.split(","):
        stripped = chunk.strip()
        if not stripped:
            continue
        try:
            port = int(stripped)
        except ValueError:
            continue
        if 1 <= port <= 65535 and port not in ports:
            ports.append(port)
    return ports


def parse_services_payload(payload: Any) -> ServicesSnapshot:
    """Validate a raw services payload once and build the typed snapshot.

    Raises ``AgentPayloadError`` when the top level violates the contract;
    malformed individual server entries are skipped (the agent's probe
    engine is the validator — this is the defensive mirror).
    """
    if not isinstance(payload, dict):
        raise AgentPayloadError("services payload is not a JSON object")
    raw_servers = payload.get("servers")
    if not isinstance(raw_servers, list):
        raise AgentPayloadError("services payload has no 'servers' list")
    servers: list[ServerRecord] = []
    for entry in raw_servers:
        if not isinstance(entry, dict):
            continue
        kind, port = entry.get("kind"), entry.get("port")
        if not isinstance(kind, str) or not kind:
            continue
        if isinstance(port, bool) or not isinstance(port, int):
            continue
        models_raw = entry.get("models")
        models = (
            tuple(model for model in models_raw if isinstance(model, dict))
            if isinstance(models_raw, list)
            else ()
        )
        version, api = entry.get("version"), entry.get("api")
        metrics = entry.get("metrics")
        servers.append(
            ServerRecord(
                kind=kind,
                port=port,
                version=version if isinstance(version, str) else None,
                auth_required=bool(entry.get("auth_required")),
                models=models,
                api=api if isinstance(api, str) else "unknown",
                metrics=metrics if isinstance(metrics, dict) else None,
            )
        )
    meta = payload.get("meta")
    return ServicesSnapshot(
        servers=tuple(servers), meta=meta if isinstance(meta, dict) else {}
    )


def resolve_services_interval(options: Mapping[str, Any]) -> float:
    """Resolve the services scan interval: default 60 s, clamped to 30–600 s.

    The resolved value drives both the HA services poll cadence AND the
    services options push, so the agent scan cadence follows this setting
    (the agent clamps its own band to 5–3600 s; the HA 30–600 s band sits
    inside it). Garbage, bools and NaN fall back to the default.
    """
    raw = options.get(CONF_SERVICES_SCAN_INTERVAL, DEFAULT_SERVICES_SCAN_INTERVAL)
    if isinstance(raw, bool):
        return DEFAULT_SERVICES_SCAN_INTERVAL
    try:
        seconds = float(raw)
    except TypeError, ValueError, OverflowError:
        return DEFAULT_SERVICES_SCAN_INTERVAL
    if math.isnan(seconds):
        return DEFAULT_SERVICES_SCAN_INTERVAL
    return max(MIN_SERVICES_SCAN_INTERVAL, min(MAX_SERVICES_SCAN_INTERVAL, seconds))


def resolve_metrics_interval(options: Mapping[str, Any]) -> float:
    """Resolve the metrics scrape cadence: default 5 s, clamped
    to 1–60 s — the SAME band the agent clamps its dedicated metrics loop
    into, so both sides always agree on the scrape period.

    Garbage, bools and non-finite values (NaN/∞) fall back to the default.
    """
    raw = options.get(CONF_METRICS_INTERVAL, DEFAULT_METRICS_INTERVAL)
    if isinstance(raw, bool):
        return DEFAULT_METRICS_INTERVAL
    try:
        seconds = float(raw)
    except TypeError, ValueError, OverflowError:
        return DEFAULT_METRICS_INTERVAL
    if not math.isfinite(seconds):
        return DEFAULT_METRICS_INTERVAL
    return max(MIN_METRICS_INTERVAL, min(MAX_METRICS_INTERVAL, seconds))


@dataclass(frozen=True, slots=True)
class GraceDecision:
    """One reconciliation: who has entities, who loses them, who arrived."""

    entities: dict[ServerKey, ServerRecord]
    """Servers whose entities should exist right now, with their latest record."""
    removed: frozenset[ServerKey]
    """Servers whose entities should be removed right now (grace expired)."""
    newly_confirmed: frozenset[ServerKey]
    """Servers that crossed the add-grace threshold on this sync."""


class ServerGraceTracker:
    """30 s port-flap grace over the served server set.

    A server gains entities only after it has been present in consecutive
    scans for the grace window (a port that flaps never spawns an entity);
    its entities survive a disappearance for one grace window and come back
    instantly if the server reappears within it. Pure logic — the clock is
    injectable for tests.
    """

    def __init__(
        self,
        *,
        grace: float = SERVICES_GRACE_SECONDS,
        now: Callable[[], float] = monotonic,
    ) -> None:
        """Bind the grace window and the clock."""
        self._grace = grace
        self._now = now
        self._present_since: dict[ServerKey, float] = {}
        self._absent_since: dict[ServerKey, float] = {}
        self._active: dict[ServerKey, ServerRecord] = {}

    def sync(
        self, servers: Sequence[ServerRecord], *, waive_add_grace: bool = False
    ) -> GraceDecision:
        """Reconcile one scan result; return what the platforms must do.

        ``waive_add_grace`` (first sync after start): keys present in
        this scan are backdated to already-mature so registry-persisted
        entities are recreated instantly instead of blank for one window.
        """
        now = self._now()
        seen = {server.key: server for server in servers}
        for key in seen:
            self._present_since.setdefault(
                key, now - self._grace if waive_add_grace else now
            )
            self._absent_since.pop(key, None)
        for key in self._present_since:
            if key not in seen:
                self._absent_since.setdefault(key, now)
        removed: set[ServerKey] = set()
        for key in list(self._absent_since):
            if key in seen:
                continue
            if now - self._absent_since[key] >= self._grace:
                self._present_since.pop(key, None)
                del self._absent_since[key]
                self._active.pop(key, None)
                removed.add(key)
        newly: set[ServerKey] = set()
        for key, server in seen.items():
            if key in self._active:
                self._active[key] = server  # model list / version refresh
                continue
            if now - self._present_since[key] >= self._grace:
                self._active[key] = server
                newly.add(key)
        return GraceDecision(
            entities=dict(self._active),
            removed=frozenset(removed),
            newly_confirmed=frozenset(newly),
        )


class ServicesCoordinator(TimestampDataUpdateCoordinator[ServicesSnapshot]):
    """Coordinates ``/api/v1/services`` fetches for one config entry.

       Independent of the telemetry coordinator: its own timer, its own
       availability window (3×interval, same semantics as
    :class:`~.coordinator.JetsonCoordinator`), its own failure surface.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: ServicesApi,
        *,
        interval: float,
    ) -> None:
        """Set up the coordinator; ``api`` serves every update."""
        self._api = api
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} services",
            update_interval=timedelta(seconds=interval),
            update_method=self._async_update,
            # Normalized ServicesSnapshot equality suppresses unchanged fan-out.
            always_update=False,
        )
        self._availability_after = AVAILABILITY_MULTIPLIER * interval
        self._available = False
        self._snapshot_callback: Callable[[], None] | None = None
        self._metrics_listeners: list[Callable[[], None]] = []

    def set_snapshot_callback(self, callback: Callable[[], None] | None) -> None:
        """Register the slow-cadence new-snapshot hook (pricing/options)."""
        self._snapshot_callback = callback

    @callback
    def async_add_metrics_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a fast metrics-feed listener (tps/economics entities).

        Slow-snapshot listeners (``async_add_listener``) drive registry
        reconciliation + metadata entities; metrics ticks only notify this
        dedicated channel.
        """
        self._metrics_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._metrics_listeners:
                self._metrics_listeners.remove(listener)

        return _remove

    @callback
    def async_notify_metrics_listeners(self) -> None:
        """Notify fast metrics listeners without full registry reconciliation."""
        for listener in list(self._metrics_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 — one bad listener never kills feed
                _LOGGER.exception("metrics listener failed")

    @callback
    def _notify_new_snapshot(self) -> None:
        """Fire the snapshot hook — separate from entity listener nudges."""
        if self._snapshot_callback is not None:
            self._snapshot_callback()

    async def _async_update(self) -> ServicesSnapshot:
        """Fetch + validate one snapshot; every agent failure is ``UpdateFailed``.

        A failed refresh keeps the previous snapshot (framework semantics):
        entities keep serving the last known server set while the agent is
        briefly unreachable.
        """
        try:
            payload = await self._api.get_services()
        except (
            AgentAuthError,
            AgentHttpError,
            AgentPayloadError,
            aiohttp.ClientError,
            TimeoutError,
            OSError,
        ) as err:
            raise UpdateFailed(f"services fetch failed: {err}") from err
        try:
            return parse_services_payload(payload)
        except AgentPayloadError as err:
            raise UpdateFailed(f"services payload invalid: {err}") from err

    @property
    def available(self) -> bool:
        """True while the last successful scan is within 3×interval."""
        if self.last_update_success_time is None:
            return False
        age = (utcnow() - self.last_update_success_time).total_seconds()
        return age <= self._availability_after

    @callback
    def _async_refresh_finished(self) -> None:
        """Nudge listeners when availability flips, mirroring JetsonCoordinator.

        The framework stops notifying listeners on consecutive failures, so
        the time-based available->unavailable flip would otherwise be hidden.
        The new-snapshot hook runs outside the generic listener path used by
        the fast metrics feed's entity nudges.
        """
        super()._async_refresh_finished()
        self._async_note_availability(notify=True)
        if self.last_update_success:
            # Every successful scan reaches the hook; _services_tick gates
            # the pricing refresh on normalized snapshot equality while
            # still allowing options-push retries on a fresh scan.
            self._notify_new_snapshot()

    @callback
    def _async_note_availability(self, *, notify: bool) -> None:
        """Log an availability flip once; nudge listeners on the refresh path."""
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

    @callback
    def async_set_updated_data(self, data: ServicesSnapshot) -> None:
        """Push path mirror: stamp success, gate fan-out, fire the hook once.

        HA's base ``async_set_updated_data`` always notifies listeners even
        when a normalized-equal snapshot arrives; mirror the telemetry
        coordinator's equality suppression so a push does not bypass
        ``always_update=False``. The snapshot hook still fires once on every
        accepted push so options-push retries can land on an unchanged scan.
        """
        was_available = self.available
        self.last_update_success_time = utcnow()
        changed = data != self.data or not self.last_update_success or not was_available
        if changed:
            super().async_set_updated_data(data)
        else:
            self._async_unsub_refresh()
            self._debounced_refresh.async_cancel()
            self.data = data
            self.last_update_success = True
            if self._listeners:
                self._schedule_refresh()
        self._async_note_availability(notify=False)
        self._notify_new_snapshot()
