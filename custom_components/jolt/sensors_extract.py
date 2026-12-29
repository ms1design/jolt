"""Pure snapshot-shape extraction helpers (no HA entity code).

Both provider shapes are understood: the jtop recorded shape and the DGX
Spark flat shape (the agent serves both). The helpers are pure functions so
the shape mapping is unit-testable without HA.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import wraps
from typing import Any, TypeVar, cast

from .transport import AgentSnapshot

# jtop serves CPU/GPU/EMC frequencies in kHz; the entity contract wants the GPU
# frequency in MHz. Disk stays in jtop GiB (1024³ — kept as reported).
_KHZ_TO_MHZ = 1000.0
_KB_TO_MIB = 1024.0
_MIB_TO_GIB = 1024.0
_GIB = 1024.0**3

_R = TypeVar("_R")
# Single-entry-per-helper memo keyed on the section mapping's identity.
# One parsed snapshot reuses the very same section dicts across every
# entity property access in a tick; keying on object identity collapses the
# O(entities × records) re-extraction to one build per section per tick.
# The cached mapping reference is held so a recycled ``id`` can never alias.
_EXTRACT_CACHE: dict[str, tuple[Mapping[str, Any], Any]] = {}


def _clone_result(value: Any) -> Any:  # noqa: ANN401 — recursive container copy
    """Defensive copy of mutable containers from the memo cache.

    Frozen dataclass records and scalars pass through unchanged; dicts/lists/
    tuples are rebuilt so a caller mutating an attribute or intermediate
    container can never poison the cache for later readers.
    """
    if isinstance(value, dict):
        return {key: _clone_result(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_result(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_clone_result(item) for item in value)
    return value


def _memoized(
    func: Callable[[Mapping[str, Any]], _R],
) -> Callable[[Mapping[str, Any]], _R]:
    """Identity-memoize a pure one-mapping extraction helper."""

    @wraps(func)
    def wrapper(mapping: Mapping[str, Any]) -> _R:
        if not mapping:
            # Callers pass a fresh ``section or {}`` for empty/missing
            # sections; do not evict the live entry for a different mapping.
            return func(mapping)
        hit = _EXTRACT_CACHE.get(func.__name__)
        if hit is not None and hit[0] is mapping:
            return cast("_R", _clone_result(hit[1]))
        value = func(mapping)
        _EXTRACT_CACHE[func.__name__] = (mapping, value)
        return cast("_R", _clone_result(value))

    return wrapper


def clear_extract_cache() -> None:
    """Drop every memoized extraction (tests / snapshot reset seam)."""
    _EXTRACT_CACHE.clear()


def _number(value: Any) -> float | None:
    """A finite JSON number as float; bools/oversized/malformed are ``None``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    return None


def _positive_number(value: Any) -> float | None:
    """A finite strictly-positive JSON number as float; else ``None``."""
    number = _number(value)
    return number if number is not None and number > 0 else None


def _mapping(value: Any) -> Mapping[str, Any]:
    """Defensive ``Mapping`` view of a served payload; empty otherwise."""
    return value if isinstance(value, Mapping) else {}


def _section(snapshot: AgentSnapshot | None, name: str) -> Mapping[str, Any] | None:
    """Current section payload, or ``None`` when absent/null/no snapshot."""
    if snapshot is None:
        return None
    section = snapshot.sections.get(name)
    return section if isinstance(section, dict) else None


def _cpu_total(cpu: Mapping[str, Any]) -> Mapping[str, Any]:
    return _mapping(cpu.get("total"))


