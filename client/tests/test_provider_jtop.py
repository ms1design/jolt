# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""JTopyProvider tests against recorded-style jtop fixtures.

``jtop`` is NOT installed in build environments — every test injects a fake
client serving synthesized dicts modelled on the jetson_stats 7.3.0 source
(``jtop/jtop.py`` property contracts, ``jtop/core/*`` readers, and the
``MODULE_NAME_TABLE`` in ``jtop/core/jetson_variables.py``). Real-device
snapshots swap in later; each fixture carries a ``TODO(hw)`` marker.
"""

from __future__ import annotations

import json
import sys
import types
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import jolt_agent.providers as providers_module
import jolt_agent.providers.jtop_provider as jtop_providers
import jolt_agent.providers.sysfs_health as sysfs_health
from jolt_agent.providers import ProviderRegistry, StubProvider, default_registry
from jolt_agent.providers.base import SECTIONS, ProviderError
from jolt_agent.providers.jtop_provider import JTopyProvider, detect_family


class FakeJtopError(Exception):
    """Stand-in for ``jtop.JtopException`` (jtop is device-only, never in CI)."""


# TODO(hw): module names verbatim from MODULE_NAME_TABLE
# (jetson_stats 7.3.0, jtop/core/jetson_variables.py); the 7  matrix
# rows map to these 8 P-Numbers (Super shares p3767-0005; Spark has none).
BOARD_FIXTURES: list[tuple[str, str, str | None]] = [
    ("p3767-0005", "NVIDIA Jetson Orin Nano (Developer kit)", "p3767"),
    ("p3767-0004", "NVIDIA Jetson Orin Nano (4GB ram)", "p3767"),
    ("p3767-0003", "NVIDIA Jetson Orin Nano (8GB ram)", "p3767"),
    ("p3767-0001", "NVIDIA Jetson Orin NX (8GB ram)", "p3767"),
    ("p3767-0000", "NVIDIA Jetson Orin NX (16GB ram)", "p3767"),
    ("p3701-0004", "NVIDIA Jetson AGX Orin (32GB ram)", "p3701"),
    ("p3701-0005", "NVIDIA Jetson AGX Orin (64GB ram)", "p3701"),
    ("p3834-0008", "NVIDIA Jetson AGX Thor (Developer kit)", "p3834"),
]

# TODO(hw): record `jtop.board` on an Orin Nano Super devkit (JP 6.x).
RECORDED_BOARD = {
    "platform": {"Machine": "aarch64", "System": "Linux", "Release": "5.15.148-tegra"},
    "hardware": {
        "Model": "NVIDIA Orin Nano Developer Kit",
        "P-Number": "p3767-0005",
        "BoardIDs": ["350-13767-3000 A00"],
        "Module": "NVIDIA Jetson Orin Nano (Developer kit)",
        "SoC": "tegra234",
        "CUDA Arch BIN": "8.7;11.4",
        "Serial Number": "1426025000001",
        "L4T": "R36.4 (release)",
        "Jetpack": "6.2",
    },
    "libraries": {"CUDA": "12.6", "OpenCV": "4.6.0", "cuDNN": "8.7.0", "TensorRT": "10.3.0"},
}

# TODO(hw): record `jtop.cpu` on the same device (6 cores, one offline here).
RECORDED_CPU = {
    "total": {
        "user": 8.0,
        "nice": 0.0,
        "system": 3.0,
        "idle": 89.0,
        "iowait": 0.0,
        "irq": 0.0,
        "softirq": 0.0,
    },
    "cpu": [
        {
            "online": True,
            "governor": "orie",
            "freq": {"min": 408000, "max": 1200000, "cur": 1200000},
            "info_freq": {"min": 408000, "max": 1200000, "cur": 1200000},
            "user": 5.0,
            "nice": 0.0,
            "system": 2.0,
            "idle": 93.0,
            "iowait": 0.0,
            "irq": 0.0,
            "softirq": 0.0,
            "model": "ARMv8 Processor rev 1 (v8L)",
        },
        {
            "online": True,
            "governor": "orie",
            "freq": {"min": 408000, "max": 1200000, "cur": 408000},
            "user": 3.0,
            "nice": 0.0,
            "system": 1.0,
            "idle": 96.0,
            "model": "ARMv8 Processor rev 1 (v8L)",
        },
        {
            "online": True,
            "governor": "orie",
            "freq": {"min": 408000, "max": 1200000, "cur": 408000},
            "user": 2.0,
            "nice": 0.0,
            "system": 1.0,
            "idle": 97.0,
            "model": "ARMv8 Processor rev 1 (v8L)",
        },
        {
            "online": True,
            "governor": "orie",
            "freq": {"min": 408000, "max": 1200000, "cur": 408000},
            "user": 1.0,
            "nice": 0.0,
            "system": 0.0,
            "idle": 99.0,
            "model": "ARMv8 Processor rev 1 (v8L)",
        },
        {
            "online": True,
            "governor": "orie",
            "freq": {"min": 408000, "max": 1200000, "cur": 408000},
            "user": 1.0,
            "nice": 0.0,
            "system": 0.0,
            "idle": 99.0,
            "model": "ARMv8 Processor rev 1 (v8L)",
        },
        # offline core: no utilization keys at all (jtop contract) — must be dropped
        {"online": False, "model": "ARMv8 Processor rev 1 (v8L)"},
    ],
}

# TODO(hw): record `jtop.gpu` (Orin iGPU devfreq shape, kHz).
RECORDED_GPU = {
    "GPU": {
        "type": "integrated",
        "status": {"railgate": None, "tpc_pg_mask": None, "3d_scaling": False, "load": 12.5},
        "freq": {"governor": "rpmsg", "min": 0, "max": 921600, "cur": 614400, "GPC": [614400]},
    }
}

# TODO(hw): record on AGX Thor with NVML latched empty (jetson_stats issue #950:
# service started before NVML -> GPU backend empty until service restart).
THOR_LATCHED_GPU: dict[str, object] = {}

THOR_BOARD = {
    "hardware": {
        "Module": "NVIDIA Jetson AGX Thor (Developer kit)",
        "Model": "p3834-0008",
        "P-Number": "p3834-0008",
    }
}

# TODO(hw): record `jtop.engine` (groups flatten; offline engines absent keys).
RECORDED_ENGINES = {
    "JP": {
        "APE": {"online": True, "min": 0, "max": 1000000, "cur": 921600},
        "2D": {"online": True, "min": 0, "max": 600000, "cur": None},
        "3D": {"online": False},
        "VIC": {"online": True, "min": 0, "max": 800000, "cur": 0, "load": 4.0},
        "NVDEC": {"online": True, "min": 0, "max": 614400, "cur": 0},
        "NVENC": {"online": False},
    }
}

# TODO(hw): record `jtop.memory` (RAM/SWAP in KB; EMC optional, IRAM optional).
RECORDED_MEMORY: dict[str, dict[str, Any]] = {
    "RAM": {
        "tot": 7746560,
        "used": 3254680,
        "available": 4491880,
        "free": 1048576,
        "buffers": 102400,
        "cached": 2203704,
        "shared": 1234,
        "lfb": 105,
    },
    "SWAP": {"tot": 0, "used": 0, "cached": 0, "table": {}},
    "EMC": {"online": True, "val": 31, "cur": 2133000, "max": 2133000, "min": 216000},
    "IRAM": {"tot": 0, "used": 0, "lfb": 0},
}

# TODO(hw): record `jtop.temperature` (zone names vary per JetPack; -256 = offline).
RECORDED_TEMPERATURE = {
    "cpu": {"online": True, "temp": 48.5, "max": 95.0, "crit": 97.0},
    "gpu": {"online": True, "temp": 45.0, "max": 95.0, "crit": 97.0},
    "tstat": {"online": True, "temp": 44.5},
    "ao": {"online": True, "temp": 43.0},
    "tboard": {"online": False, "temp": -256.0},
    "tdiode": {"online": True, "temp": 41.5, "max": 95.0, "crit": 97.0},
}

# TODO(hw): record `jtop.power` (Orin INA3221 rails, mW; tot = VDD_IN or sum).
RECORDED_POWER = {
    "rail": {
        "VDD_IN": {
            "online": True,
            "type": "INA3221",
            "volt": 15100,
            "curr": 280,
            "power": 4228,
            "avg": 4100,
        },
        "VDD_CPU_GPU_CV": {
            "online": True,
            "type": "INA3221",
            "volt": 7600,
            "curr": 310,
            "power": 2356,
            "avg": 2300,
        },
        "VDD_SOC": {"online": False, "type": "INA3221", "volt": 0, "curr": 0, "power": 0, "avg": 0},
    },
    "tot": {"power": 6584, "avg": 6400},
}

# TODO(hw): record `jtop.fan` (hwmon-derived names; rpm optional).
RECORDED_FAN = {
    "pwmfan": {
        "speed": [35.0],
        "rpm": [2100.0],
        "profile": "quiet",
        "governor": "platform",
        "control": "nvfancontrol",
    }
}

# TODO(hw): record `jtop.disk` (status_disk(): GiB, unit "G" = 1024^3 — kept).
RECORDED_DISK = {
    "total": 59.31,
    "used": 12.7,
    "available": 43.56,
    "available_no_root": 43.5,
    "unit": "G",
}

# TODO(hw): record `jtop.processes` rows (pid, user, gpu, type, prio, state,
# cpu%, mem, gpu-mem, name).
RECORDED_PROCESSES = [
    [1234, "jetson", "I", "Graphic", 20, "S", 12.5, 1048576, 524288, "weston"],
    [4321, "root", "I", "Graphic", 20, "R", 3.0, 524288, 0, "Xorg"],
]

# TODO(hw): record `jtop.stats` (tegrastats-style; datetime/timedelta objects).
RECORDED_STATS = {
    "time": datetime(2026, 12, 12, 10, 30, 0),
    "uptime": timedelta(hours=1, minutes=23, seconds=45),
    "CPU1": 7.0,
    "CPU2": 5.0,
    "CPU3": 9.0,
    "CPU4": 4.0,
    "CPU5": 6.0,
    "CPU6": "OFF",
    "RAM": 0.42,
    "SWAP": 0.0,
    "EMC": 31.0,
    "GPU": 12.5,
    "APE": 921600,
    "2D": 0,
    "3D": "OFF",
    "VIC": 0,
    "Fan pwmfan0": 35.0,
    "Temp cpu": 48.5,
    "Temp gpu": 45.0,
    "Power VDD_IN": 4228,
    "Power TOT": 6584,
    "jetson_clocks": "OFF",
    "nvp model": "MAXN SUPER",
}


class FakeJtop:
    """Structural stand-in for ``jtop.jtop`` serving recorded dicts.

    A stored value that is an ``Exception`` instance makes the property
    raise it — that drives the section-kill and connection-loss scenarios
    without ever needing the real (device-only) jtop package.
    """

    def __init__(self, **sections: object) -> None:
        self._sections: dict[str, object] = dict(sections)
        self.start_calls = 0
        self.ok_calls = 0
        self.start_error: Exception | None = None
        self.ok_error: Exception | None = None
        self.stopped = False

    def _value(self, name: str, default: object = None) -> object:
        value = self._sections.get(name, default)
        if isinstance(value, Exception):
            raise value
        return value

    def start(self) -> None:
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error

    def close(self) -> None:
        self.stopped = True

    def ok(self, _spin: bool = False) -> bool:
        self.ok_calls += 1
        if self.ok_error is not None:
            raise self.ok_error
        return not self.stopped

    @property
    def board(self) -> object:
        return self._value("board", {})

    @property
    def stats(self) -> object:
        return self._value("stats", {})

    @property
    def cpu(self) -> object:
        return self._value("cpu", {})

    @property
    def memory(self) -> object:
        return self._value("memory", {})

    @property
    def gpu(self) -> object:
        return self._value("gpu", {})

    @property
    def engine(self) -> object:
        return self._value("engine", {})

    @property
    def temperature(self) -> object:
        return self._value("temperature", {})

    @property
    def power(self) -> object:
        return self._value("power", {})

    @property
    def fan(self) -> object:
        return self._value("fan", {})

    @property
    def disk(self) -> object:
        return self._value("disk", {})

    @property
    def processes(self) -> object:
        return self._value("processes", [])

    @property
    def nvpmodel(self) -> object:
        return self._value("nvpmodel", None)

    @property
    def jetson_clocks(self) -> object:
        return self._value("jetson_clocks", None)


class FakeNvpModel:
    """Stand-in for ``jtop.core.nvpmodel.NVPModel`` (read path only)."""

    def __init__(self, models: list[str], status: list[bool]) -> None:
        self.models = models
        self.status = status


class FakeJetsonClocks:
    """Stand-in for ``jtop.core.jetson_clocks.JetsonClocks`` (bool-like)."""

    def __init__(self, enable: bool) -> None:
        self._enable = enable

    def __bool__(self) -> bool:
        return self._enable


class _GenericInterfaceLike:
    """Duck-typed stand-in for jtop's ``GenericInterface`` (items() only).

    Real jtop serves ``fan``/``memory``/``gpu`` as such controller objects —
    never plain dicts — so the passthrough path must not assume ``dict``.
    """

    def __init__(self, data: Mapping[str, object]) -> None:  # covariant values (mypy)
        self._data = data

    def items(self) -> object:
        return self._data.items()


# A path no machine carries: the hermetic devfreq default for make_provider.
ABSENT_DEVFREQ_DIR = "/nonexistent/jolt-agent-tests/devfreq"


def make_provider(**sections: object) -> tuple[JTopyProvider, FakeJtop]:
    """Build a provider over a fake client; returns both for assertions.

    The devfreq probe defaults to an absent directory: the capabilities
    probe must never scan the CI machine's real ``/sys/class/devfreq``
    (GPU-bearing hosts would leak a ``gpu_clock`` advert into the
    exact-shape assertions). Probe tests inject a tmp tree explicitly.
    """
    client = FakeJtop(**sections)
    return JTopyProvider(client, devfreq_dir=ABSENT_DEVFREQ_DIR), client


# ---------------------------------------------------------------- sections --


async def test_snapshot_serves_all_handled_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hermetic sysfs fixture so `health` never depends on the host kernel
    # (a dev laptop or CI runner may have no Jetson hwmon/thermal classes).
    hwmon = tmp_path / "class" / "hwmon" / "hwmon0"
    hwmon.mkdir(parents=True)
    (hwmon / "name").write_text("ina3221\n", encoding="ascii")
    (hwmon / "curr1_input").write_text("1000\n", encoding="ascii")
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path))
    provider, _ = make_provider(
        stats=RECORDED_STATS,
        cpu=RECORDED_CPU,
        gpu=RECORDED_GPU,
        memory=RECORDED_MEMORY,
        temperature=RECORDED_TEMPERATURE,
        power=RECORDED_POWER,
        fan=RECORDED_FAN,
        engine=RECORDED_ENGINES,
        disk=RECORDED_DISK,
        board=RECORDED_BOARD,
        processes=RECORDED_PROCESSES,
    )
    data = await provider.snapshot(list(SECTIONS))
    assert set(data) == set(SECTIONS)
    assert all(value is not None for value in data.values())
    json.dumps(data)  # whole payload must be JSON-serializable


async def test_cpu_per_core_total_and_governors() -> None:
    provider, _ = make_provider(cpu=RECORDED_CPU)
    cpu = (await provider.snapshot(["cpu"]))["cpu"]
    assert set(cpu["cores"]) == {"0", "1", "2", "3", "4"}  # offline core dropped
    assert cpu["total"]["user"] == 8.0
    assert cpu["total"]["governor"] == "orie"  # : cpu['total']['governor']
    core0 = cpu["cores"]["0"]
    assert core0["freq"] == {"min": 408000, "max": 1200000, "cur": 1200000}
    assert core0["user"] == 5.0
    assert core0["governor"] == "orie"


async def test_gpu_frequency_min_cur_max() -> None:
    provider, _ = make_provider(gpu=RECORDED_GPU)
    gpu = (await provider.snapshot(["gpu"]))["gpu"]["GPU"]
    assert gpu["status"]["load"] == 12.5
    assert gpu["freq"]["min"] == 0
    assert gpu["freq"]["cur"] == 614400
    assert gpu["freq"]["max"] == 921600
    assert gpu["freq"]["governor"] == "rpmsg"


async def test_thor950_gpu_latched_empty_surfaces_capability() -> None:
    provider, _ = make_provider(board=THOR_BOARD, gpu=THOR_LATCHED_GPU)
    caps = await provider.capabilities()
    assert caps["gpu_available"] is False
    assert caps["family"] == "p3834"
    data = await provider.snapshot(["gpu"])
    assert data["gpu"] == {}  # section still present — never hidden


async def test_gpu_available_requires_numeric_load() -> None:
    gpu = {"GPU": {"type": "integrated", "status": {"load": None}, "freq": {}}}
    provider, _ = make_provider(gpu=gpu)
    caps = await provider.capabilities()
    assert caps["gpu_available"] is False


async def test_engines_flatten_drop_offline_and_keep_null_cur() -> None:
    provider, _ = make_provider(engine=RECORDED_ENGINES)
    engines = (await provider.snapshot(["engines"]))["engines"]
    assert set(engines) == {"APE", "2D", "VIC", "NVDEC"}  # offline dropped
    assert engines["APE"]["cur"] == 921600
    assert engines["2D"]["cur"] is None  # null, never 0
    assert engines["VIC"]["load"] == 4.0
    json.dumps(engines)


async def test_memory_and_swap_passthrough() -> None:
    provider, _ = make_provider(memory=RECORDED_MEMORY)
    memory = (await provider.snapshot(["memory"]))["memory"]
    assert memory["RAM"]["tot"] == 7746560
    assert memory["SWAP"]["used"] == 0
    assert memory["EMC"]["val"] == 31  # online EMC kept


async def test_offline_emc_is_dropped_not_frozen() -> None:
    memory = dict(RECORDED_MEMORY)
    memory["EMC"] = {**RECORDED_MEMORY["EMC"], "online": False}
    provider, _ = make_provider(memory=memory)
    memory_out = (await provider.snapshot(["memory"]))["memory"]
    assert "EMC" not in memory_out


async def test_temperature_passes_every_entry_verbatim() -> None:
    """ALL jtop temperature entries pass through verbatim
    (name + temp_c + optional max_temp_c/crit_temp_c) as a ``zones`` list —
    thermal zones AND the hwmon-labeled sensors ("Composite", "Sensor 1", …);
    the -256 offline sentinel drops."""
    provider, _ = make_provider(temperature=RECORDED_TEMPERATURE)
    temps = (await provider.snapshot(["temperature"]))["temperature"]
    zones = {zone["name"]: zone for zone in temps["zones"]}
    assert "tboard" not in zones  # offline zone (-256 sentinel) dropped
    assert zones["cpu"] == {
        "name": "cpu",
        "temp_c": 48.5,
        "max_temp_c": 95.0,
        "crit_temp_c": 97.0,
    }
    assert zones["tstat"] == {"name": "tstat", "temp_c": 44.5}  # only name+temp_c
    # verbatim names with spaces survive (recorded Thor shape)
    thor = JTopyProvider(
        FakeJtop(
            temperature={
                "Composite": {"online": True, "temp": 44.85},
                "Sensor 1": {"online": True, "temp": 56.85},
            }
        )
    )
    thor_zones = (await thor.snapshot(["temperature"]))["temperature"]["zones"]
    assert {zone["name"] for zone in thor_zones} == {"Composite", "Sensor 1"}


async def test_negative_temp_sentinel_dropped() -> None:
    """A zone whose temp is the -256 offline sentinel is dropped, and an
    entry with no numeric temp never fabricates a reading."""
    provider, _ = make_provider(
        temperature={"weird": {"online": True, "temp": -256.0}, "none": {"online": True}}
    )
    temps = (await provider.snapshot(["temperature"]))["temperature"]
    assert temps["zones"] == []


async def test_nonfinite_and_overflowing_temps_dropped() -> None:
    """Huge ints and non-finite temps are dropped, valid zones stay and the
    section is never dropped; zero remains a valid finite reading."""
    provider, _ = make_provider(
        temperature={
            "cpu": {"online": True, "temp": 48.5},
            "huge": {"online": True, "temp": 10**400},
            "nan": {"online": True, "temp": float("nan")},
            "inf": {"online": True, "temp": float("inf")},
            "ninf": {"online": True, "temp": float("-inf")},
            "zero": {"online": True, "temp": 0},
        }
    )
    temps = (await provider.snapshot(["temperature"]))["temperature"]
    zones = {zone["name"]: zone for zone in temps["zones"]}
    assert zones["cpu"] == {"name": "cpu", "temp_c": 48.5}
    assert zones["zero"] == {"name": "zero", "temp_c": 0.0}
    for name in ("huge", "nan", "inf", "ninf"):
        assert name not in zones


async def test_temperature_limits_parsed_only_when_valid() -> None:
    """jtop ``max``/``crit`` become ``max_temp_c``/``crit_temp_c`` only when
    finite strictly-positive numbers; absent/invalid/zero/negative/oversized
    limits are omitted (never guessed) and an offline zone's limits drop with
    the zone."""
    provider, _ = make_provider(
        temperature={
            "cpu": {"online": True, "temp": 48.5, "max": 95.0, "crit": 97.0},
            "maxonly": {"online": True, "temp": 50.0, "max": 88.5},
            "bad": {"online": True, "temp": 51.0, "max": "95", "crit": -1.0},
            "nonfinite": {
                "online": True,
                "temp": 52.0,
                "max": float("nan"),
                "crit": float("inf"),
            },
            "boolish": {"online": True, "temp": 53.0, "max": True, "crit": False},
            "noneish": {"online": True, "temp": 54.0, "max": None, "crit": None},
            "zeroish": {"online": True, "temp": 55.0, "max": 0.0, "crit": 0},
            "huge": {
                "online": True,
                "temp": 56.0,
                "max": 10**400,
                "crit": -(10**400),
            },
            "offline": {"online": False, "temp": -256.0, "max": 95.0, "crit": 97.0},
        }
    )
    temps = (await provider.snapshot(["temperature"]))["temperature"]
    zones = {zone["name"]: zone for zone in temps["zones"]}
    assert zones["cpu"] == {
        "name": "cpu",
        "temp_c": 48.5,
        "max_temp_c": 95.0,
        "crit_temp_c": 97.0,
    }
    assert zones["maxonly"] == {"name": "maxonly", "temp_c": 50.0, "max_temp_c": 88.5}
    expected_plain = {
        "bad": 51.0,
        "nonfinite": 52.0,
        "boolish": 53.0,
        "noneish": 54.0,
        "zeroish": 55.0,
        "huge": 56.0,
    }
    for name, temp in expected_plain.items():
        assert zones[name] == {"name": name, "temp_c": temp}
    assert "offline" not in zones


async def test_power_rails_mw_to_watts_plus_total() -> None:
    """Canonical power shape: ``{total_w, rails}`` — rail names
    verbatim, each rail's mW power converted to W, total from jtop tot."""
    provider, _ = make_provider(power=RECORDED_POWER)
    power = (await provider.snapshot(["power"]))["power"]
    assert power["rails"]["VDD_IN"] == pytest.approx(4.228)  # 4228 mW -> W
    assert power["rails"]["VDD_CPU_GPU_CV"] == pytest.approx(2.356)
    assert "VDD_SOC" not in power["rails"]  # offline rail dropped
    assert power["total_w"] == pytest.approx(6.584)


async def test_power_total_falls_back_to_rail_sum() -> None:
    """No jtop ``tot`` ⇒ total = sum of the online rails; None stays None."""
    no_tot = {"rail": {"VDD_IN": {"online": True, "power": 4228}}}
    provider, _ = make_provider(power=no_tot)
    power = (await provider.snapshot(["power"]))["power"]
    assert power == {"total_w": pytest.approx(4.228), "rails": {"VDD_IN": pytest.approx(4.228)}}

    empty, _ = make_provider(power={})
    assert (await empty.snapshot(["power"]))["power"] == {}

    offline_only, _ = make_provider(power={"rail": {"VDD_SOC": {"online": False, "power": 1000}}})
    assert (await offline_only.snapshot(["power"]))["power"] == {
        "total_w": None,
        "rails": {},
    }


async def test_fan_speed_rpm_profile_passthrough() -> None:
    provider, _ = make_provider(fan=RECORDED_FAN)
    fan = (await provider.snapshot(["fan"]))["fan"]["pwmfan"]
    assert fan["speed"] == [35.0]
    assert fan["rpm"] == [2100.0]
    assert fan["profile"] == "quiet"


async def test_fan_accepts_generic_interface_objects() -> None:
    # real jtop serves fan as a GenericInterface controller, not a dict
    provider, _ = make_provider(fan=_GenericInterfaceLike(RECORDED_FAN), board=RECORDED_BOARD)
    fan_out = (await provider.snapshot(["fan"]))["fan"]
    assert isinstance(fan_out, dict)
    assert fan_out["pwmfan"]["speed"] == [35.0]
    caps = await provider.capabilities()
    assert "fan" in caps["controls"]


async def test_fan_not_advertised_without_known_family() -> None:
    """QA follow-up: advertisement mirrors the ladder — a fan without a
    known family is never advertised (execute would 403 anyway)."""
    provider, _ = make_provider(fan=RECORDED_FAN, board={"hardware": {"P-Number": "p9999-0000"}})
    caps = await provider.capabilities()
    assert "fan" not in caps["controls"]
    assert caps["family"] is None


class _FanCommander(_GenericInterfaceLike):
    """A GenericInterface-like stand-in carrying the client command API."""

    def __init__(self, data: Mapping[str, object]) -> None:
        super().__init__(data)
        self.calls: list[tuple[str, object, ...]] = []

    def set_profile(self, name: str, profile: str) -> None:
        self.calls.append(("profile", name, profile))

    def set_speed(self, name: str, speed: float, idx: int = 0) -> None:
        self.calls.append(("speed", name, speed, idx))


async def test_set_fan_profile_and_speed_queue_to_the_first_controller() -> None:
    """The control rung (a): commands ride the client API to the service —
    first fan name, jtop's own convenience-rule semantics."""
    iface = _FanCommander(RECORDED_FAN)
    provider, _ = make_provider(fan=iface, board=RECORDED_BOARD)
    await provider.set_fan_profile("max_cool")
    await provider.set_fan_speed(55.0)
    assert iface.calls == [("profile", "pwmfan", "max_cool"), ("speed", "pwmfan", 55.0, 0)]


async def test_fan_command_without_a_setter_is_a_typed_rung_failure() -> None:
    """Stub/degraded clients: the rung raises typed provider_unavailable —
    the control service then falls through to the local rung."""
    provider, _ = make_provider(fan=RECORDED_FAN, board=RECORDED_BOARD)
    with pytest.raises(ProviderError) as excinfo:
        await provider.set_fan_profile("max_cool")
    assert excinfo.value.code == "provider_unavailable"
    assert excinfo.value.retryable is False


async def test_registry_chain_exposes_the_fan_rung_provider() -> None:
    """The wiring seam: the app finds the fan rung through the registry
    chain (protocol match), stubs never match."""
    from jolt_agent.app import _fan_rung_of
    from jolt_agent.control import FanRungProvider

    provider, _ = make_provider(fan=RECORDED_FAN, board=RECORDED_BOARD)
    registry = ProviderRegistry([provider])
    assert isinstance(provider, FanRungProvider)
    assert _fan_rung_of(registry) is provider
    assert _fan_rung_of(ProviderRegistry([StubProvider("stub-jtop")])) is None


class _FanIfaceWithProfiles(_GenericInterfaceLike):
    """A GenericInterface-like stand-in that also serves ``all_profiles``.

    Real jtop's ``Fan`` controller carries the full profile catalog
    (nvfancontrol profiles + ``manual``) behind ``all_profiles(name)``.
    """

    def __init__(self, data: Mapping[str, object], profiles: list[str]) -> None:
        super().__init__(data)
        self._profiles = profiles

    def all_profiles(self, name: str) -> list[str]:
        if name not in self._data:
            raise KeyError(name)
        return list(self._profiles)


async def test_fan_profiles_served_from_jtop_catalog() -> None:
    """the full profile set rides from ``all_profiles`` verbatim."""
    iface = _FanIfaceWithProfiles(RECORDED_FAN, ["cool", "balanced", "manual"])
    provider, _ = make_provider(fan=iface)
    fan = (await provider.snapshot(["fan"]))["fan"]["pwmfan"]
    assert fan["profiles"] == ["cool", "balanced", "manual"]
    assert fan["profile"] == "quiet"  # the current profile stays untouched


async def test_fan_without_all_profiles_serves_no_profiles_key() -> None:
    """Stub/degraded clients: the ``profiles`` key is never invented."""
    provider, _ = make_provider(fan=_GenericInterfaceLike(RECORDED_FAN))
    fan = (await provider.snapshot(["fan"]))["fan"]["pwmfan"]
    assert "profiles" not in fan


async def test_disk_gib_values_kept_as_reported() -> None:
    provider, _ = make_provider(disk=RECORDED_DISK)
    disk = (await provider.snapshot(["disk"]))["disk"]
    assert disk["unit"] == "G"  # jtop GiB (1024^3) — kept, not converted
    assert disk["total"] == 59.31
    assert disk["used"] == 12.7


async def test_processes_rides_cpu_section_only_when_opted_in() -> None:
    provider, _ = make_provider(cpu=RECORDED_CPU, processes=RECORDED_PROCESSES)
    cpu = (await provider.snapshot(["cpu"]))["cpu"]
    assert "processes" not in cpu  # default wire snapshot omits the table

    provider, _ = make_provider(cpu=RECORDED_CPU, processes=RECORDED_PROCESSES)
    provider._include_processes = True
    opted = (await provider.snapshot(["cpu"]))["cpu"]
    assert opted["processes"] == RECORDED_PROCESSES


async def test_processes_failure_does_not_kill_cpu_section() -> None:
    provider, _ = make_provider(cpu=RECORDED_CPU, processes=RuntimeError("proc table gone"))
    provider._include_processes = True
    cpu = (await provider.snapshot(["cpu"]))["cpu"]
    assert "processes" not in cpu
    assert cpu["total"]["user"] == 8.0


async def test_stats_passthrough_is_json_safe() -> None:
    provider, _ = make_provider(stats=RECORDED_STATS)
    stats = (await provider.snapshot(["stats"]))["stats"]
    assert stats["time"] == "2026-12-12T10:30:00"  # datetime -> ISO string
    assert stats["uptime"] == pytest.approx(5025.0)  # timedelta -> seconds
    assert stats["CPU6"] == "OFF"  # labels pass through untouched
    assert stats["nvp model"] == "MAXN SUPER"
    assert stats["jetson_clocks"] == "OFF"
    json.dumps(stats)


async def test_board_section_is_canonical_flat_diagnostics() -> None:
    """The board section is the canonical flat mapping — jtop
    hardware/platform/libraries keys mapped, static stdlib layer merged;
    ``identity()`` still returns the raw jtop board dict."""
    provider, _ = make_provider(board=RECORDED_BOARD)
    board = (await provider.snapshot(["board"]))["board"]
    assert board["p_number"] == "p3767-0005"
    assert board["module"] == "NVIDIA Jetson Orin Nano (Developer kit)"
    assert board["model"] == "NVIDIA Orin Nano Developer Kit"
    assert board["soc"] == "tegra234"
    assert board["cuda_arch_bin"] == "8.7;11.4"
    assert board["l4t"] == "R36.4 (release)"
    assert board["jetpack"] == "6.2"
    assert board["board_ids"] == ["350-13767-3000 A00"]
    assert board["machine"] == "aarch64"  # jtop platform layer
    assert board["release"] == "5.15.148-tegra"
    assert board["cuda"] == "12.6"  # libraries layer
    assert board["cudnn"] == "8.7.0"
    identity = await provider.identity()
    assert identity is not None
    assert identity["hardware"]["Module"] == "NVIDIA Jetson Orin Nano (Developer kit)"


async def test_snapshot_only_serves_requested_sections() -> None:
    provider, _ = make_provider(cpu=RECORDED_CPU, gpu=RECORDED_GPU)
    data = await provider.snapshot(["cpu", "nonexistent"])
    assert set(data) == {"cpu"}  # unknown section: not served (null, no error)


async def test_snapshot_batches_liveness_and_reads_into_one_worker_pass() -> None:
    """One ``ok()`` liveness check + one worker hop serves every requested
    section (the old per-section registry loop called it once per section)."""
    provider, client = make_provider(
        cpu=RECORDED_CPU,
        gpu=RECORDED_GPU,
        memory=RECORDED_MEMORY,
        power=RECORDED_POWER,
        fan=RECORDED_FAN,
        disk=RECORDED_DISK,
    )
    data = await provider.snapshot(["cpu", "gpu", "memory", "power", "fan", "disk"])
    assert set(data) == {"cpu", "gpu", "memory", "power", "fan", "disk"}
    assert client.ok_calls == 1
    assert client.start_calls == 1


# ------------------------------------------------- identity & family detect --


@pytest.mark.parametrize(("p_number", "module", "family"), BOARD_FIXTURES)
async def test_board_identity_and_family_detect(
    p_number: str, module: str, family: str | None
) -> None:
    board = {"hardware": {"Module": module, "Model": p_number, "P-Number": p_number}}
    provider, _ = make_provider(board=board)
    identity = await provider.identity()
    assert identity is not None
    assert identity["hardware"]["P-Number"] == p_number
    assert identity["hardware"]["Module"] == module  # '' stays '' — never an error
    caps = await provider.capabilities()
    assert caps["family"] == family


async def test_empty_module_thor_t4000_is_not_an_error() -> None:
    # Thor T4000 (p3834-0000): P-Number not in MODULE_NAME_TABLE -> Module ''
    board = {"hardware": {"Module": "", "Model": "", "P-Number": "p3834-0000"}}
    provider, _ = make_provider(board=board)
    identity = await provider.identity()
    assert identity is not None
    assert identity["hardware"]["Module"] == ""
    caps = await provider.capabilities()
    assert caps["family"] == "p3834"


@pytest.mark.parametrize(
    ("p_number", "expected"),
    [
        ("p3767-0005", "p3767"),
        ("p3701-0004", "p3701"),
        ("p3834-0008", "p3834"),
        ("P3767-0005", "p3767"),  # case-insensitive
        ("p3834-0000", "p3834"),  # Thor T4000: unknown Module, known family
        ("", None),
        (None, None),
        ("gb10", None),  # DGX Spark has no P-Number family
    ],
)
def test_detect_family(p_number: object, expected: str | None) -> None:
    assert detect_family(p_number) == expected


# ------------------------------------------------------------ capabilities --


async def test_capabilities_controls_models_amber_and_family() -> None:
    provider, _ = make_provider(
        board=RECORDED_BOARD,
        gpu=RECORDED_GPU,
        nvpmodel=FakeNvpModel(["MAXN", "MAXN SUPER", "7W"], [True, True, False]),
        jetson_clocks=FakeJetsonClocks(True),
        fan=RECORDED_FAN,
    )
    caps = await provider.capabilities()
    assert caps["controls"] == ["nvpmodel", "jetson_clocks", "fan"]
    assert caps["family"] == "p3767"
    assert caps["gpu_available"] is True
    assert caps["jetson_clocks"] is True
    assert caps["nvpmodel_models"] == [
        {"id": 0, "name": "MAXN", "requires_reboot": False},
        {"id": 1, "name": "MAXN SUPER", "requires_reboot": False},
        {"id": 2, "name": "7W", "requires_reboot": True},  # amber: mask differs
    ]


async def test_capabilities_without_controls() -> None:
    provider, _ = make_provider(board={"hardware": {"P-Number": "p9999-0000"}}, gpu={})
    caps = await provider.capabilities()
    assert caps["controls"] == []
    assert caps["family"] is None
    assert caps["gpu_available"] is False
    assert caps["jetson_clocks"] is None
    assert caps["nvpmodel_models"] == []


def build_gpu_devfreq_tree(
    root: Path, nodes: dict[str, list[int]], ceilings_mhz: dict[str, int] | None = None
) -> str:
    """``devfreq_dir`` fixture: node names -> MHz steps, files in raw Hz scale.

    ``ceilings_mhz`` adds the per-node ``max_freq`` file — the mode cap the
    probe learns the default from.
    """
    ceilings_mhz = ceilings_mhz or {}
    devfreq = root / "devfreq"
    for name, steps in nodes.items():
        node = devfreq / name
        node.mkdir(parents=True)
        (node / "available_frequencies").write_text(
            " ".join(str(step * 1_000_000) for step in steps) + "\n", encoding="ascii"
        )
        if name in ceilings_mhz:
            (node / "max_freq").write_text(
                str(ceilings_mhz[name] * 1_000_000) + "\n", encoding="ascii"
            )
    return str(devfreq)


async def test_capabilities_gpu_clock_advertised_from_devfreq_ladder(tmp_path: Path) -> None:
    """v2 advert: the family's curated presets + the probed mode default."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path, {"170000000.gpu": [306, 918, 1020, 1300], "gpu-nvd-0": [1300, 1692]}
    )
    provider = JTopyProvider(FakeJtop(board=RECORDED_BOARD), devfreq_dir=devfreq)
    caps = await provider.capabilities()
    assert "gpu_clock" in caps["controls"]
    assert caps["gpu_clock"] == {
        "presets_mhz": [408, 612],  # the p3767 curated table — never the ladder
        "default_mhz": 1692,  # no max_freq readable: the ladder top stands in
        "mechanism": "devfreq",
    }


async def test_capabilities_gpu_clock_default_from_max_freq(tmp_path: Path) -> None:
    """The mode default is the devfreq ``max_freq`` read before any cap."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": [306, 408, 612, 918, 1300]},
        ceilings_mhz={"170000000.gpu": 612},
    )
    provider = JTopyProvider(FakeJtop(board=RECORDED_BOARD), devfreq_dir=devfreq)
    caps = await provider.capabilities()
    assert caps["gpu_clock"] == {
        "presets_mhz": [408, 612],
        "default_mhz": 612,
        "mechanism": "devfreq",
    }


async def test_capabilities_gpu_clock_absent_without_devfreq_nodes(tmp_path: Path) -> None:
    provider = JTopyProvider(
        FakeJtop(board=RECORDED_BOARD), devfreq_dir=str(tmp_path / "absent-devfreq")
    )
    caps = await provider.capabilities()
    assert "gpu_clock" not in caps["controls"]
    assert "gpu_clock" not in caps  # the sub-dict rides the advert only


async def test_capabilities_gpu_clock_not_advertised_without_known_family(tmp_path: Path) -> None:
    """The probe mirrors the control's family gate: no family, no ceiling."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 1300]})
    provider = JTopyProvider(
        FakeJtop(board={"hardware": {"P-Number": "p9999-0000"}}), devfreq_dir=devfreq
    )
    caps = await provider.capabilities()
    assert "gpu_clock" not in caps["controls"]
    assert caps["family"] is None


# ------------------------------------------------ lifecycle & failure modes --


async def test_graceful_jtop_exception_marks_provider_unready() -> None:
    client = FakeJtop(board=RECORDED_BOARD)
    client.start_error = FakeJtopError("The jtop.service is not active.")
    provider = JTopyProvider(client)
    # identity falls through to the fallback chain (device-tree/DMI)
    assert await provider.identity() is None
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["cpu"])
    assert excinfo.value.code == "provider_down"
    assert excinfo.value.retryable is True
    assert client.start_calls == 1
    # cooldown: repeated polls must not storm the dead socket
    with pytest.raises(ProviderError):
        await provider.snapshot(["cpu"])
    assert client.start_calls == 1
    assert provider.ready is False


async def test_reconnects_after_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jtop_providers, "RETRY_COOLDOWN_SECONDS", 0.0)
    client = FakeJtop(cpu=RECORDED_CPU)
    client.start_error = FakeJtopError("Mismatch version jtop service")
    provider = JTopyProvider(client)
    with pytest.raises(ProviderError):
        await provider.snapshot(["cpu"])
    client.start_error = None  # jtop.service came back
    data = await provider.snapshot(["cpu"])
    assert data["cpu"]["total"]["user"] == 8.0
    assert client.start_calls == 2
    assert provider.ready is True


async def test_lost_connection_raises_instead_of_freezing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jtop_providers, "RETRY_COOLDOWN_SECONDS", 0.0)
    client = FakeJtop(cpu=RECORDED_CPU)
    provider = JTopyProvider(client)
    assert "cpu" in await provider.snapshot(["cpu"])
    # reader thread died: jtop stores the error and re-raises it on ok()
    client.ok_error = FakeJtopError("Lost connection with jtop server")
    with pytest.raises(ProviderError) as excinfo:
        await provider.snapshot(["cpu"])
    assert excinfo.value.code == "provider_down"
    assert provider.ready is False  # stale values must not be served as fresh
    client.ok_error = None
    data = await provider.snapshot(["cpu"])  # fresh client, fresh data
    assert data["cpu"]["cores"]["0"]["user"] == 5.0


async def test_dead_service_gates_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """identity() runs the liveness gate — dead jtop never serves stale board."""
    monkeypatch.setattr(jtop_providers, "RETRY_COOLDOWN_SECONDS", 0.0)
    client = FakeJtop(board=RECORDED_BOARD)
    provider = JTopyProvider(client, devfreq_dir=ABSENT_DEVFREQ_DIR)
    assert await provider.identity() is not None
    client.ok_error = FakeJtopError("Lost connection with jtop server")
    assert await provider.identity() is None
    assert provider.ready is False
    # service came back -> fresh client/start, identity resolves again
    client.ok_error = None
    assert await provider.identity() is not None
    assert client.start_calls == 2


async def test_dead_service_gates_capabilities_and_reconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """capabilities() throws provider_down on a dead reader; no stale controls."""
    monkeypatch.setattr(jtop_providers, "RETRY_COOLDOWN_SECONDS", 0.0)
    client = FakeJtop(board=RECORDED_BOARD, gpu=RECORDED_GPU)
    provider = JTopyProvider(client, devfreq_dir=ABSENT_DEVFREQ_DIR)
    assert (await provider.capabilities())["family"] == "p3767"
    client.ok_error = FakeJtopError("Lost connection with jtop server")
    with pytest.raises(ProviderError) as excinfo:
        await provider.capabilities()
    assert excinfo.value.code == "provider_down"
    assert provider.ready is False
    client.ok_error = None
    caps = await provider.capabilities()
    assert caps["family"] == "p3767"
    assert client.start_calls == 2


# ------------------------------------------------------- registry wiring ----


async def test_section_kill_one_bad_collector_others_intact() -> None:
    client = FakeJtop(
        stats=RECORDED_STATS,
        cpu=RECORDED_CPU,
        gpu=RECORDED_GPU,
        memory=RECORDED_MEMORY,
        temperature=RECORDED_TEMPERATURE,
        power=RuntimeError("INA3221 read exploded"),
        fan=RECORDED_FAN,
        engine=RECORDED_ENGINES,
        disk=RECORDED_DISK,
        board=RECORDED_BOARD,
        processes=RECORDED_PROCESSES,
    )
    registry = ProviderRegistry([JTopyProvider(client)])
    data, errors = await registry.snapshot(list(SECTIONS))
    assert set(errors) == {"power"}
    assert errors["power"]["code"] == "section_error"
    assert data["power"] is None
    intact = ("cpu", "gpu", "memory", "temperature", "fan", "engines", "disk", "stats", "board")
    for section in intact:
        assert data[section] is not None


async def test_registry_snapshot_errors_when_provider_unready() -> None:
    client = FakeJtop(cpu=RECORDED_CPU)
    client.start_error = FakeJtopError("socket missing")
    registry = ProviderRegistry([JTopyProvider(client)])
    data, errors = await registry.snapshot(["cpu"])
    assert data["cpu"] is None
    assert errors["cpu"]["code"] == "provider_down"
    assert errors["cpu"]["retryable"] is True


async def test_registry_probe_merges_provider_capabilities() -> None:
    provider, _ = make_provider(
        board=RECORDED_BOARD,
        gpu=RECORDED_GPU,
        fan=RECORDED_FAN,
        nvpmodel=FakeNvpModel(["MAXN"], [True]),
    )
    registry = ProviderRegistry([provider])
    caps = await registry.probe()
    assert caps["providers"] == ["jtop"]
    assert caps["controls"] == ["nvpmodel", "fan"]
    assert caps["nvpmodel_models"] == [{"id": 0, "name": "MAXN", "requires_reboot": False}]
    assert caps["gpu_available"] is True  # provider-specific keys pass through
    assert caps["family"] == "p3767"


async def test_registry_probe_skips_unready_provider() -> None:
    client = FakeJtop()
    client.start_error = FakeJtopError("socket missing")
    registry = ProviderRegistry([JTopyProvider(client)])
    caps = await registry.probe()
    assert caps["providers"] == []  # unready jtop does not claim presence


async def test_stub_registry_capabilities_keys_unchanged() -> None:
    # backward compat: stub-only registries keep exactly the 3 aggregate keys
    registry = ProviderRegistry([StubProvider("stub-jtop")])
    caps = await registry.probe()
    assert set(caps) == {"providers", "controls", "nvpmodel_models"}


class _FakeJtopClass:
    """Minimal ``jtop.jtop`` stand-in for import-wiring tests."""

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def ok(self, _spin: bool = False) -> bool:
        return True


class _FakeSparkClass:
    """Minimal ``SparkProvider`` stand-in."""

    @property
    def name(self) -> str:
        return "spark"


class _JtopModule(types.ModuleType):
    """ModuleType with declared attrs — mypy strict attr-defined on fakes."""

    jtop: Any
    JtopException: type[Exception]


class _SparkModule(types.ModuleType):
    SparkProvider: Any


def _install_fake_jtop_module(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_module = _JtopModule("jtop")
    fake_module.jtop = _FakeJtopClass
    fake_module.JtopException = FakeJtopError
    monkeypatch.setitem(sys.modules, "jtop", fake_module)


@pytest.mark.parametrize(
    ("release_text", "expected"),
    [
        ('DGX_NAME="DGX Spark"\n', True),
        ('DG_NAME="typo alternative"\n', False),
    ],
)
def test_dgx_spark_host_regex_requires_dgx_name(
    monkeypatch: pytest.MonkeyPatch, release_text: str, expected: bool
) -> None:
    class _FakePath:
        def __init__(self, value: str) -> None:
            self._value = value

        def read_text(self, encoding: str | None = None, errors: str | None = None) -> str:
            _ = (encoding, errors)
            if self._value == "/etc/dgx-release":
                return release_text
            raise OSError

    monkeypatch.setattr(providers_module, "Path", _FakePath)
    assert providers_module._dgx_spark_host() is expected


def test_default_registry_prefers_jtop_when_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_jtop_module(monkeypatch)
    assert default_registry().providers == ("jtop",)


def test_default_registry_threads_sampling_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_jtop_module(monkeypatch)
    provider = default_registry(interval=2.5).chain[0]
    assert provider._interval == 2.5


def test_default_registry_threads_include_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_jtop_module(monkeypatch)
    assert default_registry().chain[0]._include_processes is False
    assert default_registry(include_processes=True).chain[0]._include_processes is True


def test_default_registry_jtop_wins_over_spark(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_jtop_module(monkeypatch)
    spark_module = _SparkModule("jolt_agent.providers.spark_provider")
    spark_module.SparkProvider = _FakeSparkClass
    monkeypatch.setitem(sys.modules, "jolt_agent.providers.spark_provider", spark_module)
    assert default_registry().providers == ("jtop",)


def test_default_registry_uses_spark_when_jtop_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "jtop", None)  # import raises ImportError
    spark_module = _SparkModule("jolt_agent.providers.spark_provider")
    spark_module.SparkProvider = _FakeSparkClass
    monkeypatch.setitem(sys.modules, "jolt_agent.providers.spark_provider", spark_module)
    assert default_registry().providers == ("spark",)


def test_default_registry_stub_fallback_when_nothing_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # CI reality: neither jtop nor a spark_provider module is importable
    monkeypatch.setitem(sys.modules, "jtop", None)
    monkeypatch.setitem(sys.modules, "jolt_agent.providers.spark_provider", None)
    assert default_registry().providers == ("stub-jtop", "stub-spark")


async def test_jtop_client_constructed_with_floored_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[float] = []

    class RecordingJtopClass:
        def __init__(self, interval: float = 1.0) -> None:
            created.append(interval)

        def start(self) -> None:
            return None

        def ok(self, _spin: bool = False) -> bool:
            return True

    fake_module = _JtopModule("jtop")
    fake_module.jtop = RecordingJtopClass
    fake_module.JtopException = FakeJtopError
    monkeypatch.setitem(sys.modules, "jtop", fake_module)
    provider = JTopyProvider(interval=0.1)
    # the fake serves no sections — the read fails, but construction happened
    with pytest.raises(ProviderError):
        await provider.snapshot(["cpu"])
    assert created == [0.5]  # jtop MIN_INTERVAL floor honoured


async def test_stats_section_survives_malformed_engines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """jtop 7.2.2 regression guard: the JP group's VIC ships ``{"load": ...}``
    with no ``online``/``cur`` and the property's own ``engine['online']``
    KeyError-kills ``stats`` (uptime included). The collector degrades to
    the defensive rebuild instead of section_error; a healthy property
    still wins as the passthrough."""
    malformed_engine = {
        "gpu": {"GPU": {"online": True, "cur": 1300500}},
        "JP": {"VIC": {"load": 0.0}},
    }

    class BrokenStatsClient(FakeJtop):
        """stats property raises exactly like jtop 7.2.2 on the Orin."""

        @property
        def stats(self) -> dict[str, int]:
            raise KeyError("online")

    class _Nvp:
        name = "30W"

    uptime_file = tmp_path / "uptime"
    uptime_file.write_text("123.45 0.0\n", encoding="ascii")
    monkeypatch.setattr(jtop_providers, "PROC_UPTIME_PATH", str(uptime_file))
    provider = JTopyProvider(
        BrokenStatsClient(
            engine=malformed_engine,
            # the control flags ride the rebuild too — the Orin fallback
            # must carry what the passthrough would have (the switch
            # reads stats.jetson_clocks; a flagless rebuild = false UI)
            jetson_clocks=True,
            nvpmodel=_Nvp(),
        ),
        devfreq_dir=ABSENT_DEVFREQ_DIR,
    )
    stats = (await provider.snapshot(["stats"]))["stats"]
    assert stats["GPU"] == 1300500  # healthy engines survive
    assert "VIC" not in stats  # malformed entry omitted, not crash
    assert stats["uptime"] > 0  # /proc/uptime fallback carries the field
    assert stats["jetson_clocks"] == "ON"  # the switch's flag, parity w/ passthrough
    assert stats["nvp model"] == "30W"
    json.dumps(stats)


async def test_engine_load_actmon_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """host1x actmon backs the load column where jtop 7.x serves none.

    jtop-served loads win; the overlay only fills ``None`` loads, matches
    case-insensitively, clamps to 0..100, and no-ops without the tree.
    """
    actmon = tmp_path / "actmon"
    for name, raw in {"nvdec": "170", "vic": "10000", "nvenc": "-5"}.items():
        d = actmon / name / "module0"
        d.mkdir(parents=True)
        (d / "usage").write_text(f"{raw}\n")
    monkeypatch.setattr(jtop_providers, "ENGINE_ACTMON_DIR", str(actmon))

    provider, _ = make_provider(engine=RECORDED_ENGINES)
    engines = (await provider.snapshot(["engines"]))["engines"]
    # NVDEC: None from jtop -> 17.0 permille-scaled; VIC keeps jtop's 4.0;
    # APE/2D have no actmon node -> stay None; NVENC offline (dropped).
    assert engines["NVDEC"]["load"] == 17.0
    assert engines["VIC"]["load"] == 4.0
    assert engines["APE"]["load"] is None
    assert engines["2D"]["load"] is None
    json.dumps(engines)


async def test_engine_load_clamps_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clamp branches: over-1000-permille and negative counts.

    A dedicated ONLINE fixture (the recorded set's NVENC is offline and
    would be dropped before the clamp could speak).
    """
    actmon = tmp_path / "actmon"
    for name, raw in {"nvdec": "10000", "nvenc": "-5"}.items():
        d = actmon / name / "module0"
        d.mkdir(parents=True)
        (d / "usage").write_text(f"{raw}\n")
    monkeypatch.setattr(jtop_providers, "ENGINE_ACTMON_DIR", str(actmon))

    engines_raw = {
        "GP": {
            "NVDEC": {"online": True, "min": 0, "max": 1, "cur": 1},
            "NVENC": {"online": True, "min": 0, "max": 1, "cur": 1},
        }
    }
    provider, _ = make_provider(engine=engines_raw)
    engines = (await provider.snapshot(["engines"]))["engines"]
    assert engines["NVDEC"]["load"] == 100.0
    assert engines["NVENC"]["load"] == 0.0


async def test_engine_load_overlay_absent_tree_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jtop_providers, "ENGINE_ACTMON_DIR", "/nonexistent/actmon")
    provider, _ = make_provider(engine=RECORDED_ENGINES)
    engines = (await provider.snapshot(["engines"]))["engines"]
    assert engines["NVDEC"]["load"] is None
    assert engines["VIC"]["load"] == 4.0


async def test_health_cache_ttl_bounded_by_requested_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Long agent interval must not serve health data older than ~1 s."""
    seen: list[float | None] = []

    def fake_collect(max_age: float | None = None) -> dict[str, Any]:
        seen.append(max_age)
        return {}

    monkeypatch.setattr(jtop_providers, "collect", fake_collect)
    provider = JTopyProvider(FakeJtop(), interval=10.0, devfreq_dir=ABSENT_DEVFREQ_DIR)
    provider._read_section(FakeJtop(), "health")
    assert seen and seen[0] is not None and seen[0] <= 0.9

    short = JTopyProvider(FakeJtop(), interval=0.5, devfreq_dir=ABSENT_DEVFREQ_DIR)
    short._read_section(FakeJtop(), "health")
    assert seen[1] is not None and seen[1] <= 0.45
