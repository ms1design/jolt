# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""DGX Spark (GB10) provider —  fallback B, stdlib only.

DGX OS has no jtop: cpu/memory/swap/disk/uptime are parsed straight from
``/proc`` (read-only parsing — no psutil, no extra dependency), GPU
util/temp/power/clocks come from a single ``nvidia-smi --query-gpu``
subprocess (2 s timeout, 1 s result cache shared by every section), SoC
temps from ACPI thermal zones, fan RPM from hwmon (read-only — the EC owns
the curve), and suspend capability from ``/sys/power/mem_sleep``.

**GPU memory is never read from NVML on GB10**: ``Memory-Usage`` reports
"Not Supported" by design (unified memory); RAM comes from
``/proc/meminfo`` instead.

Section shapes served (consumed by the integration):

- ``stats``       ``{"state", "uptime_s", "boot_time"}``
- ``cpu``         ``{"total": pct, "cpu_0": pct, ...}`` — each ``pct`` is
  ``{"user", "system", "idle"}`` (idle includes iowait; percentages over the
  sampling window) plus ``governor`` per core (sysfs ``scaling_governor``,
  absent → key absent) and the first core's governor on ``total``.
- ``gpu``         ``{"name", "load", "temperature_c", "power_w", "clocks"}``
- ``memory``      MiB totals/used + swap, from ``/proc/meminfo``.
- ``temperature`` ``{"zones": [{"name", "temp_c"}, ...]}`` — thermal zones
  (offline zones dropped, not frozen), the GPU zone when nvidia-smi answered,
  and the hwmon ``temp<N>_label`` sensors verbatim. Online thermal zones
  also carry optional ``max_temp_c`` (lowest positive kernel trip threshold)
  and ``crit_temp_c`` (the ``critical`` trip) when present; hwmon/GPU zones
  keep name+temp_c only.
- ``power``       ``{"total_w": float | None, "rails": {}}`` — nvidia-smi
  ``power.draw``; GB10 exposes no per-rail telemetry via nvidia-smi, so the
  rails map stays empty (canonical shape).
- ``fan``         ``{"rpm": [int, ...], "pwm": [float, ...]}`` — hwmon
  ``fan*_input`` (or the jtop-style ``rpm`` file, e.g. pwm_tach on Thor) RPM
  and ``pwm<N>`` duty (0-255 → %), read-only. Stock DGX OS has no hwmon PWM
  channel, so when no ``pwm<N>`` exists the tach RPM is normalized onto the
  ACPI fine-grain scale (``FMIN`` 975 → 0 %, ``FMAX`` 4350 → 100 %) — the
  same 0-100 % range the ACPI ``_FSL`` fan control uses.
- ``disk``        ``{"mounts": [{"device", "mount", "total_bytes",
  "used_bytes", "used_percent"}, ...]}`` — real block devices only, ONE
  entry per device: ``/`` preferred, else the longest real mountpoint (QA
  S1-1 — bind mounts of the same device no longer duplicate).
- ``board``       canonical flat diagnostics mapping (board_info).
- ``engines``    omitted — no per-engine telemetry via nvidia-smi on GB10.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from jolt_agent.gpu_clock import FAMILY_GPU_CLOCK_PRESETS_MHZ, MECHANISM_SMI
from jolt_agent.kernelfs import parse_mem_sleep_states, parse_meminfo
from jolt_agent.providers.base import ProviderError
from jolt_agent.providers.board_info import collect_board, hardware_identity_fields
from jolt_agent.sysio import list_dir, read_text_file
from jolt_agent.sysio import run_command as _run_command

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

PROVIDER_NAME = "spark"
FAMILY_DGX_SPARK = "dgx-spark"

SUBPROCESS_TIMEOUT = 2.0  # every nvidia-smi/exec call budget
GPU_CACHE_TTL = 1.0  # seconds the nvidia-smi result stays valid
CPU_CACHE_TTL = 1.0  # seconds the /proc/stat delta sample stays valid
CPU_SAMPLE_INTERVAL = 0.25  # gap between the two /proc/stat samples

DGX_RELEASE_PATH = "/etc/dgx-release"
DMI_PRODUCT_NAME_PATH = "/sys/devices/virtual/dmi/id/product_name"
MEM_SLEEP_PATH = "/sys/power/mem_sleep"
THERMAL_CLASS_DIR = "/sys/class/thermal"
HWMON_CLASS_DIR = "/sys/class/hwmon"
CPU_SYSFS_DIR = "/sys/devices/system/cpu"
PROC_STAT = "/proc/stat"
PROC_MEMINFO = "/proc/meminfo"
PROC_UPTIME = "/proc/uptime"
PROC_MOUNTS = "/proc/mounts"

# hwmon file vocabularies: ``temp<N>_label`` names a labeled
# temperature channel (jetson_stats reads exactly these — "Composite",
# "Sensor 1", … on Thor), ``pwm<N>`` is the raw 0-255 fan PWM duty.
_HWMON_TEMP_LABEL_RE = re.compile(r"^temp(\d+)_label$")
_HWMON_FAN_INPUT_RE = re.compile(r"^fan(\d+)_input$")
_HWMON_PWM_RE = re.compile(r"^pwm(\d+)$")
# Thermal-zone trip point: ``trip_point_<n>_temp`` (millidegC) paired with
# ``trip_point_<n>_type`` ("passive"/"hot"/"critical", …).
_THERMAL_TRIP_TEMP_RE = re.compile(r"^trip_point_(\d+)_temp$")
# hwmon pwm duty is raw 0-255; percent keeps one decimal.
_PWM_FULL_SCALE = 255.0