@_memoized
def _cpu_cores(cpu: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Per-core utilization keyed by core index.

    jtop serves ``{"cores": {"0": ...}}``; the DGX Spark provider serves
    ``cpu_0``/``cpu_1``/... at the top level (source column).
    """
    cores = cpu.get("cores")
    if isinstance(cores, dict):
        return {str(key): _mapping(value) for key, value in cores.items()}
    return {
        key[len("cpu_") :]: _mapping(value)
        for key, value in cpu.items()
        if key.startswith("cpu_") and isinstance(value, dict)
    }


@_memoized
def _core_frequencies(cpu: Mapping[str, Any]) -> dict[str, float]:
    """Current per-core frequency (kHz) — attribute data of the governor."""
    frequencies: dict[str, float] = {}
    for core, data in _cpu_cores(cpu).items():
        cur = _number(_mapping(data.get("freq")).get("cur"))
        if cur is not None:
            frequencies[core] = cur
    return frequencies


def _mhz(kilohertz: Any) -> float | None:
    value = _number(kilohertz)
    return None if value is None else value / _KHZ_TO_MHZ


def _mib_to_gib(mib: float | None) -> float | None:
    """MiB → GiB, None-preserving (the memory/swap entity contract)."""
    return None if mib is None else mib / _MIB_TO_GIB


@_memoized
def _gpu_record(gpu: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Normalized GPU record: ``load`` % + frequencies in MHz (cur/min/max).

    Understands both shapes: the jtop per-GPU dict (frequencies kHz) and the
    flat DGX Spark nvidia-smi record (clocks already MHz, no minimum).
    """
    if "load" in gpu or "clocks" in gpu:  # DGX Spark flat record
        clocks = _mapping(gpu.get("clocks"))
        return {
            "load": _number(gpu.get("load")),
            "freq_cur_mhz": _number(clocks.get("sm")),
            "freq_min_mhz": None,
            "freq_max_mhz": _number(clocks.get("sm_max")),
            # GB10 throttle telemetry (nvidia-smi -q PERFORMANCE): absent
            # keys on the jtop shape, absent/None here when the block is
            # unreadable — attributes stay honest either way.
            "throttle_active": gpu.get("throttle_active"),
            "throttle_counters_us": gpu.get("throttle_counters_us"),
        }
    for entry in gpu.values():  # jtop: first GPU record
        if not isinstance(entry, dict):
            continue
        freq = _mapping(entry.get("freq"))
        return {
            "load": _number(_mapping(entry.get("status")).get("load")),
            "freq_cur_mhz": _mhz(freq.get("cur")),
            "freq_min_mhz": _mhz(freq.get("min")),
            "freq_max_mhz": _mhz(freq.get("max")),
        }
    return None


def _jtop_memory(record: Any) -> dict[str, float | None]:
    """jtop RAM/SWAP record (KB) → used/total MiB + percent."""
    data = _mapping(record)
    used, total = _number(data.get("used")), _number(data.get("tot"))
    return {
        "used_mib": None if used is None else used / _KB_TO_MIB,
        "total_mib": None if total is None else total / _KB_TO_MIB,
        "percent": None if used is None or not total else 100.0 * used / total,
    }


def _emc_record(record: Any) -> dict[str, float | None] | None:
    """EMC utilization (``val`` %) + frequency bounds; ``None`` when absent."""
    emc = _mapping(record)
    if not emc:
        return None
    return {
        "percent": _number(emc.get("val")),
        "frequency_cur_khz": _number(emc.get("cur")),
        "frequency_max_khz": _number(emc.get("max")),
        "frequency_min_khz": _number(emc.get("min")),
    }


@_memoized
def _memory_views(
    memory: Mapping[str, Any],
) -> tuple[
    dict[str, float | None], dict[str, float | None], dict[str, float | None] | None
]:
    """(RAM, SWAP, EMC) in MiB/% — jtop KB shape or Spark flat MiB shape."""
    if "RAM" in memory or "SWAP" in memory:  # jtop: KB per pool
        return (
            _jtop_memory(memory.get("RAM")),
            _jtop_memory(memory.get("SWAP")),
            _emc_record(memory.get("EMC")),
        )
    # DGX Spark: flat MiB record from /proc/meminfo
    return (
        {
            "used_mib": _number(memory.get("used_mib")),
            "total_mib": _number(memory.get("total_mib")),
            "percent": _number(memory.get("used_percent")),
        },
        {
            "used_mib": _number(memory.get("swap_used_mib")),
            "total_mib": _number(memory.get("swap_total_mib")),
            "percent": _number(memory.get("swap_used_percent")),
        },
        None,
    )


@dataclass(frozen=True, slots=True)
class TemperatureZone:
    """One thermal zone: current reading + optional thermal limits (°C)."""

    temp_c: float | None
    max_temp_c: float | None = None
    crit_temp_c: float | None = None


@_memoized
def _temperature_zone_records(
    temperature: Mapping[str, Any],
) -> dict[str, TemperatureZone]:
    """Zone name → :class:`TemperatureZone` (reading + optional limits).

    Understands both served shapes: the Spark/jtop ``zones`` list
    (``{name, temp_c, max_temp_c?, crit_temp_c?}``) and the legacy jtop zone
    dict (``{name: {temp, max?, crit?}}``), so agents predating the limit
    attributes keep working with limits omitted.
    """
    zones = temperature.get("zones")
    result: dict[str, TemperatureZone] = {}
    if isinstance(zones, list):
        for zone in zones:
            data = _mapping(zone)
            name = data.get("name")
            if isinstance(name, str) and name:
                result[name] = TemperatureZone(
                    temp_c=_number(data.get("temp_c")),
                    max_temp_c=_positive_number(data.get("max_temp_c")),
                    crit_temp_c=_positive_number(data.get("crit_temp_c")),
                )
        return result
    for name, zone in temperature.items():
        if not isinstance(zone, dict):
            continue
        data = _mapping(zone)
        result[str(name)] = TemperatureZone(
            temp_c=_number(data.get("temp")),
            max_temp_c=_positive_number(data.get("max")),
            crit_temp_c=_positive_number(data.get("crit")),
        )
    return result


def _temperature_zones(temperature: Mapping[str, Any]) -> dict[str, float | None]:
    """Zone name → °C. jtop zone dict or Spark ``zones`` list."""
    return {
        name: zone.temp_c
        for name, zone in _temperature_zone_records(temperature).items()
    }


@_memoized
def _power_view(
    power: Mapping[str, Any],
) -> tuple[dict[str, float | None], float | None]:
    """(rails in W, total in W) from the canonical power section.

    Canonical shape: ``{"total_w": W | None, "rails":
    {name: W}}``. The legacy jtop-agent shape (``rail``/``tot`` dicts with a
    converted ``power`` key) is still understood so a not-yet-upgraded agent
    keeps serving; ``total_w`` wins when both are present.
    """
    total: float | None = None
    if "total_w" in power:
        total = _number(power.get("total_w"))
    rails_raw = power.get("rails")
    if isinstance(rails_raw, dict):
        rails = {str(name): _number(value) for name, value in rails_raw.items()}
    else:
        rails = {}
        legacy_rails = power.get("rail")
        if isinstance(legacy_rails, dict):
            rails = {
                str(name): _number(_mapping(rail).get("power"))
                for name, rail in legacy_rails.items()
            }
        if total is None:
            total = _number(_mapping(power.get("tot")).get("power"))
    return rails, total


@dataclass(frozen=True, slots=True)
class FanRecord:
    """One physical fan: entity suffix/name + RPM + PWM %."""

    suffix: str
    name: str
    rpm: float | None
    pwm_percent: float | None


def _list_value(value: Any, index: int) -> float | None:
    if isinstance(value, list) and index < len(value):
        return _number(value[index])
    return None


def _list_len(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


@_memoized
def _fan_records(fan: Mapping[str, Any]) -> list[FanRecord]:
    """Speed records from the fan section.

    jtop serves one dict per fan controller (``speed``/``rpm`` lists per
    physical fan); the DGX Spark provider serves flat ``{"rpm": [...],
    "pwm": [...]}`` lists aligned per hwmon/channel — missing sides are
    ``None`` placeholders so equal indices are the same physical fan.
    The controller's ``profile`` is NOT a sensor here — the fan entity owns
    the preset surface (``preset_mode`` attribute + preset catalog), and the
    mirror sensor was removed pre-1.0.
    """
    controllers = {
        key: _mapping(value) for key, value in fan.items() if isinstance(value, dict)
    }
    if not controllers:  # DGX Spark flat rpm/pwm lists (or empty section)
        rpms = fan.get("rpm")
        pwms = fan.get("pwm")
        count = max(_list_len(rpms), _list_len(pwms))
        return [
            FanRecord(
                "fan_speed" if count == 1 else f"fan_speed_{index}",
                "fan speed" if count == 1 else f"fan speed {index + 1}",
                _list_value(rpms, index),
                _list_value(pwms, index),
            )
            for index in range(count)
        ]

    speeds: list[FanRecord] = []
    single = len(controllers) == 1
    for key, controller in controllers.items():
        speed_list, rpm_list = controller.get("speed"), controller.get("rpm")
        count = max(_list_len(speed_list), _list_len(rpm_list), 1)
        for index in range(count):
            if single and count == 1:
                suffix, name = "fan_speed", "fan speed"
            elif count == 1:
                suffix, name = f"fan_speed_{key}", f"fan speed {key}"
            else:
                suffix, name = (
                    f"fan_speed_{key}_{index}",
                    f"fan speed {key} {index + 1}",
                )
            speeds.append(
                FanRecord(
                    suffix,
                    name,
                    _list_value(rpm_list, index),
                    _list_value(speed_list, index),
                )
            )
    return speeds


@_memoized
def _disk_records(disk: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Used-GiB records: jtop root view or the Spark per-mountpoint list.

    jtop reports GiB directly (``unit: G`` is 1024³ — kept as reported);
    Spark serves bytes per mount and is converted here.

    The Spark list is deduplicated per DEVICE: bind mounts of the
    same device (``/etc/hostname``, ``/etc/hosts``, …) must collapse into one
    record — ``/`` preferred, else the longest real mountpoint. The dedupe
    also runs here so an OLD per-mount agent payload degrades gracefully
    instead of spawning ``disk_usage_0..N`` duplicates.
    """
    mounts = disk.get("mounts")
    if isinstance(mounts, list):
        best: dict[str, Mapping[str, Any]] = {}
        order: list[str] = []
        for mount in mounts:
            data = _mapping(mount)
            device = str(data.get("device") or "")
            current = best.get(device)
            if current is None:
                best[device] = data
                order.append(device)
            elif _prefers_mount(data, current):
                best[device] = data
        records: list[dict[str, Any]] = []
        for device in order:
            data = best[device]
            used_bytes = _number(data.get("used_bytes"))
            total_bytes = _number(data.get("total_bytes"))
            mount_point = data.get("mount")
            records.append(
                {
                    "mount": mount_point if isinstance(mount_point, str) else None,
                    "used_gib": None if used_bytes is None else used_bytes / _GIB,
                    "total_gib": None if total_bytes is None else total_bytes / _GIB,
                    "percent": _number(data.get("used_percent")),
                }
            )
        return records
    used, total = _number(disk.get("used")), _number(disk.get("total"))
    return [
        {
            "mount": None,
            "used_gib": used,
            "total_gib": total,
            "percent": None if used is None or not total else 100.0 * used / total,
        }
    ]


def _prefers_mount(candidate: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """True when ``candidate`` better represents its device."""
    candidate_mount = str(candidate.get("mount") or "")
    current_mount = str(current.get("mount") or "")
    if candidate_mount == "/":
        return current_mount != "/"
    if current_mount == "/":
        return False
    return len(candidate_mount) > len(current_mount)


def _board_uptime_seconds(stats: Mapping[str, Any] | None) -> float | None:
    """Board uptime in seconds from the ``stats`` section, or ``None``.

    jtop rides the passthrough ``uptime`` key; the Spark provider serves
    ``uptime_s``. ``None`` when neither is present — the uptime sensor then
    reports unavailable rather than falling back to the agent-PROCESS
    uptime (``meta.uptime``), which resets on every agent restart and would
    misreport device reboots.
    """
    if stats is None:
        return None
    for key in ("uptime", "uptime_s"):
        value = stats.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value >= 0:
            return float(value)
    return None
