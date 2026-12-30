"""Transport interface + the shared snapshot type.

The transport sits between the coordinator and the agent's HTTP API. v1 ships
the poll transport (``transport_poll.PollTransport``); the SSE
transport rides the SAME interface, so entity code never changes when the
stream lands.

``parse_status_payload`` is the single parse+validate point for the wire
format (``schema/agent-v1.json`` ``statusPayload``): every transport runs raw
JSON through it exactly once, and entities only ever read typed
``AgentSnapshot`` fields — one extraction path for poll and SSE alike.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from .api import AgentPayloadError, resolve_connect_timeout

if TYPE_CHECKING:
    import aiohttp
    from homeassistant.config_entries import ConfigEntry

    from .api import AgentApi
    from .transport_poll import ReauthTrigger

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

# Per-section degradation warnings fire at most once per hour per key
# ; shared by both transports so the log behaviour never
# depends on the mode.
WARNING_DEDUP_SECONDS = 3600.0


class SectionErrorWarner:
    """Deduped per-section WARNING log — once per section per hour.

    Sections fail independently and the degradation is logged
    once per section per hour. Both transports share this one mechanism
    (the deduped WARNING never depends on the mode); ``clock`` is
    injectable for tests.
    """

    def __init__(
        self, logger: logging.Logger, *, clock: Callable[[], float] = monotonic
    ) -> None:
        """Bind the sink logger and the monotonic clock source."""
        self._logger = logger
        self._clock = clock
        self._warned_at: dict[str, float] = {}

    def warn_section_errors(self, snapshot: AgentSnapshot) -> None:
        """Log one deduped WARNING per degraded section of ``snapshot``."""
        for section, err in snapshot.errors.items():
            self.warn_deduped(
                section,
                "agent section %r unavailable: [%s] %s",
                section,
                err.code,
                err.message,
            )

    def warn_deduped(self, key: str, msg: str, *args: object) -> None:
        """WARNING at most once per hour per ``key`` (spam guard)."""
        now = self._clock()
        last = self._warned_at.get(key)
        if last is not None and now - last < WARNING_DEDUP_SECONDS:
            return
        self._warned_at[key] = now
        self._logger.warning(msg, *args)


@dataclass(frozen=True, slots=True)
class AgentSectionError:
    """One problem+json entry of the snapshot ``errors`` map."""

    code: str
    message: str
    retryable: bool


def _uptime_bucket(value: Any) -> Any:
    """Board uptime bucketed to the UptimeSensor 60 s display quantum."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return value
    number = float(value)
    if not math.isfinite(number):
        return value
    return round(number / 60.0) * 60.0


def _stable_sections(
    sections: dict[str, dict[str, Any] | None],
) -> dict[str, Any]:
    """Equality projection of sections with board uptime bucketed.

    ``stats.uptime`` / ``stats.uptime_s`` tick every frame; raw equality
    would defeat the ``always_update=False`` fan-out suppression and empty
    delta frames even though the UptimeSensor quantizes to 60 s anyway.
    """
    stable: dict[str, Any] = {}
    for name, value in sections.items():
        if name == "stats" and isinstance(value, dict):
            stats = dict(value)
            for key in ("uptime", "uptime_s"):
                if key in stats:
                    stats[key] = _uptime_bucket(stats[key])
            stable[name] = stats
        else:
            stable[name] = value
    return stable


@dataclass(frozen=True, slots=True)
class AgentSnapshot:
    """Typed view of ``GET /api/v1/status`` (schema/agent-v1.json).

    Mirrors the wire format: ``meta`` flattened into typed fields, ``sections``
    mapping section name -> payload dict or ``None`` (a section no provider
    could fill), ``errors`` keeping the per-section problem
    objects verbatim. Unknown sections pass through untouched (forward
    compatibility); per-section ``null`` + ``errors`` are preserved as served.
    """

    agent: str
    device_id: str
    # Agent-process uptime is informational only (the uptime sensor reads the
    # board uptime from ``stats``); excluding it from equality lets an
    # otherwise-identical poll snapshot suppress the entity listener fan-out.
    uptime: float = field(compare=False)
    interval: float
    capabilities: dict[str, Any]
    sections: dict[str, dict[str, Any] | None]
    errors: dict[str, AgentSectionError]

    def __eq__(self, other: object) -> bool:
        """Compare stable fields; board uptime is bucketed to its 60 s state."""
        if not isinstance(other, AgentSnapshot):
            return NotImplemented
        return (
            self.agent == other.agent
            and self.device_id == other.device_id
            and self.interval == other.interval
            and self.capabilities == other.capabilities
            and _stable_sections(self.sections) == _stable_sections(other.sections)
            and self.errors == other.errors
        )

    __hash__ = None  # type: ignore[assignment]


@runtime_checkable
class AgentTransport(Protocol):
    """Transport abstraction in front of the per-entry coordinator.

    Contract: the SSE transport (``transport_sse``)
    implements this SAME interface and MUST produce the same
    ``AgentSnapshot`` type — ``update_snapshot`` stays the single extraction
    point for entities. Difference: the SSE implementation pushes frames into
    the coordinator via ``async_set_updated_data`` (push-style) and uses
    ``start``/``stop`` to own the stream task, while the poll transport is
    pull-driven by the coordinator's timer and keeps ``start``/``stop`` as
    no-ops. Payload is identical on both paths, so no entity changes.

    Lifecycle: ``start()`` runs once at entry setup, ``stop()`` at unload.

    Failure taxonomy (/), raised as ``UpdateFailed``:
    401 -> reauth hook; timeouts/connection errors -> retryable backoff;
    malformed payload / per-section ``errors`` -> deduped WARNING.
    """

    async def start(self) -> None:
        """Arm the transport once the entry is set up."""
        ...

    async def stop(self) -> None:
        """Disarm the transport before the entry unloads."""
        ...

    async def update_snapshot(self) -> AgentSnapshot:
        """Return one validated snapshot; raise ``UpdateFailed`` on failure."""
        ...