# DGX Spark ACPI fan range (FAN0.FMIN / FAN0.FMAX in the board DSDT —
# 0x03CF / 0x10FE; FAN1._FSL delegates to FAN0.WFCF, so both tach channels
# share the same range). The EC owns the curve and exposes no PWM; ACPI
# ``_FSL`` maps its 0-100 % fine-grain control linearly across this range.
SPARK_FAN_MIN_RPM = 975
SPARK_FAN_MAX_RPM = 4350

# Query order == parse order in parse_nvidia_smi_row. Deliberately NO memory
# field: GB10 reports Memory-Usage "Not Supported" (unified memory).
# ``nvidia-smi`` stays PATH-resolved here intentionally: this telemetry probe
# is unprivileged and the binary location varies across images; control.py
# uses the absolute path only where the sudoers rule is path-exact.
GPU_QUERY_FIELDS = (
    "name,utilization.gpu,temperature.gpu,power.draw,clocks.sm,clocks.max.sm,clocks.mem"
)
GPU_QUERY_COMMAND: list[str] = [
    "nvidia-smi",
    f"--query-gpu={GPU_QUERY_FIELDS}",
    "--format=csv,noheader,nounits",
]

# gpu_clock probe: the smi advert. The offer gate stays ``clocks.max.sm``
# (a successful answer proves the nvidia-smi binary exists); the mode default
# is the driver's application clock — ``clocks.applications.graphics``, the
# clock GB10 runs absent a lock — falling back to ``clocks.max.sm`` when that
# query answers ``[N/A]`` (silent: the reset path is ``-rgc`` regardless).
# The presets are the curated family table in gpu_clock, never a probed list.
GPU_CLOCK_QUERY_COMMAND: list[str] = [
    "nvidia-smi",
    "--query-gpu=clocks.max.sm",
    "--format=csv,noheader,nounits",
]
GPU_APP_CLOCK_QUERY_COMMAND: list[str] = [
    "nvidia-smi",
    "--query-gpu=clocks.applications.graphics",
    "--format=csv,noheader,nounits",
]

# Throttle telemetry: the -q PERFORMANCE text block carries the active
# Clocks Event Reasons AND their cumulative counters (µs — diffable
# between polls for "throttling now" detection). GB10 exposes no devfreq
# alternative; this is the only reason-level source (research task wiki
# dgx-spark-telemetry §4b).
GPU_PERF_QUERY_COMMAND: list[str] = ["nvidia-smi", "-q", "-d", "PERFORMANCE"]

# GB10 ACPI thermal zones: `type` is always `acpitz` — the real names live
# in the DSDT and index order is fixed on this board (measured mapping,
# research repo gist §6 / dgx-spark-telemetry §3.1). Index → name; unknown
# indices fall back to ``acpitz<N>``.
ACPI_ZONE_NAMES: dict[str, str] = {
    "thermal_zone0": "TSOC",  # SoC; firmware clamps display ~97-98 C
    "thermal_zone1": "TS0E",  # E-core cluster 0
    "thermal_zone2": "TS0P",  # P-core cluster 0
    "thermal_zone3": "TS1E",  # E-core cluster 1
    "thermal_zone4": "TS1P",  # P-core cluster 1
    "thermal_zone5": "TGPU",  # the GPU sensor — best failure predictor
    "thermal_zone6": "TUNC",  # UNC / fabric
}
# Fallback suffix when a zone index sits outside the table.
ACPI_ZONE_FALLBACK = "acpitz{}"

# --------------------------------------------------------------------------
# IO seams (dependency inversion — defaults hit the real system, tests inject)
# --------------------------------------------------------------------------

FileReader = Callable[[str], Awaitable[str | None]]
DirLister = Callable[[str], Awaitable[list[str] | None]]
CommandRunner = Callable[[Sequence[str]], Awaitable[str | None]]
DiskProbe = Callable[[str], Awaitable[tuple[int, int] | None]]
Clock = Callable[[], float]


async def statvfs_usage(mount_point: str) -> tuple[int, int] | None:
    """``(total_bytes, used_bytes)`` for a mountpoint via ``os.statvfs``."""

    def _probe() -> tuple[int, int] | None:
        try:
            info = os.statvfs(mount_point)
        except OSError:
            return None
        return info.f_blocks * info.f_frsize, (info.f_blocks - info.f_bfree) * info.f_frsize

    return await asyncio.to_thread(_probe)


# Locale pin keeps nvidia-smi's numeric output stable across device locales.
_SPARK_COMMAND_ENV = {"LC_ALL": "C", "LANG": "C"}


async def run_command(command: Sequence[str], timeout: float = SUBPROCESS_TIMEOUT) -> str | None:
    """Spark command seam: shared runner pinned to the 2 s smi budget."""
    return await _run_command(command, timeout=timeout, env=_SPARK_COMMAND_ENV)


# --------------------------------------------------------------------------
# Pure parsers (unit-tested against synthesized fixtures)
# --------------------------------------------------------------------------


