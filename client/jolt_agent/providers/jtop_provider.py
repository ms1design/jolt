# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Full-fidelity Jetson/L4T provider on top of the local ``jtop`` client.

Wraps ``jtop.jtop`` (jetson_stats, AGPL — the agent is AGPL too)
talking to ``jtop.service`` over the local Unix socket. **No root required**:
the socket is ``root:jtop`` mode 0660, the agent runs as ``jolt-agent``
(member of the ``jtop`` group) and never sudo's; the service executes
controls as root, this provider only reads.

Design notes:

- ``jtop`` is a device-only dependency and NOT importable in build/CI
  environments — the import is guarded (``_load_jtop``); without it the
  provider reports unavailable and ``default_registry()`` falls back.
- The client is a blocking, thread-based object: every access runs in
  ``asyncio.to_thread`` so the event loop is never blocked.
- ``interval`` honours the jtop floor (0.5 s — ``MIN_INTERVAL`` in jtop.py).
- Stale labelled values are dropped, never frozen: offline CPU
  cores, engines and temperature zones, offline power rails and offline EMC
  are removed from the payload instead of being served with old values.
- ``sections.cpu.processes`` carries the jtop process table as an attribute
  (attr-only non-goal); board uptime rides the ``stats``
  passthrough (``uptime`` in seconds) — neither is a canonical SECTIONS key.

Unit contract of the served sections (jtop fidelity): CPU
frequencies kHz, memory KB, GPU frequencies kHz, temperatures °C, disk GiB
(jtop ``unit: G`` is 1024³ — kept as reported), power converted mW -> W
(canonical ``{total_w, rails}`` shape), temperature served as a
``zones`` list of ``{name, temp_c}`` plus optional ``max_temp_c`` /
``crit_temp_c`` (jtop ``max`` / ``crit`` when finite strictly positive), board as
the canonical flat diagnostics mapping.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

from jolt_agent.gpu_clock import DEVFREQ_DIR, probe_devfreq_gpu_clock
from jolt_agent.providers.base import ProviderError
from jolt_agent.providers.board_info import collect_board, jtop_board_fields
from jolt_agent.providers.sysfs_health import collect

LOGGER = logging.getLogger("jolt_agent.providers.jtop")

# jtop's own floor (MIN_INTERVAL in jtop.py — below it the service cannot
# finish a stats read per tick, jetson_stats issues #414/#482).
JTOP_MIN_INTERVAL = 0.5
# Reconnect cooldown after a failed start / lost connection: the registry
# polls every section, so a dead service must not trigger a start storm.
RETRY_COOLDOWN_SECONDS = 30.0

# Sections this provider knows how to serve (mirrors providers.base.SECTIONS;
# kept explicit so an unknown/new section degrades to null without error).
_HANDLED_SECTIONS = frozenset(
    {
        "stats",
        "cpu",
        "gpu",
        "memory",
        "temperature",
        "power",
        "fan",
        "health",
        "engines",
        "disk",
        "board",
    }
)

# P-Number prefixes of the supported Jetson families.
_FAMILY_PREFIXES = ("p3767", "p3701", "p3834")

# Read-only kernel uptime source (Linux procfs; injectable for hermetic tests).
PROC_UPTIME_PATH = "/proc/uptime"

_CPU_UTILIZATION_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq")
_MEMORY_KEYS = ("RAM", "SWAP", "IRAM")


