"""Sysfs/hwmon health probes — the jtop SYSFS-tab data, agent-side.

The jtop 7.2 GUI added a SYSFS page reading raw kernel interfaces; none of
it is exposed through the ``jtop()`` python API, so this module re-implements
the readers against the same paths. Sysfs is a kernel ABI — the shapes are
stable across jetson_stats releases, unlike the GUI internals (which drag
curses and a ``stdscr``; not importable at this layer).

Every collector is presence-gated: a missing hwmon class or device node
yields an empty payload, and the section as a whole degrades to ``None``
when nothing is found — the caller serves ``null``, never a guess. The one
piece imported from jetson_stats is ``jtop.core.thor_gpu
.nvml_codec_utilization`` (NVML handle choreography worth reusing); guarded,
optional, and treated as enrichment — its absence only drops the codec block.

Board variance is handled by scanning, never hardcoding: OC counters come
from whatever ``soctherm``-named hwmon exists, PWM/tach controllers and
INA rails are discovered per-hwmon. Verified on AGX Orin (``oc3`` counter,
3-channel ina3221) and AGX Thor (``soctherm_oc``, ina3221 + ina238).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

SYSFS = "/sys"
OC_HWMON_NAME = "soctherm_oc"

# Short TTL cache of the last collect() payload (hwmon topology + values +
# NVML codec block). The provider calls with
# max_age = min(config_interval, 1.0) x 0.9 so one tick costs one sysfs/NVML
# pass and a faster stream request never receives stale health data; direct
# callers get a small default. The SYSFS root is part of the cache key so a monkeypatched
# test tree never aliases production. clear_cache() is the explicit seam.
_DEFAULT_CACHE_TTL = 0.75
_CACHE: tuple[str, float, dict[str, Any] | None] | None = None


def clear_cache() -> None:
    """Drop the cached collect() payload (tests / device-tree swap seam)."""
    global _CACHE
    _CACHE = None


def _read_int(path: str) -> int | None:
    try:
        return int(Path(path).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _read_str(path: str) -> str | None:
    try:
        value = Path(path).read_text(encoding="ascii").strip()
    except OSError:
        return None
    return value or None


def _hwmon_by_name(name: str) -> str | None:
    """The hwmon dir whose ``name`` attribute matches, sorted-stable."""
    for hwmon in sorted(Path(SYSFS).glob("class/hwmon/hwmon*")):
        if _read_str(str(hwmon / "name")) == name:
            return str(hwmon)
    return None


def _collect_oc() -> dict[str, Any] | None:
    """OC counters + throttle-enable flags from the soctherm hwmon."""
    hwmon = _hwmon_by_name(OC_HWMON_NAME)
    if hwmon is None:
        return None
    base = Path(hwmon)
    counters = {
        path.name.replace("_event_cnt", ""): count
        for path in sorted(base.glob("oc*_event_cnt"))
        if (count := _read_int(str(path))) is not None
    }
    throttle = {
        path.name.replace("_throt_en", ""): flag
        for path in sorted(base.glob("oc*_throt_en"))
        if (flag := _read_int(str(path))) is not None
    }
    payload: dict[str, Any] = {"hwmon": base.name}
    if counters:
        payload["counters"] = counters
    if throttle:
        payload["throttle_enabled"] = throttle
    return payload or None


def _collect_trip_zones() -> list[dict[str, Any]]:
    """Thermal zones vs their trip points — ``above`` is the live signal."""
    zones: list[dict[str, Any]] = []
    for zone in sorted(Path(SYSFS).glob("devices/virtual/thermal/thermal_zone*")):
        name = _read_str(str(zone / "type"))
        temp = _read_int(str(zone / "temp"))
        # Offline thermal zones read -256000 (or a bogus 0): drop them before
        # they become a trip-zone entry with `above` computed against noise.
        if name is None or temp is None or temp <= 0:
            continue
        for trip_path in sorted(zone.glob("trip_point_*_temp")):
            index = trip_path.name.split("_")[2]
            trip = _read_int(str(trip_path))
            if trip is None or trip <= 0:
                continue
            trip_type = _read_str(str(zone / f"trip_point_{index}_type")) or "?"
            zones.append(
                {
                    "zone": name,
                    "temp_c": round(temp / 1000, 3),
                    "trip_c": round(trip / 1000, 3),
                    "trip_type": trip_type,
                    "above": temp >= trip,
                }
            )
    return zones


def _collect_fans() -> list[dict[str, Any]]:
    """PWM duty (percent) + raw enable across every hwmon that has one."""
    fans: list[dict[str, Any]] = []
    for hwmon in sorted(Path(SYSFS).glob("class/hwmon/hwmon*")):
        hwmon_name = _read_str(str(hwmon / "name")) or hwmon.name
        pwm_paths = sorted([*hwmon.glob("pwm[0-9]"), *hwmon.glob("pwm[0-9][0-9]")])
        for pwm_path in pwm_paths:
            pwm = _read_int(str(pwm_path))
            if pwm is None:
                continue
            enable_path = pwm_path.with_name(pwm_path.name + "_enable")
            fan: dict[str, Any] = {
                "hwmon": hwmon_name,
                "id": pwm_path.name,
                "duty_pct": round(pwm / 2.55, 2),
            }
            enable = _read_int(str(enable_path)) if enable_path.exists() else None
            if enable is not None:
                fan["mode_raw"] = enable
            fans.append(fan)
    return fans


def _collect_rails() -> list[dict[str, Any]]:
    """INA-style rail currents (mA) + optional labels and per-channel max."""
    rails: list[dict[str, Any]] = []
    for hwmon in sorted(Path(SYSFS).glob("class/hwmon/hwmon*")):
        hwmon_name = _read_str(str(hwmon / "name")) or ""
        if not hwmon_name.startswith("ina"):
            continue
        for curr_path in sorted(hwmon.glob("curr[0-9]*_input")):
            channel = curr_path.name.split("_")[0].replace("curr", "")
            current = _read_int(str(curr_path))
            if current is None:
                continue
            rail: dict[str, Any] = {
                "hwmon": hwmon_name,
                "channel": channel,
                "current_ma": current,
            }
            label = _read_str(str(hwmon / f"curr{channel}_label"))
            if label:
                rail["label"] = label
            max_ma = _read_int(str(hwmon / f"curr{channel}_max"))
            if max_ma is not None:
                rail["max_ma"] = max_ma
            volt = _read_int(str(hwmon / f"in{channel}_input"))
            if volt is not None:
                rail["bus_mv"] = volt
            rails.append(rail)
    return rails


def _collect_codec() -> dict[str, Any] | None:
    """Per-block codec utilization via jtop's own NVML helper (7.2+).

    Guarded twice: the import (older jetson_stats / no pynvml) and the call
    (NVML init failure) — the block simply drops out on either.
    """
    try:
        from jtop.core.thor_gpu import nvml_codec_utilization  # type: ignore
    except ImportError:  # pragma: no cover - jtop 7.2+ only
        return None
    try:
        util = nvml_codec_utilization()
    except Exception:  # NVML runtime states; the block simply drops
        return None
    if not util:
        return None
    return {str(block): {"pct": pct, "window_us": window} for block, (pct, window) in util.items()}


def _collect_uncached() -> dict[str, Any] | None:
    payload: dict[str, Any] = {}
    if oc := _collect_oc():
        payload["oc"] = oc
    if zones := _collect_trip_zones():
        payload["trip_zones"] = zones
        payload["throttle_active"] = any(zone["above"] for zone in zones)
    if fans := _collect_fans():
        payload["fans"] = fans
    if rails := _collect_rails():
        payload["rails_ma"] = rails
    if codec := _collect_codec():
        payload["codec"] = codec
    return payload or None


def collect(*, max_age: float | None = None) -> dict[str, Any] | None:
    """The ``health`` section payload — ``None`` when nothing applies.

    A container without the hwmon classes, an unknown board, or an agent
    without GPU libs all degrade to ``None``: the integration serves no
    health entities rather than hollow ones. Production reads the live
    ``/sys`` tree via the module-level :data:`SYSFS` constant (tests
    monkeypatch ``SYSFS`` to a fake tree). Results are cached for
    ``max_age`` seconds (default :data:`_DEFAULT_CACHE_TTL`; ``<= 0``
    bypasses the cache) keyed on the SYSFS root.
    """
    global _CACHE
    ttl = _DEFAULT_CACHE_TTL if max_age is None else max_age
    now = time.monotonic()
    cached = _CACHE
    if ttl > 0.0 and cached is not None and cached[0] == SYSFS and now - cached[1] < ttl:
        return cached[2]
    payload = _collect_uncached()
    if ttl > 0.0:
        _CACHE = (SYSFS, now, payload)
    return payload