def parse_proc_stat(text: str) -> dict[str, list[int]]:
    """``/proc/stat`` → ``{"total": [8 jiffy fields], "cpu0": [...], ...}``.

    Field order: user, nice, system, idle, iowait, irq, softirq, steal.
    """
    result: dict[str, list[int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("cpu"):
            continue
        key = "total" if parts[0] == "cpu" else parts[0]
        values: list[int] = []
        for token in parts[1:]:
            try:
                values.append(int(token))
            except ValueError:
                break
        if len(values) < 4:  # need at least user..idle
            continue
        result[key] = (values + [0] * 8)[:8]
    return result


def cpu_percent_from_deltas(prev: Sequence[int], cur: Sequence[int]) -> dict[str, float]:
    """Percent split between two ``/proc/stat`` jiffy samples.

    ``idle`` includes iowait; ``system`` absorbs irq/softirq/steal. An
    all-zero delta yields zeros — an all-zero sample is never 100 % (the
    pgodlews lesson).
    """
    total_delta = sum(cur) - sum(prev)
    if total_delta <= 0:
        return {"user": 0.0, "system": 0.0, "idle": 0.0}
    user_delta = (cur[0] - prev[0]) + (cur[1] - prev[1])
    idle_delta = (cur[3] - prev[3]) + (cur[4] - prev[4])
    system_delta = total_delta - user_delta - idle_delta
    return {
        "user": round(100.0 * user_delta / total_delta, 2),
        "system": round(100.0 * system_delta / total_delta, 2),
        "idle": round(100.0 * idle_delta / total_delta, 2),
    }


def parse_uptime_seconds(text: str) -> float | None:
    """First field of ``/proc/uptime`` — seconds since boot."""
    tokens = text.split()
    if not tokens:
        return None
    try:
        return float(tokens[0])
    except ValueError:
        return None


def parse_mounts(text: str) -> list[tuple[str, str]]:
    """Real block-device mounts ``[(device, mountpoint)]`` from ``/proc/mounts``.

    Pseudo filesystems and loop devices are skipped (jtop-style disk view);
    the ESP (``/boot/efi`` — a vfat slice of the root device, noise in the
    disk series) is skipped too; mountpoints are deduplicated, first
    occurrence wins.
    """
    mounts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        device, mountpoint = parts[0], parts[1].replace("\\040", " ")
        if not device.startswith("/dev/") or device.startswith("/dev/loop"):
            continue
        if mountpoint == "/boot/efi":
            continue
        if mountpoint in seen:
            continue
        seen.add(mountpoint)
        mounts.append((device, mountpoint))
    return mounts


def dedupe_mounts_by_device(mounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per device: prefer ``/``, else the longest real mountpoint.

    Bind mounts (``/etc/hostname``, ``/etc/hosts``, …) share the device with
    the real root filesystem and must not duplicate the disk-usage series.
    Order of first appearance is preserved.
    """
    best: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for mount in mounts:
        device = str(mount.get("device") or "")
        current = best.get(device)
        if current is None:
            best[device] = mount
            order.append(device)
        elif _prefers(mount, current):
            best[device] = mount
    return [best[device] for device in order]


def _prefers(candidate: dict[str, Any], current: dict[str, Any]) -> bool:
    """True when ``candidate`` is the better representative of its device."""
    candidate_mount = str(candidate.get("mount") or "")
    current_mount = str(current.get("mount") or "")
    if candidate_mount == "/":
        return current_mount != "/"
    if current_mount == "/":
        return False
    return len(candidate_mount) > len(current_mount)


def parse_dgx_release(text: str) -> dict[str, str]:
    """``/etc/dgx-release`` shell-style ``KEY="VALUE"`` lines → dict."""
    result: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key.strip()] = value
    return result


def parse_mem_sleep_current(text: str) -> str | None:
    """Diagnostic/test helper: the bracketed ``mem_sleep`` token.

    Production suspend gating uses :func:`parse_mem_sleep_states`.
    """
    for token in text.split():
        if len(token) >= 2 and token.startswith("[") and token.endswith("]"):
            return token[1:-1]
    return None


def fan_rpm_to_percent(rpm: float) -> float:
    """Normalize a DGX Spark tach RPM onto the ACPI fine-grain 0-100 % scale.

    Clamped to the hardware range [SPARK_FAN_MIN_RPM, SPARK_FAN_MAX_RPM] and
    rounded to one decimal to match the hwmon PWM duty conversion.
    """
    if rpm <= SPARK_FAN_MIN_RPM:
        return 0.0
    if rpm >= SPARK_FAN_MAX_RPM:
        return 100.0
    span = SPARK_FAN_MAX_RPM - SPARK_FAN_MIN_RPM
    return round((rpm - SPARK_FAN_MIN_RPM) * 100.0 / span, 1)


def parse_thermal_temp(text: str | None) -> float | None:
    """Millidegree sysfs value → °C.

    None for missing/unreadable/offline zone reads (the "online guard":
    such zones are dropped, never frozen —  bullet 4).
    """
    if text is None:
        return None
    try:
        value = int(text.strip())
        result = value / 1000.0
    except (OverflowError, TypeError, ValueError):
        return None
    if value < 0 or not math.isfinite(result):
        return None
    return result


def _smi_number(value: str | None) -> float | None:
    """One nvidia-smi csv field → float; ``[N/A]``/``[Not Supported]`` → None.

    Locale-defensive: some locales render ``3.5`` as ``3,5``; normalize the
    decimal separator before parsing.
    """
    if value is None:
        return None
    token = value.strip()
    if not token or token.startswith("["):
        return None
    try:
        return float(token.replace(",", ".") if "," in token else token)
    except ValueError:
        return None


def _smi_int(value: str | None) -> int | None:
    number = _smi_number(value)
    return None if number is None else int(number)


def parse_performance_block(text: str) -> dict[str, Any] | None:
    """Parse ``nvidia-smi -q -d PERFORMANCE`` for throttle telemetry.

    Returns ``{"throttle_active": [reason, …], "throttle_counters_us": {reason: µs}}``
    or ``None`` on any structural surprise (missing GPU section, no
    Clocks-Event block — the caller then serves no throttle keys). The
    active list carries only reasons whose flag reads ``Active``; the
    counters are cumulative µs since driver load, diffable between polls.
    """
    gpu_start = text.find("GPU 0000")
    if gpu_start == -1:
        gpu_start = 0
    block = text[gpu_start:]
    reasons_start = block.find("Clocks Event Reasons")
    if reasons_start == -1:
        return None
    # The reasons block runs until the Counters sub-heading (or the next
    # top-level section, whichever appears first).
    counters_idx = block.find("Clocks Event Reasons Counters", reasons_start)
    section_end = counters_idx if counters_idx != -1 else len(block)
    active: list[str] = []
    for line in block[reasons_start:section_end].splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        if value.strip() == "Active":
            reason = key.strip().lower().replace(" ", "_").removesuffix("._")
            active.append(re.sub(r"[^a-z0-9_]", "", reason))
    counters: dict[str, int] = {}
    if counters_idx != -1:
        # Counters run until the next blank-line-delimited section header
        # (a line without indentation-colon shape ends the block).
        for line in block[counters_idx + len("Clocks Event Reasons Counters") :].splitlines():
            if ":" not in line or line.startswith("    ") is False:
                if counters:
                    break
                continue
            key, _, value = line.partition(":")
            raw = value.strip().removesuffix(" us").strip()
            if not raw.isdigit():
                if counters:
                    break
                continue
            key_norm = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
            counters[key_norm] = int(raw)
    if not active and not counters:
        return None
    return {"throttle_active": active, "throttle_counters_us": counters}


def parse_nvidia_smi_row(text: str) -> dict[str, Any] | None:
    """Parse ``--query-gpu`` csv output (first GPU) into the ``gpu`` section.

    Field order must match :data:`GPU_QUERY_FIELDS`. Memory is deliberately
    absent: on GB10 ``Memory-Usage`` is "Not Supported" by design (unified
    memory — never read mem from NVML,  fallback B).
    """
    line = next((candidate.strip() for candidate in text.splitlines() if candidate.strip()), "")
    if not line:
        return None
    parts = [part.strip() for part in line.split(",")]
    if len(parts) < 7:
        return None
    return {
        "name": parts[0] or None,
        "load": _smi_int(parts[1]),
        "temperature_c": _smi_int(parts[2]),
        "power_w": _smi_number(parts[3]),
        "clocks": {
            "sm": _smi_int(parts[4]),
            "sm_max": _smi_int(parts[5]),
            "mem": _smi_int(parts[6]),
        },
    }


# --------------------------------------------------------------------------
# Provider
# --------------------------------------------------------------------------


class SparkProvider:
    """DGX Spark / GB10 provider satisfying the ``Provider`` protocol.

    All IO goes through injectable seams (real defaults above); every
    subprocess runs via ``asyncio.create_subprocess_exec`` with a 2 s budget.
    A missing ``nvidia-smi`` degrades the ``gpu`` section to an error while
    cpu/memory/temperature keep serving.
    """

    def __init__(
        self,
        *,
        file_reader: FileReader | None = None,
        dir_lister: DirLister | None = None,
        command_runner: CommandRunner | None = None,
        monotonic: Clock | None = None,
        sample_interval: float = CPU_SAMPLE_INTERVAL,
        disk_probe: DiskProbe | None = None,
    ) -> None:
        self._read_file: FileReader = file_reader or read_text_file
        self._list_dir: DirLister = dir_lister or list_dir
        self._run_command: CommandRunner = command_runner or run_command
        self._monotonic: Clock = monotonic or time.monotonic
        self._sample_interval = sample_interval
        self._disk_probe: DiskProbe = disk_probe or statvfs_usage
        self._gpu_cache: tuple[float, dict[str, Any] | None] | None = None
        self._cpu_cache: tuple[float, dict[str, Any]] | None = None
        # Boot time is a constant epoch for one boot; deriving it from a
        # rounded /proc/uptime on every frame makes the field drift near
        # second boundaries and defeats snapshot equality.
        self._boot_time: str | None = None
        self._boot_epoch: float | None = None
        self._last_uptime: float | None = None
        self._gpu_lock = asyncio.Lock()
        self._cpu_lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    # -- protocol surface --------------------------------------------------

    async def identity(self) -> dict[str, Any] | None:
        """DGX-style board identity when this host is a DGX Spark, else None.

        ``Module``/``P-Number`` stay empty: jtop is unavailable on DGX OS and
        an empty ``Module`` is never an error (rule 2) — the
        resolver's own fallback-B chain fills the display fields.
        """
        family = await self.detect_family()
        if family is None:
            return None
        release = await self._read_dgx_release()
        gpu = await self._gpu_info()
        gpu_name = str((gpu or {}).get("name") or "")
        # Human-readable product name: the release file's DGX_PRETTY_NAME
        # ("NVIDIA DGX Spark") beats the raw DMI token
        # ("NVIDIA_DGX_Spark") for every user-facing surface.
        pretty = (release.get("DGX_PRETTY_NAME") or "").strip()
        dmi = await self._read_file(DMI_PRODUCT_NAME_PATH)
        if not pretty and dmi:
            pretty = re.sub(r"[_-]+", " ", dmi).strip()
        hardware: dict[str, Any] = {
            "Module": "",
            "Model": pretty or dmi,
            "P-Number": "",
            "Serial Number": release.get("DGX_SERIAL_NUMBER"),
            "SoC": "GB10" if "GB10" in gpu_name else None,
            "L4T": None,
            "Jetpack": None,
        }
        return {"family": FAMILY_DGX_SPARK, "hardware": hardware}

    async def capabilities(self) -> dict[str, Any]:
        """Control surface + family for matrix gating.

        ``power``/``drop_caches`` always (polkit / sudoers helper);
        ``fan`` only when hwmon fan sensors exist (read-only — EC owns the
        curve); ``suspend`` only when the ``mem_sleep`` probe passes;
        ``gpu_clock`` only when the ``clocks.max.sm`` probe answers (the
        smi ceiling mechanism).
        """
        family = await self.detect_family()
        controls = ["power", "drop_caches"]
        if await self._read_fan_rpms():
            controls.append("fan")
        if await self._mem_sleep_states():
            controls.append("suspend")
        gpu_clock = await self._gpu_clock_capability()
        if gpu_clock is not None:
            controls.append("gpu_clock")
        caps: dict[str, Any] = {
            "providers": [self.name],
            "controls": controls,
            "nvpmodel_models": [],
            "family": family,
        }
        if gpu_clock is not None:
            caps["gpu_clock"] = gpu_clock
        return caps

    async def _gpu_clock_capability(self) -> dict[str, Any] | None:
        """The smi-side ``gpu_clock`` capability; ``None`` when the probe fails.

        ``clocks.max.sm`` parses to an integer MHz or the mechanism is not
        offered — a missing binary, ``[N/A]``, or an unparsable answer all
        degrade to "no ceiling control", never a fabricated ladder. The mode
        default is the application clock (the driver's own default, what
        ``-rgc`` restores); when that query answers ``[N/A]`` the hardware
        max stands in silently.
        """
        max_mhz = _smi_int(await self._run_command(GPU_CLOCK_QUERY_COMMAND))
        if max_mhz is None:
            return None
        app_mhz = _smi_int(await self._run_command(GPU_APP_CLOCK_QUERY_COMMAND))
        return {
            "presets_mhz": sorted(FAMILY_GPU_CLOCK_PRESETS_MHZ[FAMILY_DGX_SPARK]),
            "default_mhz": app_mhz if app_mhz is not None else max_mhz,
            "mechanism": MECHANISM_SMI,
        }

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        """Fill the requested sections; unfillable ones are omitted.

        A per-section failure raises :class:`ProviderError` so the registry
        records an ``errors`` entry while every other section stays intact
        (the registry calls this once per section).
        """
        collectors: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
            "stats": self._collect_stats,
            "cpu": self._collect_cpu,
            "gpu": self._collect_gpu,
            "memory": self._collect_memory,
            "temperature": self._collect_temperature,
            "power": self._collect_power,
            "fan": self._collect_fan,
            "disk": self._collect_disk,
            "board": self._collect_board,
        }
        result: dict[str, Any] = {}
        for section in sections:
            collector = collectors.get(section)
            if collector is None:
                continue  # engines / unknown names: no DGX OS source → null
            result[section] = await collector()
        return result

    # -- family / identity helpers -----------------------------------------

    async def detect_family(self) -> str | None:
        """``"dgx-spark"`` when any identity signal fires, else None.

        Signals (fallback B): ``/etc/dgx-release`` carrying
        ``DGX_NAME``, a DMI ``product_name`` containing DGX/GB10, or an
        ``nvidia-smi`` GPU name containing ``GB10``.
        """
        release = await self._read_dgx_release()
        if release.get("DGX_NAME"):
            return FAMILY_DGX_SPARK
        product = await self._read_file(DMI_PRODUCT_NAME_PATH)
        if product and ("dgx" in product.lower() or "gb10" in product.lower()):
            return FAMILY_DGX_SPARK
        gpu = await self._gpu_info()
        if "GB10" in str((gpu or {}).get("name") or ""):
            return FAMILY_DGX_SPARK
        return None

    async def _read_dgx_release(self) -> dict[str, str]:
        text = await self._read_file(DGX_RELEASE_PATH)
        if text is None:
            return {}
        return parse_dgx_release(text)

    async def _mem_sleep_states(self) -> list[str]:
        text = await self._read_file(MEM_SLEEP_PATH)
        if text is None:
            return []
        return parse_mem_sleep_states(text)

    # -- gpu (nvidia-smi, cached 1 s) --------------------------------------

    async def _gpu_info(self) -> dict[str, Any] | None:
        """nvidia-smi GPU info, cached for :data:`GPU_CACHE_TTL` seconds.

        Negative results (missing binary, parse failure) are cached too, so
        one poll cycle never thrashes the subprocess. Concurrent callers are
        single-flighted through ``_gpu_lock``: the first refresh runs the
        two subprocess probes while the rest reuse its cache entry.
        """
        now = self._monotonic()
        if self._gpu_cache is not None and now - self._gpu_cache[0] < GPU_CACHE_TTL:
            return self._gpu_cache[1]
        async with self._gpu_lock:
            now = self._monotonic()
            if self._gpu_cache is not None and now - self._gpu_cache[0] < GPU_CACHE_TTL:
                return self._gpu_cache[1]
            info = await self._query_gpu()
            self._gpu_cache = (self._monotonic(), info)
            return info

    async def _query_gpu(self) -> dict[str, Any] | None:
        output = await self._run_command(GPU_QUERY_COMMAND)
        if output is None:
            return None
        info = parse_nvidia_smi_row(output)
        if info is None:
            return None
        # Throttle telemetry rides the same cache entry: one -q PERFORMANCE
        # probe per TTL, keys absent (not None) when the block is
        # unreadable so consumers distinguish "no data" from "not throttling".
        perf_output = await self._run_command(GPU_PERF_QUERY_COMMAND)
        if perf_output is not None:
            perf = parse_performance_block(perf_output)
            if perf is not None:
                info["throttle_active"] = perf["throttle_active"]
                info["throttle_counters_us"] = perf["throttle_counters_us"]
        return info

    # -- section collectors --------------------------------------------------

    async def _collect_stats(self) -> dict[str, Any]:
        text = await self._read_file(PROC_UPTIME)
        uptime = parse_uptime_seconds(text) if text is not None else None
        if uptime is not None:
            # Recompute for the first sample, after a reboot (uptime went
            # backwards), or when wall-time minus uptime jumps (NTP/clock
            # step) so the cached boot epoch never stays frozen across a
            # clock adjustment.
            candidate = time.time() - uptime
            if (
                self._boot_time is None
                or self._last_uptime is None
                or self._boot_epoch is None
                or uptime < self._last_uptime
                or abs(candidate - self._boot_epoch) > 5.0
            ):
                boot = datetime.fromtimestamp(candidate, tz=timezone.utc)
                self._boot_time = boot.isoformat(timespec="seconds")
                self._boot_epoch = candidate
            self._last_uptime = uptime
        return {
            "state": "running",
            "uptime_s": None if uptime is None else round(uptime, 1),
            "boot_time": self._boot_time if uptime is not None else None,
        }

    async def _collect_cpu(self) -> dict[str, Any]:
        """CPU utilization, memoized for :data:`CPU_CACHE_TTL` seconds.

        The 0.25 s ``/proc/stat`` delta is shared by every section/client
        snapshot in the poll window instead of sleeping once per request;
        concurrent callers are single-flighted through ``_cpu_lock``.
        """
        now = self._monotonic()
        if self._cpu_cache is not None and now - self._cpu_cache[0] < CPU_CACHE_TTL:
            return self._cpu_cache[1]
        async with self._cpu_lock:
            now = self._monotonic()
            if self._cpu_cache is not None and now - self._cpu_cache[0] < CPU_CACHE_TTL:
                return self._cpu_cache[1]
            result = await self._sample_cpu()
            self._cpu_cache = (self._monotonic(), result)
            return result

    async def _sample_cpu(self) -> dict[str, Any]:
        """One fresh ``/proc/stat`` delta sample."""
        first_text = await self._read_file(PROC_STAT)
        if self._sample_interval > 0.0:
            await asyncio.sleep(self._sample_interval)
        second_text = await self._read_file(PROC_STAT)
        if first_text is None or second_text is None:
            raise ProviderError("/proc/stat unavailable", code="cpu_unavailable")
        previous = parse_proc_stat(first_text)
        current = parse_proc_stat(second_text)
        if "total" not in current:
            raise ProviderError("/proc/stat unreadable", code="cpu_unavailable")
        result: dict[str, Any] = {
            "total": cpu_percent_from_deltas(previous.get("total", [0] * 8), current["total"])
        }
        for key, values in current.items():
            if key == "total":
                continue
            result[f"cpu_{key.removeprefix('cpu')}"] = cpu_percent_from_deltas(
                previous.get(key, [0] * 8), values
            )
        await self._attach_governors(result)
        return result

    async def _attach_governors(self, result: dict[str, Any]) -> None:
        """Per-core ``governor`` + ``freq`` from sysfs; first core on ``total``.

        Same source jtop itself reads (``scaling_governor``); the frequency
        rides ``scaling_cur_freq`` shaped as jtop's ``freq.cur`` (kHz — the
        entity contract, ``sensor._core_frequencies``), which feeds the
        single ``cpu_frequency`` sensor (the card's CPU-clock row reads
        that entity; the legacy governor-attribute fallback remains for old
        integrations). An absent/unreadable file leaves the key out — never
        fabricated.
        """
        governor: str | None = None
        for key, record in result.items():
            if key == "total" or not isinstance(record, dict):
                continue
            index = key.removeprefix("cpu_")
            text = await self._read_file(f"{CPU_SYSFS_DIR}/cpu{index}/cpufreq/scaling_governor")
            if text:
                record["governor"] = text
                if governor is None:
                    governor = text
            cur = await self._read_file(f"{CPU_SYSFS_DIR}/cpu{index}/cpufreq/scaling_cur_freq")
            if cur is not None:
                with contextlib.suppress(ValueError):
                    record["freq"] = {"cur": int(cur.strip())}
        if governor is not None:
            result["total"]["governor"] = governor

    async def _collect_gpu(self) -> dict[str, Any]:
        gpu = await self._gpu_info()
        if gpu is None:
            # Missing nvidia-smi / unparsable output: gpu section null + error
            # entry, every other section unaffected.
            raise ProviderError(
                "nvidia-smi unavailable — GPU telemetry not readable", code="gpu_unavailable"
            )
        return gpu

    async def _collect_memory(self) -> dict[str, Any]:
        text = await self._read_file(PROC_MEMINFO)
        if text is None:
            raise ProviderError("/proc/meminfo unavailable", code="memory_unavailable")
        info = parse_meminfo(text)
        total_kib = info.get("MemTotal") or 0
        if total_kib <= 0:
            raise ProviderError("/proc/meminfo lacks MemTotal", code="memory_unavailable")
        available_kib = info.get("MemAvailable")
        if available_kib is None:
            available_kib = info.get("MemFree") or 0
        used_kib = total_kib - available_kib
        swap_total = info.get("SwapTotal") or 0
        swap_free = info.get("SwapFree") or 0
        swap_used = max(swap_total - swap_free, 0)
        return {
            "total_mib": round(total_kib / 1024.0, 1),
            "used_mib": round(used_kib / 1024.0, 1),
            "used_percent": round(100.0 * used_kib / total_kib, 1),
            "swap_total_mib": round(swap_total / 1024.0, 1),
            "swap_used_mib": round(swap_used / 1024.0, 1),
            "swap_used_percent": round(100.0 * swap_used / swap_total, 1)
            if swap_total > 0
            else 0.0,
        }

    async def _collect_temperature(self) -> dict[str, Any]:
        zones: list[dict[str, Any]] = []
        entries = await self._list_dir(THERMAL_CLASS_DIR) or []
        for entry in sorted(entries):
            if not entry.startswith("thermal_zone"):
                continue
            zone_dir = f"{THERMAL_CLASS_DIR}/{entry}"
            temp_c = parse_thermal_temp(await self._read_file(f"{zone_dir}/temp"))
            if temp_c is None:
                continue  # online guard: offline/unreadable zones are dropped
            zone_type = (await self._read_file(f"{zone_dir}/type") or "").strip()
            # GB10: every zone types `acpitz` — name from the measured
            # index table, falling back to type+index. Non-GB10 boards
            # (distinct types) keep their type verbatim.
            if zone_type == "acpitz":
                name = ACPI_ZONE_NAMES.get(
                    entry, ACPI_ZONE_FALLBACK.format(entry.removeprefix("thermal_zone"))
                )
            else:
                name = zone_type or entry
            zone_payload: dict[str, Any] = {"name": name, "temp_c": temp_c}
            max_temp_c, crit_temp_c = await self._thermal_trip_limits(zone_dir)
            if max_temp_c is not None:
                zone_payload["max_temp_c"] = max_temp_c
            if crit_temp_c is not None:
                zone_payload["crit_temp_c"] = crit_temp_c
            zones.append(zone_payload)
        # hwmon labeled sensors ("Composite", "Sensor 1", … — the very names
        # jtop shows on Thor); first name wins on collision.
        seen_names = {zone["name"] for zone in zones}
        for sensor in await self._read_hwmon_temperatures():
            name = str(sensor["name"])
            if name in seen_names:
                continue
            seen_names.add(name)
            zones.append(sensor)
        gpu = await self._gpu_info()
        gpu_temperature = (gpu or {}).get("temperature_c")
        if gpu_temperature is not None and "GPU" not in seen_names:
            zones.append({"name": "GPU", "temp_c": gpu_temperature})
        return {"zones": zones}

    async def _thermal_trip_limits(self, zone_dir: str) -> tuple[float | None, float | None]:
        """``(lowest positive trip °C, critical trip °C)`` for one zone dir.

        Reads the kernel ``trip_point_<n>_temp`` / ``trip_point_<n>_type``
        pairs (millidegC) from the zone directory. Missing/unreadable/
        non-positive trip files drop out — no trip data yields no limits,
        never a fabricated ceiling; a missing ``_type`` leaves the threshold
        counted but no critical classification.
        """
        lowest: float | None = None
        critical: float | None = None
        for entry in sorted(await self._list_dir(zone_dir) or []):
            match = _THERMAL_TRIP_TEMP_RE.match(entry)
            if match is None:
                continue
            threshold = parse_thermal_temp(await self._read_file(f"{zone_dir}/{entry}"))
            if threshold is None or threshold <= 0:
                continue
            if lowest is None or threshold < lowest:
                lowest = threshold
            trip_type = await self._read_file(f"{zone_dir}/trip_point_{match.group(1)}_type")
            if (
                trip_type is not None
                and trip_type.strip().lower() == "critical"
                and (critical is None or threshold < critical)
            ):
                critical = threshold
        return lowest, critical

    async def _read_hwmon_temperatures(self) -> list[dict[str, Any]]:
        """hwmon ``temp<N>_label`` + ``temp<N>_input`` pairs, verbatim names.

        This is exactly the source jetson_stats merges into its temperature
        view (``jtop/core/temperature.py``); offline/unreadable channels are
        dropped, never frozen.
        """
        sensors: list[dict[str, Any]] = []
        for hwmon in sorted(await self._list_dir(HWMON_CLASS_DIR) or []):
            hwmon_dir = f"{HWMON_CLASS_DIR}/{hwmon}"
            for sensor in sorted(await self._list_dir(hwmon_dir) or []):
                match = _HWMON_TEMP_LABEL_RE.match(sensor)
                if match is None:
                    continue
                label = await self._read_file(f"{hwmon_dir}/{sensor}")
                if not label:
                    continue
                temp_c = parse_thermal_temp(
                    await self._read_file(f"{hwmon_dir}/temp{match.group(1)}_input")
                )
                if temp_c is None:
                    continue
                sensors.append({"name": label, "temp_c": temp_c})
        return sensors

    async def _collect_power(self) -> dict[str, Any]:
        # nvidia-smi power.draw is the only stock power source on GB10 (SPBM
        # needs a third-party kmod — out of scope). Absent → null, no error.
        # Canonical shape: GB10 exposes no per-rail telemetry.
        gpu = await self._gpu_info()
        return {"total_w": (gpu or {}).get("power_w"), "rails": {}}

    async def _collect_fan(self) -> dict[str, Any]:
        channels = await self._read_fan_channels()
        rpms = [rpm for rpm, _ in channels]
        pwm = [duty for _, duty in channels]
        if not any(duty is not None for duty in pwm) and any(rpm is not None for rpm in rpms):
            # Stock DGX OS: no hwmon PWM duty — synthesize the equivalent
            # percent on the ACPI fine-grain 0-100 % scale for parity with
            # the Jetson providers (frontend reads pwm_percent, falls back
            # to RPM only when absent). Null holes keep channel alignment.
            pwm = [None if rpm is None else fan_rpm_to_percent(rpm) for rpm in rpms]
        return {"rpm": rpms, "pwm": pwm}

    async def _collect_disk(self) -> dict[str, Any]:
        text = await self._read_file(PROC_MOUNTS)
        if text is None:
            raise ProviderError("/proc/mounts unavailable", code="disk_unavailable")
        mounts: list[dict[str, Any]] = []
        for device, mountpoint in parse_mounts(text):
            usage = await self._disk_probe(mountpoint)
            if usage is None or usage[0] <= 0:
                continue
            total_bytes, used_bytes = usage
            mounts.append(
                {
                    "device": device,
                    "mount": mountpoint,
                    "total_bytes": total_bytes,
                    "used_bytes": used_bytes,
                    "used_percent": round(100.0 * used_bytes / total_bytes, 1),
                }
            )
        return {"mounts": dedupe_mounts_by_device(mounts)}

    async def _collect_board(self) -> dict[str, Any]:
        """Canonical board section: identity hardware + the stdlib layer."""
        identity = await self.identity()
        hardware = (identity or {}).get("hardware")
        layer = hardware_identity_fields(hardware if isinstance(hardware, dict) else {})
        return await asyncio.to_thread(collect_board, layer)

    async def _read_fan_rpms(self) -> list[int]:
        """hwmon tach readings — read-only (EC owns the curve)."""
        return [rpm for rpm, _ in await self._read_fan_channels() if rpm is not None]

    async def _read_fan_channels(self) -> list[tuple[int | None, float | None]]:
        """Per-channel ``(rpm, pwm_percent)`` pairs keyed by hwmon + channel.

        Linux hwmon pairs ``fan<N>_input`` with ``pwm<N>`` inside the SAME
        hwmon directory; separate hwmon dirs are independent chips/fans and
        must never be paired by list position. A dir exposing no
        ``fan<N>_input`` falls back to the jtop-style ``rpm`` file
        (jetson_stats ``get_all_rpm_system`` — the Thor devkit's pwm_tach
        exposes exactly that) as channel 1, so one dir never double-counts.
        Each channel keeps its slot with ``None`` on a missing side, keeping
        the wire lists index-aligned across mixed hwmon layouts.
        """
        channels: list[tuple[int | None, float | None]] = []
        for hwmon in sorted(await self._list_dir(HWMON_CLASS_DIR) or []):
            hwmon_dir = f"{HWMON_CLASS_DIR}/{hwmon}"
            sensors = await self._list_dir(hwmon_dir) or []
            rpms: dict[str, int] = {}
            for sensor in sorted(sensors):
                tach_match = _HWMON_FAN_INPUT_RE.match(sensor)
                if tach_match is None:
                    continue
                value = _smi_number(await self._read_file(f"{hwmon_dir}/{sensor}"))
                if value is None or value < 0:
                    continue  # offline/absent fan sensor — dropped
                rpms[tach_match.group(1)] = int(value)
            if not rpms and "rpm" in sensors:
                value = _smi_number(await self._read_file(f"{hwmon_dir}/rpm"))
                if value is not None and value >= 0:
                    rpms["1"] = int(value)
            duties: dict[str, float] = {}
            for sensor in sorted(sensors):
                pwm_match = _HWMON_PWM_RE.match(sensor)
                if pwm_match is None:
                    continue
                value = _smi_number(await self._read_file(f"{hwmon_dir}/{sensor}"))
                if value is None or value < 0:
                    continue
                duties[pwm_match.group(1)] = round(
                    min(value, _PWM_FULL_SCALE) / _PWM_FULL_SCALE * 100.0, 1
                )
            for channel in sorted(rpms.keys() | duties.keys(), key=_channel_sort_key):
                channels.append((rpms.get(channel), duties.get(channel)))
        return channels


def _channel_sort_key(channel: str) -> tuple[int, str]:
    """Numeric channel order (``pwm2`` before ``pwm10``); named keys last."""
    if channel.isdigit():
        return (int(channel), "")
    return (1_000_000, channel)


__all__ = [
    "FAMILY_DGX_SPARK",
    "GPU_CLOCK_QUERY_COMMAND",
    "GPU_QUERY_COMMAND",
    "GPU_QUERY_FIELDS",
    "PROVIDER_NAME",
    "SPARK_FAN_MAX_RPM",
    "SPARK_FAN_MIN_RPM",
    "SparkProvider",
    "cpu_percent_from_deltas",
    "dedupe_mounts_by_device",
    "fan_rpm_to_percent",
    "parse_dgx_release",
    "parse_mem_sleep_states",
    "parse_mounts",
    "parse_nvidia_smi_row",
    "parse_proc_stat",
    "parse_thermal_temp",
    "parse_uptime_seconds",
    "run_command",
]