class JtopClient(Protocol):
    """Read-path subset of ``jtop.jtop`` consumed by :class:`JTopyProvider`.

    Members are typed ``object`` on purpose: real jtop serves plain dicts or
    ``GenericInterface`` controller objects depending on the section, and
    every consumer here guards with isinstance/getattr and sticks to the
    mapping protocol. ``start``/``ok`` mirror the real client lifecycle:
    ``start`` raises ``JtopException`` when the service socket is absent,
    permission is denied, or the client/service minor versions mismatch.
    """

    def start(self) -> None:
        """Connect to ``jtop.service``; raises on any failure."""

    def close(self) -> None:
        """Stop the reader thread and release the service connection."""

    def ok(self, spin: bool = False) -> bool:
        """Liveness check; re-raises the reader thread's stored error."""

    @property
    def board(self) -> object:
        """Platform/hardware/libraries identity dict."""

    @property
    def stats(self) -> object:
        """Simplified tegrastats-style dict (passthrough section)."""

    @property
    def cpu(self) -> object:
        """``{'total': {...}, 'cpu': [per-core dicts]}``."""

    @property
    def memory(self) -> object:
        """RAM/SWAP (+EMC/IRAM) in KB."""

    @property
    def gpu(self) -> object:
        """Per-GPU ``{type, status, freq, power_control}`` mapping."""

    @property
    def engine(self) -> object:
        """Engine groups ``{group: {name: {online, min, max, cur, load}}}``."""

    @property
    def temperature(self) -> object:
        """Thermal zones ``{name: {online, temp, max?, crit?}}`` in °C."""

    @property
    def power(self) -> object:
        """``{'rail': {name: {...mW...}}, 'tot': {...}}`` (INA3221)."""

    @property
    def fan(self) -> object:
        """Per-fan ``{speed: [...], rpm: [...], profile, ...}`` mapping.

        The controller object also carries ``all_profiles(name)`` — the
        full profile catalog the fan section enrichment serves."""

    @property
    def disk(self) -> object:
        """Disk usage dict in GiB (jtop ``unit: G``)."""

    @property
    def processes(self) -> object:
        """GPU/CPU process table (attribute-only data)."""

    @property
    def nvpmodel(self) -> object:
        """``NVPModel`` controller or None when absent on this board."""

    @property
    def jetson_clocks(self) -> object:
        """``JetsonClocks`` controller (bool-like) or None when absent."""


def _load_jtop() -> Callable[..., object] | None:
    """Return the ``jtop.jtop`` client class, or None when not importable.

    Guarded on purpose: ``jtop`` only exists on Jetson/DGX devices (system
    Python + the ``jetson-stats`` pip package); build/CI environments must
    import the agent without it. A broken install degrades to "unavailable",
    never to a crash at agent start.
    """
    try:
        from jtop import jtop  # type: ignore
    except Exception:
        LOGGER.debug("jtop library not importable", exc_info=True)
        return None
    client_factory: Callable[..., object] = jtop
    return client_factory


def jtop_available() -> bool:
    """True when the ``jtop`` client class can be imported (device check)."""
    return _load_jtop() is not None


def detect_family(p_number: object) -> str | None:
    """Family key from a P-Number (``p3767``/``p3701``/``p3834``); else None.

    Unknown P-Numbers (Thor T4000, any DGX Spark) simply yield None — the
    identity chain falls through, this is never an error.
    """
    if not isinstance(p_number, str):
        return None
    normalized = p_number.strip().lower()
    for prefix in _FAMILY_PREFIXES:
        if normalized.startswith(prefix):
            return prefix
    return None


