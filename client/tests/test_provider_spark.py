# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""SparkProvider tests — self-contained fixtures synthesized from the
research examples (task wiki: dgx-release forum post, GB10 nvidia-smi "Not
Supported" thread, ACPI/hwmon fan research).

No DGX hardware in CI: every reading comes from injected fake seams (the
``test_identity.py`` pattern); real-device replacement points are marked
``TODO(hw)``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import pytest

from jolt_agent.providers import ProviderRegistry
from jolt_agent.providers.base import Provider, ProviderError
from jolt_agent.providers.spark_provider import (
    CPU_SYSFS_DIR,
    DGX_RELEASE_PATH,
    DMI_PRODUCT_NAME_PATH,
    GPU_QUERY_COMMAND,
    HWMON_CLASS_DIR,
    MEM_SLEEP_PATH,
    PROC_MEMINFO,
    PROC_MOUNTS,
    PROC_STAT,
    PROC_UPTIME,
    SPARK_FAN_MAX_RPM,
    SPARK_FAN_MIN_RPM,
    THERMAL_CLASS_DIR,
    CommandRunner,
    SparkProvider,
    _smi_number,
    cpu_percent_from_deltas,
    dedupe_mounts_by_device,
    fan_rpm_to_percent,
    parse_dgx_release,
    parse_mem_sleep_current,
    parse_mem_sleep_states,
    parse_meminfo,
    parse_mounts,
    parse_nvidia_smi_row,
    parse_performance_block,
    parse_proc_stat,
    parse_thermal_temp,
    parse_uptime_seconds,
    run_command,
)

FilesMap = Mapping[str, str | list[str]]
DirsMap = dict[str, list[str]]
DiskUsageMap = dict[str, tuple[int, int]]

# --------------------------------------------------------------------------
# Fixtures (synthesized — TODO(hw): replace with outputs recorded on a real
# DGX Spark / GB10 before release sign-off)
# --------------------------------------------------------------------------

# TODO(hw): record `nvidia-smi --query-gpu=... --format=csv,noheader,nounits`.
# Evidence so far (forums 350322 / k8s-device-plugin#1482): GPU names
# "NVIDIA GB10", 38C idle, 4W idle, Fan N/A, Memory-Usage "Not Supported".
NVIDIA_SMI_OUTPUT = "NVIDIA GB10, 37, 38, 4.00, 1155, 2400, 2670"
NVIDIA_SMI_UNSUPPORTED = "NVIDIA GB10, [N/A], [Not Supported], [N/A], [N/A], [N/A], [N/A]"

# TODO(hw): confirm verbatim on device (forum 383295 shape; serial snipped).
DGX_RELEASE_OUTPUT = """DGX_NAME="DGX Spark"
DGX_PRETTY_NAME="NVIDIA DGX Spark"
DGX_SWBUILD_DATE="2025-09-10-13-50-03"
DGX_SWBUILD_VERSION="7.2.3"
DGX_COMMIT_ID="833b4a7"
DGX_PLATFORM="DGX Server for KVM"
DGX_SERIAL_NUMBER="DGX-SPARK-FIXTURE-0001"

DGX_OTA_VERSION="7.6.0"
"""

# TODO(hw): confirm DMI product_name string on device (Q5b).
DMI_PRODUCT_NAME = "NVIDIA_DGX_Spark"  # real device token (underscored)

# TODO(hw): record real /proc/stat, /proc/meminfo, /proc/uptime, /proc/mounts.
PROC_STAT_SAMPLE_1 = """cpu  1000 50 300 8000 200 10 5 0
cpu0 500 25 150 4000 100 5 2 0
cpu1 500 25 150 4000 100 5 3 0
btime 1760000000
"""
PROC_STAT_SAMPLE_2 = """cpu  1100 55 350 8400 210 12 7 0
cpu0 550 27 175 4200 105 6 3 0
cpu1 550 28 175 4200 105 6 4 0
btime 1760000000
"""

MEMINFO_OUTPUT = """MemTotal:       131334928 kB
MemFree:          2048000 kB
MemAvailable:     98000000 kB
Buffers:             4096 kB
SwapTotal:         4194304 kB
SwapFree:          4194304 kB
"""

UPTIME_OUTPUT = "86400.52 345678.90"

MOUNTS_OUTPUT = """/dev/nvme0n1p2 / ext4 rw,relatime 0 0
/dev/nvme0n1p1 /boot/efi vfat rw,relatime 0 0
/dev/loop0 /snap/core24/1234 squashfs ro 0 0
proc /proc proc rw,nosuid,nodev 0 0
tmpfs /run tmpfs rw,nosuid 0 0
overlay /var/lib/docker overlay rw 0 0
"""

# TODO(hw): confirm thermal zone type strings + hwmon layout on device
# (ACPI NVDA8800 / community spark_hwmon kmod). hwmon0 carries the full
# QA-S1 vocabulary: fan1_input (rpm), pwm1 (duty), temp1_label+input (the
# jetson_stats "Composite"-style labeled sensors).
SPARK_FILES: FilesMap = {
    DGX_RELEASE_PATH: DGX_RELEASE_OUTPUT,
    DMI_PRODUCT_NAME_PATH: DMI_PRODUCT_NAME,
    PROC_STAT: [PROC_STAT_SAMPLE_1, PROC_STAT_SAMPLE_2],  # consumed in order
    PROC_MEMINFO: MEMINFO_OUTPUT,
    PROC_UPTIME: UPTIME_OUTPUT,
    PROC_MOUNTS: MOUNTS_OUTPUT,
    MEM_SLEEP_PATH: "[s2idle] deep",
    f"{THERMAL_CLASS_DIR}/thermal_zone0/type": "CPU",
    f"{THERMAL_CLASS_DIR}/thermal_zone0/temp": "45000",
    f"{HWMON_CLASS_DIR}/hwmon0/fan1_input": "6100",
    f"{HWMON_CLASS_DIR}/hwmon0/pwm1": "204",  # 204/255 -> 80.0 %
    f"{HWMON_CLASS_DIR}/hwmon0/temp1_label": "Composite",
    f"{HWMON_CLASS_DIR}/hwmon0/temp1_input": "44500",
    f"{CPU_SYSFS_DIR}/cpu0/cpufreq/scaling_governor": "schedutil",
    f"{CPU_SYSFS_DIR}/cpu1/cpufreq/scaling_governor": "schedutil",
    f"{CPU_SYSFS_DIR}/cpu0/cpufreq/scaling_cur_freq": "2808000",
    f"{CPU_SYSFS_DIR}/cpu1/cpufreq/scaling_cur_freq": "3900000",
}

SPARK_DIRS: DirsMap = {
    # thermal_zone1 deliberately has no readable temp -> online-guard drop
    THERMAL_CLASS_DIR: ["thermal_zone0", "thermal_zone1"],
    HWMON_CLASS_DIR: ["hwmon0"],
    # pwm1_enable must be ignored by the pwm scan (control file, not duty)
    f"{HWMON_CLASS_DIR}/hwmon0": [
        "name",
        "fan1_input",
        "pwm1",
        "pwm1_enable",
        "temp1_label",
        "temp1_input",
    ],
}

SPARK_COMMANDS: dict[str, str] = {"nvidia-smi": NVIDIA_SMI_OUTPUT}

SPARK_DISK_USAGE: DiskUsageMap = {
    "/": (500_000_000_000, 125_000_000_000),
    "/boot/efi": (64_000_000, 8_000_000),
}


class FakeClock:
    """Injectable monotonic clock for deterministic GPU-cache tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


def make_provider(
    files: FilesMap | None = None,
    dirs: DirsMap | None = None,
    commands: dict[str, str] | None = None,
    *,
    clock: FakeClock | None = None,
    sample_interval: float = 0.0,
    disk_usage: DiskUsageMap | None = None,
    command_runner: CommandRunner | None = None,
) -> tuple[SparkProvider, list[str]]:
    """Wire a SparkProvider with fake IO seams; returns the provider + call log."""
    file_map: FilesMap = files if files is not None else {}
    dirs = dirs or {}
    commands = commands or {}
    disk_usage = disk_usage or {}
    clock = clock or FakeClock()
    calls: list[str] = []
    read_counts: dict[str, int] = {}

    async def fake_read(path: str) -> str | None:
        calls.append(f"read:{path}")
        value = file_map.get(path)
        if isinstance(value, list):
            count = read_counts.get(path, 0) + 1
            read_counts[path] = count
            return value[min(count - 1, len(value) - 1)]
        return value

    async def fake_list(path: str) -> list[str] | None:
        calls.append(f"list:{path}")
        return dirs.get(path)

    async def fake_run(command: Sequence[str]) -> str | None:
        calls.append("cmd:" + " ".join(command))
        return commands.get(command[0])

    async def fake_disk(mount_point: str) -> tuple[int, int] | None:
        calls.append(f"statvfs:{mount_point}")
        return disk_usage.get(mount_point)

    provider = SparkProvider(
        file_reader=fake_read,
        dir_lister=fake_list,
        command_runner=command_runner or fake_run,
        monotonic=clock,
        sample_interval=sample_interval,
        disk_probe=fake_disk,
    )
    return provider, calls


def cmd_calls(calls: list[str]) -> int:
    return sum(1 for call in calls if call.startswith("cmd:"))


# --------------------------------------------------------------------------
# Parser tests (one per fixture family)
# --------------------------------------------------------------------------


def test_parse_nvidia_smi_gb10_row() -> None:
    gpu = parse_nvidia_smi_row(NVIDIA_SMI_OUTPUT)
    assert gpu is not None
    assert gpu["name"] == "NVIDIA GB10"
    assert gpu["load"] == 37
    assert gpu["temperature_c"] == 38
    assert gpu["power_w"] == pytest.approx(4.0)
    assert gpu["clocks"] == {"sm": 1155, "sm_max": 2400, "mem": 2670}
    assert "memory" not in gpu  # NVML memory never surfaces on GB10


def test_parse_nvidia_smi_not_supported_fields() -> None:
    gpu = parse_nvidia_smi_row(NVIDIA_SMI_UNSUPPORTED)
    assert gpu is not None
    assert gpu["name"] == "NVIDIA GB10"
    assert gpu["load"] is None
    assert gpu["temperature_c"] is None
    assert gpu["power_w"] is None
    assert gpu["clocks"] == {"sm": None, "sm_max": None, "mem": None}


def test_parse_nvidia_smi_empty_or_short_row() -> None:
    assert parse_nvidia_smi_row("") is None
    assert parse_nvidia_smi_row("NVIDIA GB10, 37") is None


def test_gpu_query_never_requests_memory_field() -> None:
    # GB10 Memory-Usage is "Not Supported" by design (unified memory) —
    # Never read mem from NVML on GB10.
    assert "memory" not in " ".join(GPU_QUERY_COMMAND).lower()


def test_parse_proc_stat() -> None:
    parsed = parse_proc_stat(PROC_STAT_SAMPLE_1)
    assert set(parsed) == {"total", "cpu0", "cpu1"}  # btime line ignored
    assert parsed["total"] == [1000, 50, 300, 8000, 200, 10, 5, 0]
    assert parsed["cpu0"][3] == 4000  # idle jiffies


def test_cpu_percent_from_deltas() -> None:
    first = parse_proc_stat(PROC_STAT_SAMPLE_1)["total"]
    second = parse_proc_stat(PROC_STAT_SAMPLE_2)["total"]
    assert cpu_percent_from_deltas(first, second) == {
        "user": 18.45,
        "system": 9.49,
        "idle": 72.06,
    }


def test_cpu_percent_zero_delta_is_never_100() -> None:
    first = parse_proc_stat(PROC_STAT_SAMPLE_1)["total"]
    assert cpu_percent_from_deltas(first, first) == {"user": 0.0, "system": 0.0, "idle": 0.0}


def test_parse_meminfo() -> None:
    info = parse_meminfo(MEMINFO_OUTPUT)
    assert info["MemTotal"] == 131334928
    assert info["MemAvailable"] == 98000000
    assert info["SwapTotal"] == 4194304
    assert info["SwapFree"] == 4194304


def test_parse_uptime_seconds() -> None:
    assert parse_uptime_seconds(UPTIME_OUTPUT) == 86400.52
    assert parse_uptime_seconds("") is None


def test_parse_mounts_real_devices_only() -> None:
    mounts = parse_mounts(MOUNTS_OUTPUT)
    # the ESP is noise in the disk series — skipped with the pseudo fs
    assert mounts == [("/dev/nvme0n1p2", "/")]
    # loop devices, proc/tmpfs/overlay skipped; duplicate mountpoint dropped
    dupes = parse_mounts(MOUNTS_OUTPUT + "/dev/nvme0n1p2 / ext4 rw 0 0\n")
    assert len(dupes) == 1
    # escaped space in mountpoint
    assert parse_mounts("/dev/sda1 /mnt/my\\040disk ext4 rw 0 0\n") == [
        ("/dev/sda1", "/mnt/my disk")
    ]


def test_parse_dgx_release() -> None:
    release = parse_dgx_release(DGX_RELEASE_OUTPUT)
    assert release["DGX_NAME"] == "DGX Spark"
    assert release["DGX_PRETTY_NAME"] == "NVIDIA DGX Spark"
    assert release["DGX_SWBUILD_VERSION"] == "7.2.3"
    assert release["DGX_SERIAL_NUMBER"] == "DGX-SPARK-FIXTURE-0001"


def test_parse_mem_sleep() -> None:
    assert parse_mem_sleep_current("[s2idle] deep") == "s2idle"
    assert parse_mem_sleep_states("[s2idle] deep") == ["s2idle", "deep"]
    assert parse_mem_sleep_current("[deep]") == "deep"
    assert parse_mem_sleep_states("[deep]") == ["deep"]
    assert parse_mem_sleep_current("") is None
    assert parse_mem_sleep_states("") == []


def test_parse_thermal_temp_online_guard() -> None:
    assert parse_thermal_temp("45000") == 45.0
    assert parse_thermal_temp(None) is None  # unreadable zone
    assert parse_thermal_temp("ERR") is None  # non-numeric
    assert parse_thermal_temp("-1") is None  # offline/negative guard
    assert parse_thermal_temp(str(10**400)) is None  # huge int overflow guard
    assert parse_thermal_temp(str(10**400 + 1)) is None  # non-round huge int


# --------------------------------------------------------------------------
# Family detection matrix (dgx-release only / dmi only / both / neither)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "commands"),
    [
        ({DGX_RELEASE_PATH: DGX_RELEASE_OUTPUT}, {}),  # dgx-release only
        ({DMI_PRODUCT_NAME_PATH: DMI_PRODUCT_NAME}, {}),  # dmi only
        ({}, {"nvidia-smi": NVIDIA_SMI_OUTPUT}),  # GB10 string only
        (  # both (all three signals)
            {DGX_RELEASE_PATH: DGX_RELEASE_OUTPUT, DMI_PRODUCT_NAME_PATH: DMI_PRODUCT_NAME},
            {"nvidia-smi": NVIDIA_SMI_OUTPUT},
        ),
    ],
)
async def test_family_detect_positives(files: dict[str, str], commands: dict[str, str]) -> None:
    provider, _ = make_provider(files=files, commands=commands)
    assert await provider.detect_family() == "dgx-spark"


async def test_family_detect_neither() -> None:
    provider, _ = make_provider()
    assert await provider.detect_family() is None
    assert await provider.identity() is None


async def test_family_detect_ignores_non_dgx_dmi() -> None:
    provider, _ = make_provider(files={DMI_PRODUCT_NAME_PATH: "ThinkPad P1"})
    assert await provider.detect_family() is None


async def test_identity_dgx_spark_hardware_dict() -> None:
    provider, _ = make_provider(
        files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS)
    )
    identity = await provider.identity()
    assert identity is not None
    assert identity["family"] == "dgx-spark"
    hardware = identity["hardware"]
    assert hardware["Module"] == ""  # no jtop on DGX OS — empty is never an error
    assert hardware["P-Number"] == ""
    # DGX_PRETTY_NAME wins; the raw DMI token is only the fallback
    assert hardware["Model"] == "NVIDIA DGX Spark"
    assert hardware["Serial Number"] == "DGX-SPARK-FIXTURE-0001"
    assert hardware["SoC"] == "GB10"


# --------------------------------------------------------------------------
# Capabilities (gating)
# --------------------------------------------------------------------------


async def test_capabilities_full_spark() -> None:
    provider, _ = make_provider(
        files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS)
    )
    caps = await provider.capabilities()
    assert caps["providers"] == ["spark"]
    assert caps["controls"] == ["power", "drop_caches", "fan", "suspend"]
    assert caps["nvpmodel_models"] == []
    assert caps["family"] == "dgx-spark"


async def test_capabilities_bare_host() -> None:
    provider, _ = make_provider()
    caps = await provider.capabilities()
    assert caps["controls"] == ["power", "drop_caches"]  # no hwmon fan, no mem_sleep
    assert caps["family"] is None


def smi_query_runner(responses: dict[str, str | None]) -> CommandRunner:
    """Dispatch the nvidia-smi probes per query field (the two gpu_clock
    queries are told apart by their ``--query-gpu`` field)."""

    async def run(command: Sequence[str]) -> str | None:
        joined = " ".join(command)
        for field, output in responses.items():
            if field in joined:
                return output
        return None

    return run


async def test_capabilities_gpu_clock_advertised_from_smi_probe() -> None:
    """v2 advert: curated presets + the driver application clock as default."""
    runner = smi_query_runner({"clocks.applications.graphics": "2418", "clocks.max.sm": "3003"})
    provider, _ = make_provider(files=dict(SPARK_FILES), command_runner=runner)
    caps = await provider.capabilities()
    assert "gpu_clock" in caps["controls"]
    assert caps["gpu_clock"] == {
        "presets_mhz": [1400, 1800, 2100, 2200],  # the curated family table
        "default_mhz": 2418,  # clocks.applications.graphics — the driver default
        "mechanism": "smi",
    }


async def test_capabilities_gpu_clock_default_falls_back_to_max_when_app_clock_na() -> None:
    """``[N/A]`` application clock: the hardware max stands in, silently."""
    runner = smi_query_runner({"clocks.applications.graphics": "[N/A]", "clocks.max.sm": "3003"})
    provider, _ = make_provider(files=dict(SPARK_FILES), command_runner=runner)
    caps = await provider.capabilities()
    assert caps["gpu_clock"]["default_mhz"] == 3003


async def test_capabilities_gpu_clock_absent_when_the_probe_cannot_answer() -> None:
    """``[N/A]`` on the offer-gate query (no ceiling readable) degrades to no
    control, never a fake ladder."""
    runner = smi_query_runner({"clocks.applications.graphics": "2418", "clocks.max.sm": "[N/A]"})
    provider, _ = make_provider(files=dict(SPARK_FILES), command_runner=runner)
    caps = await provider.capabilities()
    assert "gpu_clock" not in caps["controls"]
    assert "gpu_clock" not in caps


# --------------------------------------------------------------------------
# Snapshot sections
# --------------------------------------------------------------------------


async def test_snapshot_stats_uptime() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES))
    stats = (await provider.snapshot(["stats"]))["stats"]
    assert stats["uptime_s"] == 86400.5
    boot_time = datetime.fromisoformat(stats["boot_time"])
    assert boot_time.tzinfo is not None
    assert boot_time <= datetime.now(timezone.utc)


async def test_snapshot_cpu_delta() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES))
    cpu = (await provider.snapshot(["cpu"]))["cpu"]
    assert set(cpu) >= {"total", "cpu_0", "cpu_1"}
    total = cpu["total"]
    assert total["user"] + total["system"] + total["idle"] == pytest.approx(100.0, abs=0.05)
    # Per-core governor from sysfs + first core's governor on total
    assert cpu["cpu_0"]["governor"] == "schedutil"
    assert cpu["cpu_1"]["governor"] == "schedutil"
    assert total["governor"] == "schedutil"
    # jtop-shape per-core freq (kHz) — feeds the governor sensor attr
    assert cpu["cpu_0"]["freq"] == {"cur": 2808000}
    assert cpu["cpu_1"]["freq"] == {"cur": 3900000}


async def test_snapshot_cpu_governor_absent_is_not_fabricated() -> None:
    """No readable ``scaling_governor`` ⇒ the key stays absent."""
    files = {key: value for key, value in SPARK_FILES.items() if "cpufreq" not in key}
    provider, _ = make_provider(files=files)
    cpu = (await provider.snapshot(["cpu"]))["cpu"]
    assert "governor" not in cpu["cpu_0"]
    assert "governor" not in cpu["total"]


async def test_snapshot_memory_and_swap() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES))
    memory = (await provider.snapshot(["memory"]))["memory"]
    assert memory["total_mib"] == 128256.8  # 131334928 kB / 1024
    assert memory["used_mib"] == 32553.6  # total - available
    assert memory["used_percent"] == 25.4
    assert memory["swap_total_mib"] == 4096.0
    assert memory["swap_used_mib"] == 0.0
    assert memory["swap_used_percent"] == 0.0


async def test_snapshot_gpu() -> None:
    provider, _ = make_provider(commands=dict(SPARK_COMMANDS))
    gpu = (await provider.snapshot(["gpu"]))["gpu"]
    assert gpu["name"] == "NVIDIA GB10"
    assert gpu["load"] == 37
    assert gpu["power_w"] == pytest.approx(4.0)


async def test_snapshot_temperature_zones_with_online_guard() -> None:
    provider, _ = make_provider(
        files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS)
    )
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    assert {"name": "CPU", "temp_c": 45.0} in zones
    assert {"name": "GPU", "temp_c": 38} in zones  # from the nvidia-smi cache
    # thermal_zone1 has no readable temp -> dropped, never frozen
    assert all(zone["name"] != "thermal_zone1" for zone in zones)
    # Hwmon labeled sensors ride verbatim alongside the zones
    assert {"name": "Composite", "temp_c": 44.5} in zones


async def test_snapshot_temperature_dedupes_gpu_zone_name() -> None:
    """Hyphenated/board hwmon labels can already be ``GPU`` — never emit two."""
    files = dict(SPARK_FILES)
    files[f"{HWMON_CLASS_DIR}/hwmon0/temp1_label"] = "GPU"
    files[f"{HWMON_CLASS_DIR}/hwmon0/temp1_input"] = "44000"
    provider, _ = make_provider(files=files, dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS))
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    gpu_zones = [zone for zone in zones if zone["name"] == "GPU"]
    assert len(gpu_zones) == 1
    assert gpu_zones[0]["temp_c"] == 44.0  # hwmon label (first name wins)


async def test_snapshot_temperature_thermal_trip_limits() -> None:
    """Kernel trip points yield per-zone limits: lowest positive trip is
    ``max_temp_c``, a ``critical`` trip is ``crit_temp_c``."""
    zone_dir = f"{THERMAL_CLASS_DIR}/thermal_zone0"
    files = dict(SPARK_FILES)
    files[f"{zone_dir}/trip_point_0_temp"] = "85000"
    files[f"{zone_dir}/trip_point_0_type"] = "passive"
    files[f"{zone_dir}/trip_point_1_temp"] = "95000"
    files[f"{zone_dir}/trip_point_1_type"] = "critical"
    dirs = {
        **SPARK_DIRS,
        zone_dir: [
            "type",
            "temp",
            "trip_point_0_temp",
            "trip_point_0_type",
            "trip_point_1_temp",
            "trip_point_1_type",
        ],
    }
    provider, _ = make_provider(files=files, dirs=dirs, commands=dict(SPARK_COMMANDS))
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    cpu = next(zone for zone in zones if zone["name"] == "CPU")
    assert cpu == {
        "name": "CPU",
        "temp_c": 45.0,
        "max_temp_c": 85.0,
        "crit_temp_c": 95.0,
    }
    # Hwmon zones carry no trips — name/temp_c only.
    assert {"name": "Composite", "temp_c": 44.5} in zones


async def test_snapshot_temperature_trip_limits_skip_huge() -> None:
    """A huge trip file value is skipped (no OverflowError) and the valid
    trip still yields source limits without dropping the temperature zone."""
    zone_dir = f"{THERMAL_CLASS_DIR}/thermal_zone0"
    files = dict(SPARK_FILES)
    files[f"{zone_dir}/trip_point_0_temp"] = str(10**400)
    files[f"{zone_dir}/trip_point_0_type"] = "critical"
    files[f"{zone_dir}/trip_point_1_temp"] = "86000"
    files[f"{zone_dir}/trip_point_1_type"] = "passive"
    dirs = {
        **SPARK_DIRS,
        zone_dir: [
            "type",
            "temp",
            "trip_point_0_temp",
            "trip_point_0_type",
            "trip_point_1_temp",
            "trip_point_1_type",
        ],
    }
    provider, _ = make_provider(files=files, dirs=dirs, commands=dict(SPARK_COMMANDS))
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    cpu = next(zone for zone in zones if zone["name"] == "CPU")
    assert cpu == {"name": "CPU", "temp_c": 45.0, "max_temp_c": 86.0}


async def test_snapshot_temperature_trip_limits_skip_unusable_and_offline() -> None:
    """Zero/non-positive trip temps are ignored, a non-critical trip yields
    no ``crit_temp_c``, and an offline zone with trips drops whole."""
    zone0 = f"{THERMAL_CLASS_DIR}/thermal_zone0"
    zone1 = f"{THERMAL_CLASS_DIR}/thermal_zone1"
    files = dict(SPARK_FILES)
    files[f"{zone0}/trip_point_0_temp"] = "0"  # unset/bogus threshold
    files[f"{zone0}/trip_point_0_type"] = "critical"
    files[f"{zone0}/trip_point_1_temp"] = "80000"
    files[f"{zone0}/trip_point_1_type"] = "hot"
    files[f"{zone0}/trip_point_2_temp"] = "-1000"  # offline sentinel trip
    # thermal_zone1 has no temp (offline) — its trips must never leak attrs.
    files[f"{zone1}/trip_point_0_temp"] = "90000"
    files[f"{zone1}/trip_point_0_type"] = "critical"
    dirs = {
        **SPARK_DIRS,
        zone0: [
            "trip_point_0_temp",
            "trip_point_0_type",
            "trip_point_1_temp",
            "trip_point_1_type",
            "trip_point_2_temp",
        ],
        zone1: ["trip_point_0_temp", "trip_point_0_type"],
    }
    provider, _ = make_provider(files=files, dirs=dirs, commands=dict(SPARK_COMMANDS))
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    cpu = next(zone for zone in zones if zone["name"] == "CPU")
    assert cpu == {"name": "CPU", "temp_c": 45.0, "max_temp_c": 80.0}
    assert all(zone["name"] != "thermal_zone1" for zone in zones)


async def test_snapshot_power_canonical_shape() -> None:
    """``{"total_w", "rails"}`` — nvidia-smi draw, empty rails on GB10."""
    provider, _ = make_provider(commands=dict(SPARK_COMMANDS))
    power = (await provider.snapshot(["power"]))["power"]
    assert power == {"total_w": pytest.approx(4.0), "rails": {}}

    absent, _ = make_provider()  # no nvidia-smi → None stays None
    assert (await absent.snapshot(["power"]))["power"] == {"total_w": None, "rails": {}}


async def test_snapshot_fan_rpm_and_pwm_readonly() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS))
    # Pwm duty 204/255 → 80.0 %; pwm1_enable ignored (control file)
    assert (await provider.snapshot(["fan"]))["fan"] == {"rpm": [6100], "pwm": [80.0]}


async def test_snapshot_fan_rpm_file_fallback() -> None:
    """S2: a hwmon dir with a jtop-style ``rpm`` file and no ``fan*_input``
    (the Thor devkit's pwm_tach) serves its tach; ``fan*_input`` wins when
    both exist — one dir never double-counts."""
    files = {
        f"{HWMON_CLASS_DIR}/hwmon2/name": "pwm_tach",
        f"{HWMON_CLASS_DIR}/hwmon2/rpm": "3068",
    }
    dirs = {
        HWMON_CLASS_DIR: ["hwmon2"],
        f"{HWMON_CLASS_DIR}/hwmon2": ["name", "rpm"],
    }
    provider, _ = make_provider(files=dict(files), dirs=dict(dirs))
    # No hwmon PWM channel → normalized on the ACPI 975-4350 rpm scale.
    assert (await provider.snapshot(["fan"]))["fan"] == {"rpm": [3068], "pwm": [62.0]}

    both = {
        f"{HWMON_CLASS_DIR}/hwmon0/fan1_input": "6100",
        f"{HWMON_CLASS_DIR}/hwmon0/rpm": "9999",
    }
    both_dirs = {
        HWMON_CLASS_DIR: ["hwmon0"],
        f"{HWMON_CLASS_DIR}/hwmon0": ["fan1_input", "rpm"],
    }
    provider, _ = make_provider(files=dict(both), dirs=dict(both_dirs))
    assert (await provider.snapshot(["fan"]))["fan"] == {"rpm": [6100], "pwm": [100.0]}


def test_fan_rpm_to_percent_uses_acpi_range() -> None:
    assert (SPARK_FAN_MIN_RPM, SPARK_FAN_MAX_RPM) == (975, 4350)
    assert fan_rpm_to_percent(0) == 0.0
    assert fan_rpm_to_percent(SPARK_FAN_MIN_RPM) == 0.0
    # 45 % fine-grain level ≈ 2,494 rpm (matches NVIDIA forum measurement)
    assert fan_rpm_to_percent(2493.75) == 45.0
    assert fan_rpm_to_percent(SPARK_FAN_MAX_RPM) == 100.0
    assert fan_rpm_to_percent(9999) == 100.0


async def test_snapshot_stock_spark_synthesizes_fan_percent() -> None:
    """Stock Spark: two ACPI fans, no PWM channel → tach-derived percent."""
    files = {
        f"{HWMON_CLASS_DIR}/hwmon0/fan1_input": "2794",
        f"{HWMON_CLASS_DIR}/hwmon1/fan1_input": "2808",
    }
    dirs = {
        HWMON_CLASS_DIR: ["hwmon0", "hwmon1"],
        f"{HWMON_CLASS_DIR}/hwmon0": ["fan1_input"],
        f"{HWMON_CLASS_DIR}/hwmon1": ["fan1_input"],
    }
    provider, _ = make_provider(files=dict(files), dirs=dict(dirs))
    fan = (await provider.snapshot(["fan"]))["fan"]
    assert fan["rpm"] == [2794, 2808]
    assert fan["pwm"] == [53.9, 54.3]


async def test_snapshot_fan_aligns_mixed_hwmon_channels() -> None:
    """PWM/RPM pair by hwmon dir + channel number, not flat list index."""
    files = {
        f"{HWMON_CLASS_DIR}/hwmon0/fan1_input": "1000",
        f"{HWMON_CLASS_DIR}/hwmon0/pwm2": "204",  # 80.0 %
        f"{HWMON_CLASS_DIR}/hwmon1/fan1_input": "2000",
        f"{HWMON_CLASS_DIR}/hwmon1/pwm1": "51",  # 20.0 %
    }
    dirs = {
        HWMON_CLASS_DIR: ["hwmon0", "hwmon1"],
        f"{HWMON_CLASS_DIR}/hwmon0": ["fan1_input", "pwm2"],
        f"{HWMON_CLASS_DIR}/hwmon1": ["fan1_input", "pwm1"],
    }
    provider, _ = make_provider(files=dict(files), dirs=dict(dirs))
    fan = (await provider.snapshot(["fan"]))["fan"]
    assert fan["rpm"] == [1000, None, 2000]
    assert fan["pwm"] == [None, 80.0, 20.0]
    # hwmon1 channel 1 keeps its own tach + duty together.
    assert list(zip(fan["rpm"], fan["pwm"], strict=True)) == [
        (1000, None),
        (None, 80.0),
        (2000, 20.0),
    ]


async def test_snapshot_fan_absent_hwmon() -> None:
    provider, _ = make_provider()
    assert (await provider.snapshot(["fan"]))["fan"] == {"rpm": [], "pwm": []}


async def test_snapshot_disk() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES), disk_usage=dict(SPARK_DISK_USAGE))
    mounts = (await provider.snapshot(["disk"]))["disk"]["mounts"]
    assert [entry["mount"] for entry in mounts] == ["/"]
    root = mounts[0]
    assert root["device"] == "/dev/nvme0n1p2"
    assert root["total_bytes"] == 500_000_000_000
    assert root["used_bytes"] == 125_000_000_000
    assert root["used_percent"] == 25.0


async def test_snapshot_disk_dedupes_per_device() -> None:
    """Bind mounts of the SAME device collapse into ONE entry —
    ``/`` preferred; without a ``/`` the longest real mountpoint wins."""
    mounts_text = (
        "/dev/nvme0n1p1 / etc4 rw 0 0\n"
        "/dev/nvme0n1p1 /etc/hostname ext4 rw 0 0\n"
        "/dev/nvme0n1p1 /repo/client ext4 rw 0 0\n"
        "/dev/nvme0n1p1 /etc/hosts ext4 rw 0 0\n"
    )
    files = dict(SPARK_FILES)
    files[PROC_MOUNTS] = mounts_text
    provider, _ = make_provider(files=files, disk_usage={"/repo/client": (100, 50)})
    mounts = (await provider.snapshot(["disk"]))["disk"]["mounts"]
    assert [entry["mount"] for entry in mounts] == ["/repo/client"]

    # '/' beats every bind mount of the same device
    files[PROC_MOUNTS] = "/dev/nvme0n1p1 /etc/hostname ext4 rw 0 0\n/dev/nvme0n1p1 / ext4 rw 0 0\n"
    provider, _ = make_provider(files=files, disk_usage={"/": (100, 50)})
    mounts = (await provider.snapshot(["disk"]))["disk"]["mounts"]
    assert [entry["mount"] for entry in mounts] == ["/"]


def test_dedupe_mounts_by_device_pure_rules() -> None:
    entries = [
        {"device": "/dev/a", "mount": "/etc/hosts"},
        {"device": "/dev/a", "mount": "/"},
        {"device": "/dev/b", "mount": "/data"},
        {"device": "/dev/b", "mount": "/data/deeper"},
        {"device": "/dev/c", "mount": "/srv"},
    ]
    result = dedupe_mounts_by_device(entries)
    assert [entry["mount"] for entry in result] == ["/", "/data/deeper", "/srv"]
    assert dedupe_mounts_by_device([]) == []


async def test_snapshot_board_is_canonical_flat() -> None:
    """Canonical flat board — identity hardware mapped onto the
    canonical keys, merged with the stdlib static layer; no nested dicts."""
    provider, _ = make_provider(files=dict(SPARK_FILES), commands=dict(SPARK_COMMANDS))
    identity = await provider.identity()
    assert identity is not None
    hardware = identity["hardware"]
    board = (await provider.snapshot(["board"]))["board"]
    assert board["model"] == hardware["Model"]  # DMI product name
    assert board["serial_number"] == hardware["Serial Number"]
    assert board["soc"] == hardware["SoC"]  # GB10 from the nvidia-smi name
    assert "hardware" not in board  # flat canonical mapping, never nested
    # Module ''/P-Number ''/L4T None never fabricate values
    assert "module" not in board
    assert "p_number" not in board
    assert "l4t" not in board
    assert "jetpack" not in board


async def test_snapshot_engines_and_unknown_omitted() -> None:
    provider, _ = make_provider()
    assert await provider.snapshot(["engines"]) == {}
    assert await provider.snapshot(["nonexistent"]) == {}


# --------------------------------------------------------------------------
# Degradation & isolation
# --------------------------------------------------------------------------


async def test_missing_nvidia_smi_gpu_error_rest_intact() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS))
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["gpu"])
    assert excinfo.value.code == "gpu_unavailable"
    assert excinfo.value.as_problem()["code"] == "gpu_unavailable"
    # cpu/memory intact
    data = await provider.snapshot(["cpu", "memory"])
    assert "cpu" in data and "memory" in data
    # temperature degrades gracefully: zones without the GPU entry
    zones = (await provider.snapshot(["temperature"]))["temperature"]["zones"]
    assert zones and all(zone["name"] != "GPU" for zone in zones)
    # power degrades to null, no error
    assert (await provider.snapshot(["power"]))["power"]["total_w"] is None


async def test_registry_gpu_null_with_error_cpu_intact() -> None:
    provider, _ = make_provider(files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS))
    registry = ProviderRegistry([provider])
    sections, errors = await registry.snapshot(["cpu", "gpu"])
    assert sections["cpu"] is not None
    assert sections["gpu"] is None
    assert errors["gpu"]["code"] == "gpu_unavailable"


async def test_registry_isolates_crashing_command_runner() -> None:
    async def crashing_command(_command: Sequence[str]) -> str | None:
        raise RuntimeError("nvidia-smi exploded")

    provider, _ = make_provider(
        files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS), command_runner=crashing_command
    )
    registry = ProviderRegistry([provider])
    sections, errors = await registry.snapshot(["gpu", "cpu"])
    assert sections["gpu"] is None
    assert errors["gpu"]["code"] == "internal_error"
    assert sections["cpu"] is not None


# --------------------------------------------------------------------------
# nvidia-smi cache (1 s TTL, shared across sections, negative cached)
# --------------------------------------------------------------------------


async def test_gpu_result_cached_one_second() -> None:
    clock = FakeClock()
    provider, calls = make_provider(commands=dict(SPARK_COMMANDS), clock=clock)
    await provider.snapshot(["gpu"])
    await provider.snapshot(["temperature"])
    await provider.snapshot(["power"])
    assert cmd_calls(calls) == 2  # poll cycle = row query + perf block, cached
    clock.advance(1.5)
    await provider.snapshot(["gpu"])
    assert cmd_calls(calls) == 4  # TTL expired -> both queries refetch


async def test_missing_nvidia_smi_also_cached() -> None:
    clock = FakeClock()
    provider, calls = make_provider(clock=clock)
    for _ in range(2):
        with pytest.raises(ProviderError):
            await provider.snapshot(["gpu"])
    assert cmd_calls(calls) == 1


async def test_cpu_sample_shared_across_concurrent_snapshots() -> None:
    """Concurrent clients single-flight one /proc/stat delta per poll TTL."""
    clock = FakeClock()
    provider, calls = make_provider(files=dict(SPARK_FILES), clock=clock)
    samples = await asyncio.gather(*(provider.snapshot(["cpu"]) for _ in range(3)))
    stat_reads = sum(1 for call in calls if call == f"read:{PROC_STAT}")
    assert stat_reads == 2  # one pair for all three clients
    assert all(sample["cpu"] == samples[0]["cpu"] for sample in samples)
    await provider.snapshot(["cpu"])
    assert sum(1 for call in calls if call == f"read:{PROC_STAT}") == 2
    clock.advance(1.5)
    await provider.snapshot(["cpu"])
    assert sum(1 for call in calls if call == f"read:{PROC_STAT}") == 4


async def test_gpu_probe_single_flight_under_concurrent_clients() -> None:
    """Only one nvidia-smi row+perf probe runs for overlapping first callers."""
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def blocking_runner(command: Sequence[str]) -> str | None:
        calls.append(" ".join(command))
        started.set()
        await release.wait()
        if "--query-gpu" in " ".join(command):
            return NVIDIA_SMI_OUTPUT
        return None

    provider, _ = make_provider(command_runner=blocking_runner)
    first = asyncio.create_task(provider.snapshot(["gpu"]))
    second = asyncio.create_task(provider.snapshot(["gpu"]))
    await started.wait()
    await asyncio.sleep(0)  # let the second caller queue on the lock
    release.set()
    results = await asyncio.gather(first, second)
    assert results[0]["gpu"]["name"] == "NVIDIA GB10"
    assert results[1]["gpu"]["name"] == "NVIDIA GB10"
    assert len(calls) == 2  # row + perf once, never 4


# --------------------------------------------------------------------------
# Real subprocess runner (create_subprocess_exec + 2 s budget)
# --------------------------------------------------------------------------


async def test_run_command_missing_binary() -> None:
    assert await run_command(["jolt-agent-no-such-binary"]) is None


async def test_run_command_success() -> None:
    assert await run_command(["echo", "hello"]) == "hello"


async def test_run_command_nonzero_exit() -> None:
    assert await run_command(["false"]) is None


async def test_run_command_timeout_kills() -> None:
    assert await run_command(["sleep", "5"], timeout=0.25) is None


# --------------------------------------------------------------------------
# Protocol conformance
# --------------------------------------------------------------------------


def test_satisfies_provider_protocol() -> None:
    provider: Any = SparkProvider()
    assert isinstance(provider, Provider)
    assert provider.name == "spark"


# --------------------------------------------------------------------------
# Raise-path coverage for cpu/memory/dling degradation
# --------------------------------------------------------------------------


async def test_cpu_unavailable_when_procstat_missing() -> None:
    files = {k: v for k, v in SPARK_FILES.items() if k != PROC_STAT}
    provider, _ = make_provider(files=files)
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["cpu"])
    assert excinfo.value.code == "cpu_unavailable"


async def test_cpu_unavailable_when_procstat_garbled() -> None:
    files = {**SPARK_FILES, PROC_STAT: "garbage"}
    provider, _ = make_provider(files=files)
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["cpu"])
    assert excinfo.value.code == "cpu_unavailable"


async def test_memory_unavailable_when_meminfo_missing() -> None:
    files = {k: v for k, v in SPARK_FILES.items() if k != PROC_MEMINFO}
    provider, _ = make_provider(files=files)
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["memory"])
    assert excinfo.value.code == "memory_unavailable"


async def test_memory_unavailable_when_memtotal_zero() -> None:
    text = "MemFree:       100 kB\nMemAvailable:  100 kB\n"  # no MemTotal -> 0
    files = {**SPARK_FILES, PROC_MEMINFO: text}
    provider, _ = make_provider(files=files)
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["memory"])
    assert excinfo.value.code == "memory_unavailable"


async def test_disk_unavailable_when_procmounts_missing() -> None:
    files = {k: v for k, v in SPARK_FILES.items() if k != PROC_MOUNTS}
    provider, _ = make_provider(files=files)
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["disk"])
    assert excinfo.value.code == "disk_unavailable"


async def test_smi_number_locale_comma() -> None:
    # Comma decimals normalize instead of silently None-ing
    assert _smi_number("36,50") == 36.5
    assert _smi_number("36.5") == 36.5
    assert _smi_number("1234,5") == 1234.5  # comma-decimal locale


async def test_identity_model_prettify_fallback() -> None:
    """No PRETTY in the release file: the underscored DMI token is prettified."""
    files = dict(SPARK_FILES)
    files["/etc/dgx-release"] = 'DGX_NAME="DGX Spark"\n'
    provider, _ = make_provider(
        files=dict(files), dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS)
    )
    identity = await provider.identity()
    assert identity is not None
    assert identity["hardware"]["Model"] == "NVIDIA DGX Spark"


# -- GB10 throttle telemetry (nvidia-smi -q -d PERFORMANCE) -----------------

PERFORMANCE_BLOCK = """==============NVSMI LOG==============

Timestamp                                              : Mon Dec 21 2026

Attached GPUs                                          : 1
GPU 0000000F:01:00.0
    Performance State                                  : P0
    Clocks Event Reasons
        Idle                                           : Not Active
        Applications Clocks Setting                    : Not Active
        SW Power Cap                                   : Active
        HW Slowdown                                    : Not Active
            HW Thermal Slowdown                        : Not Active
            HW Power Brake Slowdown                    : Not Active
        Sync Boost                                     : Not Active
        SW Thermal Slowdown                            : Active
        Display Clock Setting                          : Not Active
    Clocks Event Reasons Counters
        SW Power Capping                               : 66685212 us
        Sync Boost                                     : 0 us
        SW Thermal Slowdown                            : 297363834 us
        HW Thermal Slowdown                            : 4108638 us
"""


def test_parse_performance_block_active_and_counters() -> None:
    perf = parse_performance_block(PERFORMANCE_BLOCK)
    assert perf is not None
    assert sorted(perf["throttle_active"]) == ["sw_power_cap", "sw_thermal_slowdown"]
    assert perf["throttle_counters_us"]["sw_power_capping"] == 66685212
    assert perf["throttle_counters_us"]["hw_thermal_slowdown"] == 4108638


def test_parse_performance_block_nothing_active() -> None:
    idle = PERFORMANCE_BLOCK.replace(": Active", ": Not Active").replace(": 66685212 us", ": 0 us")
    perf = parse_performance_block(idle)
    assert perf is not None
    assert perf["throttle_active"] == []
    assert perf["throttle_counters_us"]["sw_thermal_slowdown"] == 297363834


def test_parse_performance_block_garbage_is_none() -> None:
    assert parse_performance_block("no gpu section here") is None
    assert parse_performance_block("") is None


async def test_snapshot_stats_uptime_read_failure_degrades_and_recovers() -> None:
    """/proc/uptime failure serves nulls (never fabricated uptime) and recovers."""
    files = {**SPARK_FILES, PROC_UPTIME: ["100.0 0.0", None, "50.0 0.0"]}
    provider, _ = make_provider(files=files)
    first = (await provider.snapshot(["stats"]))["stats"]
    assert first["uptime_s"] == 100.0 and first["boot_time"] is not None
    failed = (await provider.snapshot(["stats"]))["stats"]
    assert failed["uptime_s"] is None
    assert failed["boot_time"] is None
    rebooted = (await provider.snapshot(["stats"]))["stats"]
    assert rebooted["uptime_s"] == 50.0
    assert rebooted["boot_time"] != first["boot_time"]


async def test_snapshot_stats_boot_time_reanchors_after_clock_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wall-clock step re-anchors boot_time instead of freezing it."""
    import jolt_agent.providers.spark_provider as spark_module

    files = {**SPARK_FILES, PROC_UPTIME: ["100.0 0.0", "101.0 0.0", "101.0 0.0"]}
    provider, _ = make_provider(files=files)
    now = [1_700_000_000.0]
    monkeypatch.setattr(spark_module.time, "time", lambda: now[0])
    first = (await provider.snapshot(["stats"]))["stats"]
    # Same wall-clock pace on the next sample → cached epoch stays stable.
    now[0] += 1.0
    second = (await provider.snapshot(["stats"]))["stats"]
    assert second["boot_time"] == first["boot_time"]
    # NTP-style jump forward re-anchors the epoch (uptime stays ~101 s).
    now[0] += 60.0
    stepped = (await provider.snapshot(["stats"]))["stats"]
    assert stepped["boot_time"] != first["boot_time"]


async def test_snapshot_stats_boot_time_cached_within_boot() -> None:
    """boot_time stays stable across reads; reboot (uptime drop) recomputes."""
    files = {
        **SPARK_FILES,
        PROC_UPTIME: ["100.0 0.0", "101.0 0.0", "50.0 0.0"],
    }
    provider, _ = make_provider(files=files)
    first = (await provider.snapshot(["stats"]))["stats"]
    second = (await provider.snapshot(["stats"]))["stats"]
    assert first["boot_time"] == second["boot_time"]
    assert second["uptime_s"] == 101.0
    rebooted = (await provider.snapshot(["stats"]))["stats"]
    assert rebooted["boot_time"] != first["boot_time"]
    assert rebooted["uptime_s"] == 50.0