def _meta_number(meta: dict[str, Any], key: str, *, allow_zero: bool) -> float:
    """Validate one numeric ``meta`` field (bools are not numbers here)."""
    value = meta.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AgentPayloadError(f"meta.{key} is not a number: {value!r}")
    try:
        number = float(value)
    except OverflowError:
        raise AgentPayloadError(f"meta.{key} is out of range: {value!r}") from None
    if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
        raise AgentPayloadError(f"meta.{key} is out of range: {value!r}")
    return number


def parse_status_payload(payload: Any) -> AgentSnapshot:
    """Validate a raw status payload once and build the typed snapshot.

    Raises ``AgentPayloadError`` on any contract violation
    (``schema/agent-v1.json`` ``statusPayload``). Unknown top-level and
    section keys are tolerated; ``capabilities`` stays loosely typed (the
    schema keeps provider extras loose for forward compatibility).
    """
    if not isinstance(payload, dict):
        raise AgentPayloadError("status payload is not a JSON object")

    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise AgentPayloadError("status payload has no 'meta' object")
    agent = meta.get("agent")
    if not isinstance(agent, str) or not _SEMVER_RE.match(agent):
        raise AgentPayloadError(f"meta.agent is not a semver string: {agent!r}")
    device_id = meta.get("device_id")
    if not isinstance(device_id, str) or not device_id:
        raise AgentPayloadError("meta.device_id is missing or empty")
    # Current SSE frames carry meta.uptime (schema + older clients require
    # it); tolerate absence for legacy/alternative producers as 0.0 (never a
    # sensor).
    uptime = _meta_number(meta, "uptime", allow_zero=True) if "uptime" in meta else 0.0
    interval = _meta_number(meta, "interval", allow_zero=False)
    capabilities = meta.get("capabilities")
    if not isinstance(capabilities, dict):
        raise AgentPayloadError("meta.capabilities is not an object")

    raw_sections = payload.get("sections")
    if not isinstance(raw_sections, dict):
        raise AgentPayloadError("status payload has no 'sections' object")
    sections: dict[str, dict[str, Any] | None] = {}
    for name, value in raw_sections.items():
        if value is not None and not isinstance(value, dict):
            raise AgentPayloadError(f"section {name!r} is neither object nor null")
        sections[name] = value

    raw_errors = payload.get("errors")
    if not isinstance(raw_errors, dict):
        raise AgentPayloadError("status payload has no 'errors' object")
    errors: dict[str, AgentSectionError] = {}
    for name, entry in raw_errors.items():
        if not isinstance(entry, dict):
            raise AgentPayloadError(f"errors.{name} is not an object")
        code = entry.get("code")
        message = entry.get("message")
        retryable = entry.get("retryable")
        if (
            not isinstance(code, str)
            or not isinstance(message, str)
            or not isinstance(retryable, bool)
        ):
            raise AgentPayloadError(f"errors.{name} is not a valid problem object")
        errors[name] = AgentSectionError(
            code=code, message=message, retryable=retryable
        )

    return AgentSnapshot(
        agent=agent,
        device_id=device_id,
        uptime=uptime,
        interval=interval,
        capabilities=capabilities,
        sections=sections,
        errors=errors,
    )


def create_transport(
    entry: ConfigEntry,
    api: AgentApi,
    *,
    reauth: ReauthTrigger,
    session: aiohttp.ClientSession,
    host: str,
    port: int,
    token: str,
    identity_refresh: Callable[[], Awaitable[None]] | None = None,
    options_refresh: Callable[[], Awaitable[None]] | None = None,
) -> AgentTransport:
    """Build the transport for one config entry from its options ``mode``.

    ``mode: poll`` -> ``PollTransport`` (pull; the coordinator timer drives
    it); the default and ``mode: sse`` -> ``SSETransport`` (push stream,
    interval from ``resolve_interval``). Both carry the ``?sections=``
    narrowing from ``CONF_TELEMETRY_SECTIONS`` (absent/empty option => no
    ``sections`` parameter, so the agent serves its legacy full canonical
    set — existing entries keep their engine sensors). ``options_refresh``
    runs on SSE ``hello``/``notice`` so stored services options are re-pushed
    after a restart/reconnect. Imports stay lazy to keep the transport
    modules acyclic.

    """
    from .const import CONF_MODE, CONF_TELEMETRY_SECTIONS, DEFAULT_MODE, MODE_POLL
    from .coordinator import resolve_interval
    from .transport_poll import PollTransport
    from .transport_sse import SSETransport

    raw = entry.options.get(CONF_TELEMETRY_SECTIONS)
    sections = ",".join(
        name.strip() for name in (raw or ()) if isinstance(name, str) and name.strip()
    )

    if entry.options.get(CONF_MODE, DEFAULT_MODE) == MODE_POLL:
        return PollTransport(api=api, reauth=reauth, sections=sections or None)
    return SSETransport(
        api=api,
        reauth=reauth,
        session=session,
        host=host,
        port=port,
        token=token,
        stream_interval=resolve_interval(entry.options),
        identity_refresh=identity_refresh,
        options_refresh=options_refresh,
        sections=sections or None,
        connect_timeout=resolve_connect_timeout(entry.options),
    )