def _json_safe(value: object) -> object:
    """Recursively convert jtop values into JSON-serializable ones.

    ``datetime`` becomes an ISO string, ``timedelta`` a float of seconds,
    dicts/lists recurse; anything unknown falls back to ``str`` so a future
    jtop release can never break serialization (forward-compat).
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def _safe_dict(value: object) -> dict[str, Any]:
    """JSON-safe ``dict[str, Any]`` view of a jtop mapping; ``{}`` otherwise."""
    safe = _json_safe(value)
    if isinstance(safe, dict):
        return dict(safe)
    return {}


def _as_mapping(value: object) -> dict[Any, Any]:
    """Plain-dict view of a jtop section (dict or ``GenericInterface``)."""
    if isinstance(value, dict):
        return value
    items = getattr(value, "items", None)
    if callable(items):
        try:
            return dict(items())
        except Exception:
            # A half-updated controller must not kill the whole section.
            LOGGER.debug("jtop section items unavailable", exc_info=True)
    return {}


def _first_fan_name(fan_object: object) -> str:
    """The first served fan controller name — jtop's own convenience-rule.

    ``jtop.fan.profile`` (the property setter) commands the first fan of
    the board; the agent's rung mirrors exactly that semantics instead of
    inventing a selection.
    """
    names = list(_as_mapping(fan_object))
    if not names:
        raise ProviderError(
            "no fan controller served", code="provider_unavailable", retryable=False
        )
    return str(names[0])


def _attach_fan_profiles(fan_object: object, data: dict[str, Any]) -> dict[str, Any]:
    """Attach the full profile set per fan controller.

    ``jtop.fan.all_profiles(name)`` is the runtime source (the nvfancontrol
    profiles plus ``manual`` — jtop's own catalog, populated from the
    device). A client without the method (test stubs, degraded service)
    simply serves no ``profiles`` key — never invented, never hardcoded.
    """
    getter = getattr(fan_object, "all_profiles", None)
    if not callable(getter):
        return data
    for name, record in data.items():
        if not isinstance(record, dict):
            continue
        try:
            profiles = [str(profile) for profile in getter(name)]
        except Exception:  # jtop raises on unknown names / missing _init
            LOGGER.debug("fan profiles unavailable for %r", name, exc_info=True)
            continue
        if profiles:
            record["profiles"] = profiles
    return data


def _collect_cpu(raw: object) -> dict[str, Any]:
    """Per-core + total CPU with governors; offline cores are dropped."""
    source = _as_mapping(raw)
    total = _safe_dict(source.get("total"))
    cores: dict[str, Any] = {}
    governor: str | None = None
    cpu_list = source.get("cpu")
    if isinstance(cpu_list, (list, tuple)):
        for index, core in enumerate(cpu_list):
            if not isinstance(core, dict) or not core.get("online"):
                continue  # offline core: drop, never freeze
            entry: dict[str, Any] = {
                field: core[field] for field in _CPU_UTILIZATION_FIELDS if field in core
            }
            for key in ("governor", "model"):
                if key in core:
                    entry[key] = core[key]
            if isinstance(core.get("freq"), dict):
                entry["freq"] = _json_safe(core["freq"])
            if governor is None and isinstance(entry.get("governor"), str):
                governor = entry["governor"]
            cores[str(index)] = entry
    if governor is not None:
        total["governor"] = governor  # : cpu['total']['governor']
    return {"total": total, "cores": cores}


def _collect_gpu(raw: object) -> dict[str, Any]:
    """GPU load + freq (min/cur/max, governor); empty when NVML latched off."""
    gpus: dict[str, Any] = {}
    for name, gpu in _as_mapping(raw).items():
        if not isinstance(gpu, dict):
            continue
        entry: dict[str, Any] = {"type": gpu.get("type")}
        for key in ("status", "freq"):
            if isinstance(gpu.get(key), dict):
                entry[key] = _json_safe(gpu[key])
        gpus[str(name)] = entry
    return gpus


def _gpu_available(raw: object) -> bool:
    """True when any GPU reports a numeric load.

    Upstream Jetson Thor bug: a service started before NVML latches the GPU backend
    to an empty state — ``gpu_available`` then goes false while the ``gpu``
    section itself stays present (never hidden).
    """
    for gpu in _as_mapping(raw).values():
        if isinstance(gpu, dict):
            status = gpu.get("status")
            if isinstance(status, dict) and isinstance(status.get("load"), (int, float)):
                return True
    return False


def _collect_engines(raw: object) -> dict[str, Any]:
    """Engines flattened across jtop groups; offline dropped, ``cur`` null-safe.

    ``cur`` stays ``None`` (JSON null) when jtop did not report a rate —
    the integration marks the entity unavailable, never zeroes it.
    """
    engines: dict[str, Any] = {}
    for group in _as_mapping(raw).values():
        if not isinstance(group, dict):
            continue
        for name, engine in group.items():
            if not isinstance(engine, dict) or not engine.get("online"):
                continue  # offline engine: drop
            engines[str(name)] = {
                "min": engine.get("min"),
                "max": engine.get("max"),
                "cur": engine.get("cur"),
                "load": engine.get("load"),
            }
    _enrich_engine_loads(engines)
    return engines


# host1x actmon — the ONE kernel-side per-engine utilization source on
# modern L4T. jtop 7.x stopped computing engine loads (its engine schema is
# online/min/max/cur; the sole load injector is a Thor-VIC debugfs hack),
# so the load sensors would read honestly-unavailable forever on boards
# where the counters exist. This overlay restores them: the actmon nodes
# mirror the engine names (nvdec/nvenc/nvjpg/nvjpg1/ofa/vic — the host1x-
# attached media blocks; APE/DLA/PVA/SE have no monitor), world-readable,
# and report permille over the sampler window (jtop's own Thor reader
# divides by 10 — mirrored here). Absent tree / unmapped engine ⇒ the
# served ``load`` stays exactly what jtop gave (None), never a guess.
ENGINE_ACTMON_DIR = "/sys/kernel/debug/tegra-host1x/actmon"
# Container deploys bind the host tree elsewhere (no /sys/kernel/debug in
# the image) — JOLT_ACTMON_DIR redirects the overlay's root.
ENV_ACTMON_ROOT = "JOLT_ACTMON_DIR"
ENGINE_ACTMON_USAGE = "module0/usage"


def _actmon_loads(root: str | None = None) -> dict[str, float]:
    """``{engine_lower: percent}`` from whatever actmon nodes exist.

    The whole walk is OSError-safe: ``/sys/kernel/debug`` is root-only on
    some layouts, and a denied traverse means no overlay — never a crash.
    """
    loads: dict[str, float] = {}
    try:
        if root is None:
            root = os.environ.get(ENV_ACTMON_ROOT) or ENGINE_ACTMON_DIR
        base = Path(root)
        if not base.is_dir():
            return loads
        for engine_dir in base.iterdir():
            usage = engine_dir / ENGINE_ACTMON_USAGE
            try:
                raw = int(usage.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                continue
            pct = raw / 10.0
            loads[engine_dir.name.lower()] = min(max(pct, 0.0), 100.0)
    except OSError:
        return {}
    return loads


def _enrich_engine_loads(engines: dict[str, Any]) -> None:
    """Overlay actmon utilization onto ``load`` — in place, None-preserving.

    Match is the lowercased engine key against the actmon dir name; a
    jtop-served load (future jetson_stats restore / the Thor VIC hack)
    always wins over the overlay.
    """
    if not engines:
        return
    actmon = _actmon_loads()
    if not actmon:
        return
    for name, record in engines.items():
        if record.get("load") is not None:
            continue
        pct = actmon.get(name.lower())
        if pct is not None:
            record["load"] = round(pct, 1)


def _collect_stats(client: JtopClient) -> dict[str, Any]:
    """jtop stats passthrough, hardened against upstream dict drift.

    jtop's ``stats`` property raises on malformed engine entries — 7.2.2
    ships the JP group's VIC as ``{"load": ...}`` with no ``online``/``cur``,
    and its own ``engine['online']`` lookup KeyError-kills the whole section,
    uptime included. Rebuilt from the same raw pieces with the defensive
    shape every other collector uses: per-engine line from the raw groups
    (malformed entries degrade to omission), uptime from ``/proc/uptime``.
    A healthy ``stats`` property still wins — passthrough first.
    """
    try:
        raw = client.stats  # raises inside jtop on malformed engines
        if isinstance(raw, dict):
            return cast("dict[str, Any]", _json_safe(raw))
    except Exception:
        pass
    stats: dict[str, Any] = {}
    for group in _as_mapping(getattr(client, "engine", None)).values():
        if not isinstance(group, dict):
            continue
        for name, engine in group.items():
            if isinstance(engine, dict) and engine.get("online"):
                stats[str(name)] = (
                    engine.get("cur", "OFF") if engine.get("cur") is not None else "OFF"
                )
    with contextlib.suppress(OSError, ValueError, IndexError):
        stats["uptime"] = float(Path(PROC_UPTIME_PATH).read_text(encoding="ascii").split()[0])
    # Control flags — the passthrough carries them only when jtop's stats
    # survives, and Orin's 7.2.2 never does (the malformed-VIC KeyError).
    # Rebuild the two the integration consumes, verbatim jtop semantics:
    # jetson_clocks ON/OFF from the controller's bool, the nvpmodel name.
    jc = getattr(client, "jetson_clocks", None)
    if jc is not None:
        stats["jetson_clocks"] = "ON" if jc else "OFF"
    nvp_name = getattr(getattr(client, "nvpmodel", None), "name", None)
    if isinstance(nvp_name, str) and nvp_name:
        stats["nvp model"] = nvp_name
    return stats


def _collect_memory(raw: object) -> dict[str, Any]:
    """RAM/SWAP (+IRAM) passthrough in KB; EMC kept only while online."""
    memory: dict[str, Any] = {}
    for key, value in _as_mapping(raw).items():
        if key in _MEMORY_KEYS and isinstance(value, dict):
            memory[str(key)] = _json_safe(value)
        elif key == "EMC" and isinstance(value, dict) and value.get("online"):
            memory["EMC"] = _json_safe(value)  # offline EMC dropped, not frozen
    return memory


def _temp_limit(value: object) -> float | None:
    """Finite strictly-positive thermal limit in °C; None when absent/invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _collect_temperature(raw: object) -> dict[str, Any]:
    """ALL jtop temperature entries verbatim as ``{"zones": [...]}``.

    jtop's temperature dict carries the thermal zones *and* the hwmon-labeled
    sensors ("Composite", "Sensor 1", … on Thor): every entry is
    passed through with its verbatim name. Entries whose ``temp`` is not a
    finite non-negative number (the -256 offline sentinel / missing / NaN /
    ±inf / overflowing) are dropped — a sentinel or non-finite value is never
    served as a reading. Optional per-zone thermal limits
    ride as ``max_temp_c`` (jtop ``max``) and ``crit_temp_c`` (jtop ``crit``)
    only when finite strictly-positive numbers; invalid/absent limits are
    omitted, never invented.
    """
    zones: list[dict[str, Any]] = []
    for name, zone in _as_mapping(raw).items():
        if not isinstance(zone, dict):
            continue
        temp = zone.get("temp")
        if isinstance(temp, bool) or not isinstance(temp, (int, float)):
            continue
        try:
            temp_c = float(temp)
        except (OverflowError, TypeError, ValueError):
            continue  # oversized int: dropped, never crashes the section
        if not math.isfinite(temp_c) or temp_c < 0:
            continue  # offline sentinel / non-finite: dropped, never frozen
        entry: dict[str, Any] = {"name": str(name), "temp_c": temp_c}
        for source_key, target_key in (
            ("max", "max_temp_c"),
            ("crit", "crit_temp_c"),
        ):
            limit = _temp_limit(zone.get(source_key))
            if limit is not None:
                entry[target_key] = limit
        zones.append(entry)
    return {"zones": zones}


def _watts(milliwatts: object) -> float | None:
    """INA3221 milliwatt reading -> watts; None when absent/not numeric."""
    if isinstance(milliwatts, (int, float)) and not isinstance(milliwatts, bool):
        return float(milliwatts) / 1000.0
    return None


def _collect_power(raw: object) -> dict[str, Any]:
    """Canonical power section: ``{"total_w": W | None, "rails": {name: W}}``.

    Rail names ride verbatim from jtop (``VDD_IN``, ``VDD_CPU_SOC_MSS``,
    ``VIN_SYS_5V0``, …); each rail's ``power`` is converted mW → W. The total
    comes from jtop's ``tot`` when reported, else the sum of the online rails
    (INA3221 tot == sum by construction); None stays None. Boards
    without power sensors yield ``{}`` (section present, empty).
    """
    source = _as_mapping(raw)
    if not source:
        return {}
    rails: dict[str, float] = {}
    rails_raw = source.get("rail")
    if isinstance(rails_raw, dict):
        for name, rail in rails_raw.items():
            if not isinstance(rail, dict) or not rail.get("online", True):
                continue  # offline rail: drop, never freeze
            watts = _watts(rail.get("power"))
            if watts is not None:
                rails[str(name)] = watts
    total: float | None = None
    tot = source.get("tot")
    if isinstance(tot, dict):
        total = _watts(tot.get("power"))
    if total is None and rails:
        total = round(sum(rails.values()), 3)
    return {"total_w": total, "rails": rails}


def _nvpmodel_models(nvpmodel: object) -> list[dict[str, Any]]:
    """Mode list ``{id, name, requires_reboot}`` from the jtop NVPModel.

    ``requires_reboot`` is the amber flag: jtop's per-mode status list marks
    a mode ``False`` when its TPC/pg mask differs from the running mode —
    switching to it needs the interactive reboot confirmation (the control
    plane owns the force semantics). Advisory only: jtop overwrites an entry
    after a live switch, so treat it as a hint, not a contract.
    """
    models = getattr(nvpmodel, "models", None)
    status = getattr(nvpmodel, "status", None)
    if not isinstance(models, (list, tuple)):
        return []
    status_list = status if isinstance(status, (list, tuple)) else ()
    result: list[dict[str, Any]] = []
    for mode_id, name in enumerate(models):
        compatible = status_list[mode_id] if mode_id < len(status_list) else True
        result.append({"id": mode_id, "name": str(name), "requires_reboot": not compatible})
    return result


class JTopyProvider:
    """Jetson/L4T provider reading the local ``jtop`` service.

    Lifecycle: the client is created lazily and ``start()``ed once under a
    lock; a raised ``JtopException`` (socket absent, permission denied,
    version mismatch) marks the provider **unready** — ``identity()`` then
    returns None so the chain falls through to device-tree/DMI
    fallbacks, while ``snapshot()``/``capabilities()`` raise retryable
    ``ProviderError`` until a later attempt (past a reconnect cooldown)
    builds a fresh client. A lost connection is detected via
    ``ok(spin=True)`` so stale values are never served as fresh ones.
    """

    def __init__(
        self,
        client: JtopClient | None = None,
        *,
        interval: float = 1.0,
        devfreq_dir: str = DEVFREQ_DIR,
        include_processes: bool = False,
    ) -> None:
        self._injected = client
        self._client = client
        self._interval = max(interval, JTOP_MIN_INTERVAL)
        self._devfreq_dir = devfreq_dir
        # The process table is an opt-in extra: the integration never reads
        # it, and deep-copying the whole table was per-frame dead weight.
        self._include_processes = include_processes
        self._ready = False
        self._lock = asyncio.Lock()
        self._next_attempt = 0.0
        self._last_error = "jtop service not connected"

    @property
    def name(self) -> str:
        return "jtop"

    @property
    def ready(self) -> bool:
        """True once the service connection is up (and still alive)."""
        return self._ready

    def _reset_client(self) -> None:
        """Drop a dead client (best-effort close); a fresh one is built next.

        ``jtop`` is a ``Thread`` subclass — restarting the same object is not
        safe, so a failed start or lost connection discards it and the next
        attempt constructs a new client (matching jtop's own "open a new
        connection after a service restart" guidance). An injected client
        (tests) is kept and simply re-started.
        """
        client, self._client = self._client, self._injected
        if client is not None and client is not self._injected:
            try:
                client.close()
            except Exception:
                LOGGER.debug("jtop client close failed", exc_info=True)

    async def _ensure_started(self) -> JtopClient:
        """Create + start the client once; honour the reconnect cooldown."""
        if self._client is None:
            client_factory = _load_jtop()
            if client_factory is None:
                raise ProviderError(
                    "jtop library not installed", code="provider_unavailable", retryable=False
                )
            self._client = cast("JtopClient", client_factory(interval=self._interval))
        async with self._lock:
            if self._ready:
                return self._client
            now = time.monotonic()
            if now < self._next_attempt:
                raise ProviderError(self._last_error, code="provider_down")
            self._next_attempt = now + RETRY_COOLDOWN_SECONDS
            try:
                await asyncio.to_thread(self._client.start)
            except Exception as exc:
                self._ready = False
                self._last_error = f"jtop service unavailable: {exc}"
                self._reset_client()
                LOGGER.warning("jtop start failed; provider unready: %s", exc)
                raise ProviderError(self._last_error, code="provider_down") from exc
            self._ready = True
            return self._client

    async def _check_alive(self, client: JtopClient) -> None:
        """Liveness gate: a dead reader thread must not serve frozen values."""
        try:
            alive = await asyncio.to_thread(client.ok, True)
        except Exception as exc:  # jtop re-raises the stored reader error
            self._ready = False
            self._last_error = f"jtop connection lost: {exc}"
            self._reset_client()
            raise ProviderError(self._last_error, code="provider_down") from exc
        if not alive:
            self._ready = False
            self._last_error = "jtop client stopped"
            self._reset_client()
            raise ProviderError(self._last_error, code="provider_down")

    async def identity(self) -> dict[str, Any] | None:
        """Board identity dict; None when unready (fallbacks then serve)."""
        try:
            client = await self._ensure_started()
            await self._check_alive(client)
        except ProviderError:
            return None
        try:
            board = await asyncio.to_thread(lambda: client.board)
        except Exception:
            LOGGER.warning("jtop board read failed", exc_info=True)
            return None
        safe = _json_safe(board)
        if isinstance(safe, dict) and safe:
            return safe
        return None

    async def set_fan_profile(self, profile: str) -> None:
        """Queue a named-profile switch through the connected jtop service.

        The control rung of the fan ladder (``control.FanRungProvider``):
        jetson-stats' client only ``put()``s the command — the host-side
        root ``JtopServer`` runs the real ``FanService`` mechanism, so the
        switch applies without systemctl/sudo in the agent's environment.
        """
        client = await self._ensure_started()
        await asyncio.to_thread(self._fan_set_profile_sync, client, profile)

    async def set_fan_speed(self, speed_percent: float) -> None:
        """Queue a manual speed (0-100) through the connected jtop service."""
        client = await self._ensure_started()
        await asyncio.to_thread(self._fan_set_speed_sync, client, speed_percent)

    @staticmethod
    def _fan_set_profile_sync(client: JtopClient, profile: str) -> None:
        fan_obj = client.fan
        setter = getattr(fan_obj, "set_profile", None)
        if not callable(setter):
            raise ProviderError(
                "jtop client cannot command fans", code="provider_unavailable", retryable=False
            )
        name = _first_fan_name(fan_obj)
        try:
            setter(name, profile)
        except Exception as exc:  # jtop raises on unknown name/profile
            raise ProviderError(f"fan profile command rejected: {exc}") from exc

    @staticmethod
    def _fan_set_speed_sync(client: JtopClient, speed_percent: float) -> None:
        fan_obj = client.fan
        setter = getattr(fan_obj, "set_speed", None)
        if not callable(setter):
            raise ProviderError(
                "jtop client cannot command fans", code="provider_unavailable", retryable=False
            )
        name = _first_fan_name(fan_obj)
        try:
            setter(name, speed_percent, 0)
        except Exception as exc:  # jtop raises on unknown name / bad speed
            raise ProviderError(f"fan speed command rejected: {exc}") from exc

    async def capabilities(self) -> dict[str, Any]:
        """Control surface, nvpmodel modes (amber flags), family, GPU state."""
        client = await self._ensure_started()
        await self._check_alive(client)
        return await asyncio.to_thread(self._read_capabilities, client)

    def _read_capabilities(self, client: JtopClient) -> dict[str, Any]:
        controls: list[str] = []
        nvpmodel_models: list[dict[str, Any]] = []
        if client.nvpmodel is not None:
            controls.append("nvpmodel")
            nvpmodel_models = _nvpmodel_models(client.nvpmodel)
        jetson_clocks: bool | None = None
        if client.jetson_clocks is not None:
            controls.append("jetson_clocks")
            jetson_clocks = bool(client.jetson_clocks)
        board = client.board
        hardware = board.get("hardware") if isinstance(board, dict) else None
        p_number = hardware.get("P-Number") if isinstance(hardware, dict) else None
        family = detect_family(p_number)
        # Fan advertisement mirrors the apply ladder's reality (QA
        # follow-up): a known family AND a live service connection — the
        # probe only runs with a started client, so the jtop-service rung
        # exists by construction here; a dead service degrades the whole
        # probe (ProviderError), never an advertise-without-a-rung.
        if client.fan is not None and _as_mapping(client.fan) and family is not None:
            controls.append("fan")
        # GPU clock ceiling advertisement mirrors the control's family gate:
        # a known family AND a readable GPU devfreq ladder (unprivileged
        # sysfs read — the nodes exist on every supported Jetson module).
        # The advert carries the family's curated presets plus the mode
        # default (the devfreq ``max_freq`` read BEFORE any cap is applied).
        gpu_clock: dict[str, Any] | None = None
        if family is not None:
            gpu_clock = probe_devfreq_gpu_clock(self._devfreq_dir, family)
            if gpu_clock is not None:
                controls.append("gpu_clock")
        caps: dict[str, Any] = {
            "controls": controls,
            "nvpmodel_models": nvpmodel_models,
            "gpu_available": _gpu_available(client.gpu),
            "family": family,
            "jetson_clocks": jetson_clocks,
        }
        if gpu_clock is not None:
            caps["gpu_clock"] = gpu_clock
        return caps

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        """Serve the canonical sections this provider can fill.

        A per-section collector failure raises ``ProviderError`` for its
        section; the registry's batched path uses :meth:`snapshot_detailed`
        to keep every other section intact.
        """
        data, part_errors = await self.snapshot_detailed(sections)
        if part_errors:
            first = next(iter(part_errors.values()))
            raise ProviderError(
                str(first.get("message", "jtop section failed")),
                code=str(first.get("code", "section_error")),
                retryable=bool(first.get("retryable", True)),
            )
        return data

    async def snapshot_detailed(
        self, sections: Sequence[str]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read every requested section in ONE worker-thread hop.

        The liveness gate and all section collectors run together inside a
        single ``asyncio.to_thread`` call (no per-section thread dispatch /
        repeated ``ok()`` probe). A dead connection raises ``provider_down``
        for the whole provider; an individual failed collector comes back in
        the errors map so the registry keeps every other section intact.
        """
        unique = list(dict.fromkeys(sections))
        if not unique:
            return {}, {}
        client = await self._ensure_started()
        status, detail, data, part_errors = await asyncio.to_thread(
            self._read_sections_sync, client, unique
        )
        if status != "ok":
            self._ready = False
            self._last_error = (
                f"jtop connection lost: {detail}" if status == "lost" else "jtop client stopped"
            )
            self._reset_client()
            raise ProviderError(self._last_error, code="provider_down")
        return data, part_errors

    def _read_sections_sync(
        self, client: JtopClient, sections: Sequence[str]
    ) -> tuple[str, str | None, dict[str, Any], dict[str, Any]]:
        """Worker-thread body: liveness check + batched section reads."""
        try:
            alive = client.ok(True)
        except Exception as exc:
            return "lost", str(exc), {}, {}
        if not alive:
            return "stopped", None, {}, {}
        data: dict[str, Any] = {}
        part_errors: dict[str, Any] = {}
        for section in sections:
            if section not in _HANDLED_SECTIONS:
                continue  # unknown section: not served (null without error)
            try:
                data[section] = self._read_section(client, section)
            except Exception as exc:
                part_errors[section] = ProviderError(
                    f"jtop section {section} failed: {exc}", code="section_error"
                ).as_problem()
        return "ok", None, data, part_errors

    def _read_section(self, client: JtopClient, section: str) -> object:
        if section == "cpu":
            data = _collect_cpu(client.cpu)
            if self._include_processes:
                try:
                    # opt-in attr-only process table: never fail cpu over it
                    data["processes"] = _json_safe(client.processes)
                except Exception:
                    LOGGER.debug(
                        "process table unavailable; cpu section still served",
                        exc_info=True,
                    )
            return data
        if section == "gpu":
            return _collect_gpu(client.gpu)
        if section == "engines":
            return _collect_engines(client.engine)
        if section == "memory":
            return _collect_memory(client.memory)
        if section == "temperature":
            return _collect_temperature(client.temperature)
        if section == "power":
            return _collect_power(client.power)
        if section == "health":
            # sysfs/hwmon/NVML probes — independent of the jtop client; an
            # absent hwmon class yields None (no entities, never hollow).
            # Cache for at most one second so a faster client request never
            # gets stale health data when the agent config interval is long.
            return collect(max_age=max(0.0, min(self._interval, 1.0) * 0.9))
        if section == "stats":
            return _collect_stats(client)
        if section == "fan":
            # jtop serves fan as a GenericInterface object, not a plain dict
            data = _safe_dict(_as_mapping(client.fan))
            return _attach_fan_profiles(client.fan, data)
        if section == "disk":
            return _safe_dict(client.disk)
        if section == "board":
            # Canonical flat board: jtop hardware/platform/libraries
            # mapped + the cached stdlib static layer.
            return _safe_dict(collect_board(jtop_board_fields(_as_mapping(client.board))))
        raise ProviderError(f"unknown section {section}", retryable=False)


__all__ = ["JTopyProvider", "detect_family", "jtop_available"]
