# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Unit tests: the control service against a fake executor seam.

No real systemctl/pkcheck/dbus/sysfs in CI — every privileged action is an
arg-list recorded by :class:`FakeExecutor`; sysfs discovery reads tmp_path
trees through the injectable dirs. Covers the acceptance list:
amber reboot flag, jc-bounce exact order, idempotency window, polkit-absent
degradation, 409 concurrency, drop-caches note, capability gating matrix,
and the no-shell hardening guard.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from jolt_agent import control as control_module
from jolt_agent.binaries import PKCHECK_BIN, SUDO_BIN, SYSTEMCTL_BIN
from jolt_agent.control import (
    DROP_CACHES_HELPER,
    EXEC_TIMEOUT,
    HWMON_DIR,
    JETSON_CLOCKS_BIN,
    NVFANCONTROL_CONF,
    NVFANCONTROL_STATUS,
    NVPMODEL_BIN,
    THERMAL_DIR,
    ControlError,
    ControlService,
    DropCachesRunner,
    ExecResult,
    FanRungProvider,
    IdempotencyCache,
    SubprocessExecutor,
    allowed_controls,
    apply_nvfan_default_profile,
    decode_nvfan_default_profile,
    decode_nvfan_profiles,
    parse_reclaimed_kib,
)
from jolt_agent.providers import ProviderRegistry, StubProvider

Handler = Callable[[list[str]], Awaitable[ExecResult]]

# --------------------------------------------------------------------------
# Capability shapes (matrix)
# --------------------------------------------------------------------------

ORIN_CAPS: dict[str, Any] = {
    "providers": ["stub-jtop"],
    "controls": ["nvpmodel", "jetson_clocks", "fan"],
    "nvpmodel_models": [
        {"id": 0, "name": "POWER_MAXN", "requires_reboot": False},
        {"id": 1, "name": "POWER_MODE_15W", "requires_reboot": True},
    ],
    "family": "p3767",
    "jetson_clocks": False,
    "gpu_available": True,
}

SPARK_CAPS: dict[str, Any] = {
    "providers": ["stub-spark"],
    "controls": ["power", "drop_caches"],
    "nvpmodel_models": [],
    "family": "dgx-spark",
}

SPARK_SUSPEND_CAPS: dict[str, Any] = {
    **SPARK_CAPS,
    "controls": ["power", "drop_caches", "suspend"],
}

UNKNOWN_CAPS: dict[str, Any] = {
    "providers": ["stub-jtop", "stub-spark"],
    "controls": [],
    "nvpmodel_models": [],
}

# gpu_clock capability shapes (contract v2): the Jetson advert carries the
# family's curated presets + the probed mode default (the devfreq max_freq
# read before any cap — 1300 here, the MAXN mode); the Spark advert carries
# the curated smi presets + the driver application clock as the default.
ORIN_GPU_CLOCK_CAPS: dict[str, Any] = {
    **ORIN_CAPS,
    "controls": [*ORIN_CAPS["controls"], "gpu_clock"],
    "gpu_clock": {
        "presets_mhz": [408, 612],
        "default_mhz": 1300,
        "mechanism": "devfreq",
    },
}

SPARK_GPU_CLOCK_CAPS: dict[str, Any] = {
    **SPARK_CAPS,
    "controls": [*SPARK_CAPS["controls"], "gpu_clock"],
    "gpu_clock": {
        "presets_mhz": [1400, 1800, 2100, 2200],
        "default_mhz": 2418,
        "mechanism": "smi",
    },
}

NVFANCONF_SAMPLE = """<FAN 0>
FAN_PROFILE quiet {
FAN_TEMP 50000
}
FAN_PROFILE cool {
FAN_TEMP 40000
}
FAN_DEFAULT_PROFILE full_speed
"""


# --------------------------------------------------------------------------
# Seams
# --------------------------------------------------------------------------


class FakeExecutor:
    """Recording executor; results scriptable via handler.

    When ``max_freq`` is supplied it also emulates the GPU devfreq sysfs side
    effects of ``jetson_clocks`` / ``nvpmodel``: ``jetson_clocks`` start lifts
    every clock to the ladder top, ``--restore`` and ``nvpmodel -m`` rewrite
    the mode ceiling, and a ``tee .../max_freq`` write lands the ceiling. Tests
    that assert capture-then-cap ordering must use this emulation so a fake
    that never rewrites ``max_freq`` cannot mask a stale learned default.
    """

    def __init__(
        self,
        handler: Handler | None = None,
        *,
        max_freq: Path | None = None,
        ladder_top_hz: int = 1_300_000_000,
        mode_hz: int = 408_000_000,
    ) -> None:
        self.calls: list[tuple[list[str], str | None, float]] = []
        self._handler = handler
        self._max_freq = max_freq
        self._ladder_top_hz = ladder_top_hz
        self._mode_hz = mode_hz

    def _emulate_sysfs(self, command: list[str], stdin: str | None) -> None:
        if self._max_freq is None:
            return
        if command[-1].endswith("max_freq") and stdin is not None:
            self._max_freq.write_text(stdin.strip() + "\n", encoding="ascii")
        elif command == [SUDO_BIN, "-n", JETSON_CLOCKS_BIN]:
            self._max_freq.write_text(f"{self._ladder_top_hz}\n", encoding="ascii")
        elif (
            command[:4] == [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore"]
            or NVPMODEL_BIN in command
        ):
            self._max_freq.write_text(f"{self._mode_hz}\n", encoding="ascii")

    async def run(
        self, command: Sequence[str], *, stdin: str | None = None, timeout: float = EXEC_TIMEOUT
    ) -> ExecResult:
        recorded = list(command)
        self.calls.append((recorded, stdin, timeout))
        self._emulate_sysfs(recorded, stdin)
        if self._handler is not None:
            return await self._handler(recorded)
        return ExecResult(0)

    def commands(self) -> list[list[str]]:
        return [command for command, _, _ in self.calls]


class CapsStub(StubProvider):
    """StubProvider whose capability probe returns a fixed dict."""

    def __init__(self, provider_name: str, caps: dict[str, Any]) -> None:
        super().__init__(provider_name)
        self._caps = caps

    async def capabilities(self) -> dict[str, Any]:
        return dict(self._caps)


async def build_service(
    state_dir: Path,
    caps: dict[str, Any],
    executor: FakeExecutor,
    *,
    hwmon_dir: str = HWMON_DIR,
    thermal_dir: str = THERMAL_DIR,
    nvfancontrol_conf: str = NVFANCONTROL_CONF,
    nvfancontrol_status: str | None = None,
    mem_sleep_path: str | None = None,
    devfreq_dir: str | None = None,
    uptime_reader: Callable[[], float] | None = None,
    pid: int | None = None,
    drop_runner: DropCachesRunner | None = None,
    fan_rung: FanRungProvider | None = None,
    euid: Callable[[], int] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> ControlService:
    """Probed registry + service wired to the fake executor and tmp device trees.

    ``mem_sleep_path`` defaults to an absent path under ``state_dir`` so the
    suspend probe is deterministic on any machine; ``devfreq_dir`` likewise
    (the gpu_clock apply must never scan the CI machine's real devfreq).
    """
    registry = ProviderRegistry([CapsStub("stub-jtop", caps)])
    await registry.probe()
    return ControlService(
        registry,
        state_dir,
        executor=executor,
        hwmon_dir=hwmon_dir,
        thermal_dir=thermal_dir,
        nvfancontrol_conf=nvfancontrol_conf,
        nvfancontrol_status=nvfancontrol_status,
        mem_sleep_path=mem_sleep_path
        if mem_sleep_path is not None
        else str(state_dir / "absent-mem-sleep"),
        devfreq_dir=devfreq_dir if devfreq_dir is not None else str(state_dir / "absent-devfreq"),
        uptime_reader=uptime_reader,
        pid=pid,
        drop_runner=drop_runner,
        fan_rung=fan_rung,
        euid=euid,
        which=which,
    )


def build_gpu_devfreq_tree(
    tmp_path: Path, nodes: dict[str, list[int]], ceilings_mhz: dict[str, int] | None = None
) -> str:
    """``devfreq_dir`` fixture: node names -> MHz steps, files in raw Hz scale.

    ``ceilings_mhz`` adds the per-node ``max_freq`` file — the mode cap the
    capture-then-cap hooks learn the mode default from.
    """
    ceilings_mhz = ceilings_mhz or {}
    devfreq = tmp_path / "devfreq"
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


def build_fan_tree(tmp_path: Path, policy: str = "step_wise\n") -> tuple[Path, Path, Path]:
    """(hwmon_dir, thermal_dir, nvfancontrol_conf) fixture trees.

    hwmon0 carries pwm1/pwm2 (channels) plus pwm1_enable (never a channel);
    thermal_zone0 is fan-driven (cdev type ``pwm-fan``), thermal_zone1 is a
    CPU throttling zone and must never be touched.
    """
    hwmon = tmp_path / "hwmon"
    node = hwmon / "hwmon0"
    node.mkdir(parents=True)
    for name, value in (("name", "pwmfan"), ("pwm1", "0"), ("pwm2", "0"), ("pwm1_enable", "1")):
        (node / name).write_text(value, encoding="ascii")

    thermal = tmp_path / "thermal"
    for zone_name, cdev_type in (("thermal_zone0", "pwm-fan"), ("thermal_zone1", "x86_scpi")):
        zone = thermal / zone_name
        (zone / "cdev0").mkdir(parents=True)
        (zone / "policy").write_text(policy, encoding="ascii")
        (zone / "cdev0" / "type").write_text(cdev_type, encoding="ascii")

    conf = tmp_path / "nvfancontrol.conf"
    conf.write_text(NVFANCONF_SAMPLE, encoding="ascii")
    return hwmon, thermal, conf


def _pin_local_rung(
    present: set[str] | frozenset[str] = frozenset({"sudo", "systemctl"}),
) -> dict[str, Any]:
    """Deterministic local-rung seams for the fan tests.

    The ladder's euid/which probes default to the real process; pinning
    them keeps the asserted executor sequences identical on a root CI
    runner (where root-direct writes would bypass the executor) and on a
    machine without sudo/systemctl.
    """
    return {
        "euid": lambda: 1000,  # non-root: the sudo rung is the write path
        "which": lambda name: name if Path(name).name in present else None,
    }


# --------------------------------------------------------------------------
# Capability gating matrix (pure function + service level)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("caps", "expected"),
    [
        (
            ORIN_CAPS,
            {"power", "drop_caches", "nvpmodel", "jetson_clocks", "fan", "suspend"},
        ),
        ({"family": "p3701", "controls": ["fan"]}, {"power", "drop_caches", "fan", "suspend"}),
        (SPARK_CAPS, {"power", "drop_caches"}),
        (SPARK_SUSPEND_CAPS, {"power", "drop_caches", "suspend"}),
        (UNKNOWN_CAPS, {"power", "drop_caches"}),
        ({}, {"power", "drop_caches"}),
        # gpu_clock: offered when probed, on both the Jetson and Spark paths
        (
            ORIN_GPU_CLOCK_CAPS,
            {"power", "drop_caches", "nvpmodel", "jetson_clocks", "fan", "gpu_clock", "suspend"},
        ),
        (
            {**SPARK_SUSPEND_CAPS, "controls": [*SPARK_SUSPEND_CAPS["controls"], "gpu_clock"]},
            {"power", "drop_caches", "suspend", "gpu_clock"},
        ),
        # the family gate wins: a probed name on an unknown board is never offered
        ({**UNKNOWN_CAPS, "controls": ["gpu_clock"]}, {"power", "drop_caches"}),
    ],
)
def test_allowed_controls_matrix(caps: dict[str, Any], expected: set[str]) -> None:
    """Unknown board => power+drop_caches only (/  unverified path)."""
    assert allowed_controls(caps) == frozenset(expected)


async def test_gated_controls_are_rejected_without_touching_devices(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, UNKNOWN_CAPS, executor)
    for control, request in (
        ("nvpmodel", {"id": 0}),
        ("jetson_clocks", {"enabled": True}),
        ("fan", {"mode": "speed", "value": 50}),
    ):
        with pytest.raises(ControlError) as excinfo:
            await service.execute(control, request)
        assert excinfo.value.status == 403
        assert excinfo.value.code == "capability_not_supported"
    assert executor.calls == []


async def test_jetson_family_without_probed_controls_is_gated(state_dir: Path) -> None:
    caps = {"family": "p3767", "controls": [], "nvpmodel_models": []}
    executor = FakeExecutor()
    service = await build_service(state_dir, caps, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("nvpmodel", {"id": 0})
    assert excinfo.value.status == 403
    # power/drop_caches stay universal on every family
    payload = await service.execute("power", {"action": "reboot"})
    assert payload["accepted"] is True


# --------------------------------------------------------------------------
# nvpmodel: bounce sequence, YES pipe, amber flag
# --------------------------------------------------------------------------


async def test_nvpmodel_bounce_sequence_exact_order(state_dir: Path) -> None:
    """jc off (restore) -> mode -> restore, only while jc active + baseline stored."""
    caps = {**ORIN_CAPS, "jetson_clocks": True}
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(state_dir, caps, executor)

    payload = await service.execute("nvpmodel", {"id": 1}, request_id="req-1")

    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)],
        [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "1"],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
    ]
    # the reboot-prompt pipe: jtop feeds "YES" into the confirmation prompt
    assert executor.calls[1][1] == "YES\n"
    assert payload["requires_reboot"] is True  # amber flag from the model list
    assert payload["jetson_clocks_bounced"] is True
    assert payload["request_id"] == "req-1"


async def test_nvpmodel_without_active_jc_does_not_bounce(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    payload = await service.execute("nvpmodel", {"id": 0})

    assert executor.commands() == [[SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"]]
    assert payload["requires_reboot"] is False
    assert payload["jetson_clocks_bounced"] is False


async def test_nvpmodel_bounce_needs_stored_baseline(state_dir: Path) -> None:
    caps = {**ORIN_CAPS, "jetson_clocks": True}  # no l4t_dfs.conf on disk
    executor = FakeExecutor()
    service = await build_service(state_dir, caps, executor)

    await service.execute("nvpmodel", {"id": 0})

    assert executor.commands() == [[SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"]]


@pytest.mark.parametrize("payload", [{}, {"id": "0"}, {"id": 99}, {"name": "NOPE"}, {"id": True}])
async def test_nvpmodel_bad_requests_are_400(state_dir: Path, payload: dict[str, Any]) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("nvpmodel", payload)
    assert excinfo.value.status == 400
    assert executor.calls == []


async def test_nvpmodel_resolves_name_to_mode(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    payload = await service.execute("nvpmodel", {"name": "POWER_MODE_15W"})

    assert payload["id"] == 1
    assert payload["requires_reboot"] is True


async def test_nvpmodel_error_output_is_exec_failed(state_dir: Path) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            return ExecResult(0, stdout="NVPM WARN: something\nNVPM ERROR: bad mode\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, ORIN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("nvpmodel", {"id": 0})
    assert excinfo.value.status == 502
    assert excinfo.value.code == "exec_failed"


# --------------------------------------------------------------------------
# jetson_clocks: store-then-start, restore, boot persistence
# --------------------------------------------------------------------------


async def test_jetson_clocks_enable_stores_baseline_then_starts(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    payload = await service.execute("jetson_clocks", {"enabled": True})

    store = str(state_dir / "l4t_dfs.conf")
    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--store", store],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
    ]
    assert payload["enabled"] is True
    assert payload["applies_after_s"] == 60  # jtop CONFIG_DEFAULT_DELAY semantics


async def test_jetson_clocks_enable_skips_store_when_baseline_exists(state_dir: Path) -> None:
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    await service.execute("jetson_clocks", {"enabled": True})

    assert executor.commands() == [[SUDO_BIN, "-n", JETSON_CLOCKS_BIN]]


async def test_jetson_clocks_disable_restores_baseline(state_dir: Path) -> None:
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    await service.execute("jetson_clocks", {"enabled": False})

    assert executor.commands() == [[SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)]]


async def test_jetson_clocks_disable_without_baseline_conflicts(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("jetson_clocks", {"enabled": False})
    assert excinfo.value.status == 409
    assert excinfo.value.code == "state_conflict"
    assert executor.calls == []


@pytest.mark.parametrize("payload", [{"enabled": "yes"}, {}, {"enabled": True, "boot": "on"}])
async def test_jetson_clocks_bad_requests_are_400(state_dir: Path, payload: dict[str, Any]) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("jetson_clocks", payload)
    assert excinfo.value.status == 400
    assert executor.calls == []


async def test_jetson_clocks_boot_flag_persists_via_config_file(state_dir: Path) -> None:
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)

    payload = await service.execute("jetson_clocks", {"enabled": True, "boot": True})

    assert payload["boot"] is True and payload["applies_after_s"] == 60
    flag_path = state_dir / "jetson_clocks_boot.json"
    assert flag_path.is_file()
    flag = json.loads(flag_path.read_text(encoding="utf-8"))
    assert flag["enabled"] is True
    assert flag["applies_after_s"] == 60

    await service.execute("jetson_clocks", {"enabled": True, "boot": False})
    flag = json.loads(flag_path.read_text(encoding="utf-8"))
    assert flag["enabled"] is False  # clearing the flag persists too


# --------------------------------------------------------------------------
# Boot persistence application: once per boot via the startup hook
# --------------------------------------------------------------------------


def write_boot_flag(state_dir: Path, **overrides: object) -> Path:
    """Seed ``jetson_clocks_boot.json``; returns the flag path."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "jetson_clocks_boot.json"
    path.write_text(
        json.dumps({"enabled": True, "applies_after_s": 0, **overrides}), encoding="utf-8"
    )
    return path


async def test_boot_apply_runs_jc_and_stamps_boot(state_dir: Path) -> None:
    """Post-reboot state: baseline stored, flag enabled, uptime past the window."""
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    flag = write_boot_flag(state_dir)
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor, uptime_reader=lambda: 120.0)

    applied = await service.apply_jetson_clocks_boot()

    assert applied is True
    assert executor.commands() == [[SUDO_BIN, "-n", JETSON_CLOCKS_BIN]]  # start only
    flag_state = json.loads(flag.read_text(encoding="utf-8"))
    assert flag_state["applied_uptime"] == 120.0
    assert flag_state["enabled"] is True  # the flag itself survives


async def test_boot_apply_skips_within_same_boot(state_dir: Path) -> None:
    """An agent restart after the applied boot must not re-apply (no loop)."""
    flag = write_boot_flag(state_dir, applied_uptime=60.0)
    before = flag.read_text(encoding="utf-8")
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor, uptime_reader=lambda: 300.0)

    assert await service.apply_jetson_clocks_boot() is False
    assert executor.calls == []
    assert flag.read_text(encoding="utf-8") == before  # stamp untouched


async def test_boot_apply_reapplies_after_uptime_reset(state_dir: Path) -> None:
    """A real reboot (uptime reset below the stamp) applies again."""
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_boot_flag(state_dir, applied_uptime=300.0)
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor, uptime_reader=lambda: 5.0)

    assert await service.apply_jetson_clocks_boot() is True
    assert executor.commands() == [[SUDO_BIN, "-n", JETSON_CLOCKS_BIN]]


async def test_boot_apply_disabled_or_absent_flag_is_noop(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor, uptime_reader=lambda: 120.0)
    assert await service.apply_jetson_clocks_boot() is False  # no file at all

    flag = write_boot_flag(state_dir, enabled=False)
    before = flag.read_text(encoding="utf-8")
    assert await service.apply_jetson_clocks_boot() is False
    assert executor.calls == []
    assert flag.read_text(encoding="utf-8") == before


async def test_boot_apply_waits_out_applies_after_window(state_dir: Path) -> None:
    """The apply lands only once ``applies_after_s`` has passed since boot."""
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_boot_flag(state_dir, applies_after_s=0.2)
    reads = iter([0.0, 0.25])  # first read: inside the window; after sleep: past it
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor, uptime_reader=lambda: next(reads))

    assert await service.apply_jetson_clocks_boot() is True
    assert executor.commands() == [[SUDO_BIN, "-n", JETSON_CLOCKS_BIN]]


async def test_boot_apply_gated_control_is_best_effort(state_dir: Path) -> None:
    """A family without the jc control (slow-jtop 403) logs, never raises."""
    write_boot_flag(state_dir)
    executor = FakeExecutor()
    service = await build_service(state_dir, SPARK_CAPS, executor, uptime_reader=lambda: 120.0)

    assert await service.apply_jetson_clocks_boot() is False
    assert executor.calls == []


# --------------------------------------------------------------------------
# fan: manual sequence, profile reversal, validation
# --------------------------------------------------------------------------


async def test_fan_manual_sequence_stop_user_space_pwm(state_dir: Path, tmp_path: Path) -> None:
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    executor = FakeExecutor()  # default rc 0: is-active says active -> stop runs
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    payload = await service.execute("fan", {"mode": "speed", "value": 50})

    fan_zone = thermal / "thermal_zone0"
    assert executor.commands() == [
        [SYSTEMCTL_BIN, "is-active", "nvfancontrol.service"],
        [SYSTEMCTL_BIN, "stop", "nvfancontrol"],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(fan_zone / "policy")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(hwmon / "hwmon0" / "pwm1")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(hwmon / "hwmon0" / "pwm2")],
    ]
    # governor value + PWM duty (50% of 255 = 127); pwm1_enable never written
    assert executor.calls[2][1] == "user_space"
    assert executor.calls[3][1] == "127"
    assert executor.calls[4][1] == "127"
    # the CPU throttling zone was never touched
    assert str(thermal / "thermal_zone1") not in " ".join(map(str, executor.commands()))
    state = json.loads((state_dir / "fan.json").read_text(encoding="utf-8"))
    assert state["profile"] == "manual"
    assert state["speed"] == 50
    assert state["zones"] == {str(fan_zone): "step_wise"}
    assert payload["mode"] == "speed" and payload["value"] == 50


async def test_fan_manual_skips_stop_when_nvfancontrol_inactive(
    state_dir: Path, tmp_path: Path
) -> None:
    hwmon, thermal, conf = build_fan_tree(tmp_path)

    async def handler(command: list[str]) -> ExecResult:
        if command[:2] == [SYSTEMCTL_BIN, "is-active"]:
            return ExecResult(3, stdout="inactive\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    await service.execute("fan", {"mode": "speed", "value": 100})

    assert executor.commands() == [
        [SYSTEMCTL_BIN, "is-active", "nvfancontrol.service"],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(thermal / "thermal_zone0" / "policy")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(hwmon / "hwmon0" / "pwm1")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(hwmon / "hwmon0" / "pwm2")],
    ]
    assert executor.calls[2][1] == "255"  # 100% duty


@pytest.mark.parametrize(("value", "expected_duty"), [(0, "0"), (50, "127"), (100, "255")])
async def test_fan_manual_duty_conversion(
    state_dir: Path, tmp_path: Path, value: int, expected_duty: str
) -> None:
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    await service.execute("fan", {"mode": "speed", "value": value})

    duties = [stdin for command, stdin, _ in executor.calls if command[-1].endswith("pwm1")]
    assert duties == [expected_duty]


async def test_fan_profile_restores_governor_and_restarts(state_dir: Path, tmp_path: Path) -> None:
    """Profile change reverses manual: governor back, config default rewritten, service started."""
    hwmon, thermal, conf = build_fan_tree(tmp_path, policy="user_space\n")
    fan_zone = thermal / "thermal_zone0"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "fan.json").write_text(
        json.dumps({"profile": "manual", "speed": 80, "zones": {str(fan_zone): "step_wise"}}),
        encoding="utf-8",
    )
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    payload = await service.execute("fan", {"mode": "profile", "value": "quiet"})

    assert executor.commands() == [
        [SYSTEMCTL_BIN, "is-active", "nvfancontrol.service"],
        [SYSTEMCTL_BIN, "stop", "nvfancontrol"],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(fan_zone / "policy")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(conf)],
        [SUDO_BIN, "-n", "/usr/bin/rm", "-f", NVFANCONTROL_STATUS],
        [SYSTEMCTL_BIN, "start", "nvfancontrol"],
    ]
    assert executor.calls[2][1] == "step_wise"  # governor restored
    assert "FAN_DEFAULT_PROFILE quiet" in (executor.calls[3][1] or "")
    state = json.loads((state_dir / "fan.json").read_text(encoding="utf-8"))
    assert state["profile"] == "quiet" and state["speed"] is None
    assert payload["mode"] == "profile" and payload["value"] == "quiet"


async def test_fan_profile_unknown_or_unconfigurable(state_dir: Path, tmp_path: Path) -> None:
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", {"mode": "profile", "value": "ultra"})
    assert excinfo.value.status == 400
    assert executor.calls == []  # validation happens before any device touch

    missing = await build_service(
        state_dir,
        ORIN_CAPS,
        FakeExecutor(),
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(tmp_path / "absent.conf"),
    )
    with pytest.raises(ControlError) as excinfo:
        await missing.execute("fan", {"mode": "profile", "value": "quiet"})
    assert excinfo.value.status == 409


async def test_fan_without_channels_is_unavailable(state_dir: Path, tmp_path: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(
        state_dir, ORIN_CAPS, executor, hwmon_dir=str(tmp_path / "absent-hwmon")
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", {"mode": "speed", "value": 50})
    assert excinfo.value.status == 503
    assert executor.calls == []  # discovery fails before any privileged action


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "speed", "value": 150},
        {"mode": "speed", "value": "fast"},
        {"mode": "speed"},
        {"mode": "profile", "value": ""},
        {"mode": "bogus", "value": 1},
        {},
    ],
)
async def test_fan_bad_requests_are_400(state_dir: Path, payload: dict[str, Any]) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", payload)
    assert excinfo.value.status == 400
    assert executor.calls == []


async def test_fan_default_mode_resolves_conf_default(state_dir: Path, tmp_path: Path) -> None:
    """Fan-off: ``mode: default`` resolves FAN_DEFAULT_PROFILE at runtime
    and applies it through the normal profile path."""
    hwmon, thermal, conf = build_fan_tree(tmp_path, policy="user_space\n")
    conf.write_text(
        NVFANCONF_SAMPLE.replace("FAN_DEFAULT_PROFILE full_speed", "FAN_DEFAULT_PROFILE cool"),
        encoding="ascii",
    )
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    payload = await service.execute("fan", {"mode": "default"})

    assert payload["mode"] == "default"
    # the conf write carries the resolved default (same value — idempotent)
    conf_writes = [
        stdin
        for command, stdin, _ in executor.calls
        if command[:3] == [SUDO_BIN, "-n", "/usr/bin/tee"]
        and command[-1] == str(conf)
        and stdin is not None
    ]
    assert conf_writes and "FAN_DEFAULT_PROFILE cool" in conf_writes[0]
    state = json.loads((state_dir / "fan.json").read_text(encoding="utf-8"))
    assert state["profile"] == "cool"


async def test_fan_default_needs_a_resolvable_conf(state_dir: Path, tmp_path: Path) -> None:
    """Absent conf / missing FAN_DEFAULT_PROFILE line -> typed 409, no touch."""
    hwmon, thermal, _conf = build_fan_tree(tmp_path)
    missing = await build_service(
        state_dir,
        ORIN_CAPS,
        FakeExecutor(),
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(tmp_path / "absent.conf"),
    )
    with pytest.raises(ControlError) as excinfo:
        await missing.execute("fan", {"mode": "default"})
    assert excinfo.value.status == 409

    conf = tmp_path / "nvfancontrol.conf"
    conf.write_text("FAN_PROFILE quiet {\nFAN_TEMP 50000\n}\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", {"mode": "default"})
    assert excinfo.value.status == 409
    assert "FAN_DEFAULT_PROFILE" in excinfo.value.message
    assert executor.calls == []  # resolution happens before any device touch


def test_decode_nvfan_default_profile() -> None:
    assert decode_nvfan_default_profile(NVFANCONF_SAMPLE) == "full_speed"
    assert decode_nvfan_default_profile("FAN_PROFILE quiet {\n}\n") is None


# ---------------------------------------------------------- fan ladder --


class RecordingFanRung:
    """A ``FanRungProvider`` stub recording the rung-(a) commands."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, object]] = []
        self._error = error

    async def set_fan_profile(self, profile: str) -> None:
        self.calls.append(("profile", profile))
        if self._error is not None:
            raise self._error

    async def set_fan_speed(self, speed: float) -> None:
        self.calls.append(("speed", speed))
        if self._error is not None:
            raise self._error


async def test_fan_profile_prefers_the_jtop_service_rung(state_dir: Path, tmp_path: Path) -> None:
    """Rung (a) first: the queued service command IS the apply — the local
    privileged mechanisms never run."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    rung = RecordingFanRung()
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        fan_rung=rung,
    )

    payload = await service.execute("fan", {"mode": "profile", "value": "cool"})

    assert rung.calls == [("profile", "cool")]
    assert executor.calls == []  # no sudo/systemctl in the agent's environment
    state = json.loads((state_dir / "fan.json").read_text(encoding="utf-8"))
    assert state["profile"] == "cool" and state["speed"] is None
    assert payload["mode"] == "profile" and payload["value"] == "cool"


async def test_fan_speed_and_default_prefer_the_jtop_service_rung(
    state_dir: Path, tmp_path: Path
) -> None:
    """Speed and the default mode ride the same rung (the default keeps
    its runtime conf resolution)."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    conf.write_text(
        NVFANCONF_SAMPLE.replace("FAN_DEFAULT_PROFILE full_speed", "FAN_DEFAULT_PROFILE cool"),
        encoding="ascii",
    )
    rung = RecordingFanRung()
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        fan_rung=rung,
    )

    await service.execute("fan", {"mode": "speed", "value": 40})
    await service.execute("fan", {"mode": "default"})

    assert rung.calls == [("speed", 40.0), ("profile", "cool")]
    assert executor.calls == []


async def test_fan_rung_failure_falls_through_to_the_local_rung(
    state_dir: Path, tmp_path: Path
) -> None:
    """A dead service climbs down: the local systemd path runs untouched."""
    hwmon, thermal, conf = build_fan_tree(tmp_path, policy="user_space\n")
    rung = RecordingFanRung(error=RuntimeError("jtop connection lost"))
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        fan_rung=rung,
        **_pin_local_rung(),
    )

    payload = await service.execute("fan", {"mode": "profile", "value": "quiet"})

    assert rung.calls == [("profile", "quiet")]  # attempted, failed
    assert executor.commands() == [
        [SYSTEMCTL_BIN, "is-active", "nvfancontrol.service"],
        [SYSTEMCTL_BIN, "stop", "nvfancontrol"],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(thermal / "thermal_zone0" / "policy")],
        [SUDO_BIN, "-n", "/usr/bin/tee", str(conf)],
        [SUDO_BIN, "-n", "/usr/bin/rm", "-f", NVFANCONTROL_STATUS],
        [SYSTEMCTL_BIN, "start", "nvfancontrol"],
    ]
    assert payload["mode"] == "profile"


async def test_fan_no_rung_available_is_typed_fan_unavailable(
    state_dir: Path, tmp_path: Path
) -> None:
    """Rung (c): no provider, no root, no sudo, no systemctl — a typed
    ``fan_unavailable`` 503 listing every rung's honest reason."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)  # default policy: no governor write needed
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        euid=lambda: 1000,  # not root: the direct rung never applies
        which=lambda _: None,  # no sudo, no systemctl
    )

    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", {"mode": "profile", "value": "quiet"})

    assert excinfo.value.status == 503
    assert excinfo.value.code == "fan_unavailable"
    for reason in (
        "no jtop service provider registered",
        "systemctl not installed",
        "sudo is not installed",
    ):
        assert reason in excinfo.value.message
    assert executor.calls == []  # no write rung existed — nothing reached the device


async def test_fan_local_rung_root_direct_needs_no_sudo_or_systemctl(
    state_dir: Path, tmp_path: Path
) -> None:
    """The container-honest outcome: a root agent with a writable conf and
    no systemd applies the profile through direct writes — zero executor
    calls, conf + state carry the change."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        euid=lambda: 0,  # root: the direct write rung applies
        which=lambda _: None,  # no sudo, no systemctl installed
    )

    payload = await service.execute("fan", {"mode": "profile", "value": "quiet"})

    assert payload["mode"] == "profile"
    assert executor.calls == []  # nothing went through the executor at all
    assert "FAN_DEFAULT_PROFILE quiet" in conf.read_text(encoding="ascii")
    state = json.loads((state_dir / "fan.json").read_text(encoding="utf-8"))
    assert state["profile"] == "quiet" and state["speed"] is None


# --------------------------------------------------------------------------
# power: pkcheck precheck, multiple-sessions fallback, suspend gate
# --------------------------------------------------------------------------


async def test_power_poweroff_precheck_then_systemctl(state_dir: Path) -> None:
    executor = FakeExecutor()  # every probe rc 0: authorized
    service = await build_service(state_dir, SPARK_CAPS, executor, pid=4242)

    payload = await service.execute("power", {"action": "poweroff"})

    assert executor.commands() == [
        [PKCHECK_BIN, "--action-id", "org.freedesktop.login1.power-off", "--process", "4242"],
        [SYSTEMCTL_BIN, "poweroff"],
    ]
    assert payload["action"] == "poweroff"
    assert payload["accepted"] is True and payload["journal_id"]


async def test_power_polkit_denied_blocks_execution(state_dir: Path) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if command[0] == PKCHECK_BIN:
            return ExecResult(1)
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, SPARK_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("power", {"action": "reboot"})
    assert excinfo.value.status == 403
    assert excinfo.value.code == "polkit_denied"
    assert not any(command[0] == SYSTEMCTL_BIN for command in executor.commands())


async def test_power_multiple_sessions_variant_fallback(state_dir: Path) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if command[0] == PKCHECK_BIN:
            # plain action denied, -multiple-sessions authorized (mandatory variant)
            return ExecResult(0 if command[2].endswith("-multiple-sessions") else 1)
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, SPARK_CAPS, executor)

    await service.execute("power", {"action": "reboot"})

    assert [SYSTEMCTL_BIN, "reboot"] in executor.commands()


async def test_power_polkit_absent_degrades_cleanly(state_dir: Path) -> None:
    """No pkcheck binary => executor raises exec_unavailable => clean 503, no crash."""

    async def handler(command: list[str]) -> ExecResult:
        if command[0] == PKCHECK_BIN:
            raise ControlError(503, "exec_unavailable", "command unavailable: pkcheck")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, SPARK_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("power", {"action": "poweroff"})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "exec_unavailable"
    assert not any(command[0] == SYSTEMCTL_BIN for command in executor.commands())


async def test_suspend_gated_on_mem_sleep_probe(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_CAPS, executor)  # mem_sleep absent
    with pytest.raises(ControlError) as excinfo:
        await service.execute("power", {"action": "suspend"})
    assert excinfo.value.status == 403
    assert "mem_sleep" in excinfo.value.message
    assert not any(command[0] == SYSTEMCTL_BIN for command in executor.commands())

    mem_sleep = state_dir / "mem_sleep"
    mem_sleep.parent.mkdir(parents=True, exist_ok=True)
    mem_sleep.write_text("[s2idle] deep\n", encoding="ascii")
    gated = await build_service(state_dir, ORIN_CAPS, executor, mem_sleep_path=str(mem_sleep))
    await gated.execute("power", {"action": "suspend"})
    assert [SYSTEMCTL_BIN, "suspend"] in executor.commands()


async def test_suspend_family_gating(state_dir: Path) -> None:
    """Unknown board: suspend not offered at all; spark: only when probed."""
    executor = FakeExecutor()
    unknown = await build_service(state_dir, UNKNOWN_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await unknown.execute("power", {"action": "suspend"})
    assert excinfo.value.status == 403
    assert excinfo.value.code == "capability_not_supported"

    spark_plain = await build_service(state_dir, SPARK_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await spark_plain.execute("power", {"action": "suspend"})
    assert excinfo.value.code == "capability_not_supported"


@pytest.mark.parametrize("payload", [{}, {"action": "hibernate"}, {"action": 3}])
async def test_power_bad_requests_are_400(state_dir: Path, payload: dict[str, Any]) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, SPARK_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("power", payload)
    assert excinfo.value.status == 400
    assert executor.calls == []


# --------------------------------------------------------------------------
# drop_caches: execution ladder (root-direct / sudo / typed unavailable)
# --------------------------------------------------------------------------


def sudo_runner(executor: FakeExecutor, drop: Path, *, euid: int = 1000) -> DropCachesRunner:
    """A runner pinned to the sudo rung: non-root euid, sudo present."""
    return DropCachesRunner(
        executor,
        euid=lambda: euid,
        which=lambda _name: SUDO_BIN,
        drop_path=str(drop),
    )


async def test_drop_caches_sudo_success_returns_reclaimed_kib_and_note(
    state_dir: Path, tmp_path: Path
) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(0, stdout="4096\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(
        state_dir,
        SPARK_CAPS,
        executor,
        drop_runner=sudo_runner(executor, tmp_path / "drop"),
    )

    payload = await service.execute("drop_caches", {})

    assert executor.commands() == [[SUDO_BIN, "-n", DROP_CACHES_HELPER]]  # argument-free
    assert payload["helper"] == "sudo"
    assert payload["reclaimed_kib"] == 4096
    note = str(payload["note"])
    assert "page cache" in note.lower()
    assert "not freed" in note.lower()  # the honesty requirement


async def test_drop_caches_reclaimed_is_best_effort(state_dir: Path, tmp_path: Path) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(0, stdout="")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(
        state_dir,
        SPARK_CAPS,
        executor,
        drop_runner=sudo_runner(executor, tmp_path / "drop"),
    )
    payload = await service.execute("drop_caches", {})
    assert payload["reclaimed_kib"] is None  # unparsable -> null, never a fake zero


async def test_drop_caches_root_direct_success(state_dir: Path, tmp_path: Path) -> None:
    """Rung 1: euid 0 writes the proc switch itself — no subprocess at all."""
    drop = tmp_path / "drop_caches"
    drop.write_text("0", encoding="ascii")
    readings = iter(
        [
            "Cached: 1000 kB\nSReclaimable: 500 kB\nMemFree: 1 kB\n",
            "Cached: 100 kB\nSReclaimable: 50 kB\nMemFree: 900 kB\n",
        ]
    )
    executor = FakeExecutor()
    runner = DropCachesRunner(
        executor,
        euid=lambda: 0,
        which=lambda _name: None,  # never consulted on success
        drop_path=str(drop),
        meminfo_reader=lambda: next(readings),
    )
    service = await build_service(state_dir, SPARK_CAPS, executor, drop_runner=runner)

    payload = await service.execute("drop_caches", {})

    assert executor.calls == []  # root-direct: no exec at all
    assert payload["helper"] == "direct"
    assert payload["reclaimed_kib"] == 1350  # (1000+500) - (100+50)
    assert drop.read_text(encoding="ascii") == "3\n"


async def test_drop_caches_root_direct_failure_falls_through(state_dir: Path) -> None:
    """Rung 1 OSError (e.g. read-only mount) + no sudo -> typed 503, both reasons."""
    executor = FakeExecutor()
    runner = DropCachesRunner(
        executor,
        euid=lambda: 0,
        which=lambda _name: None,
        drop_path="/nonexistent-dir/drop_caches",  # FileNotFoundError
    )
    service = await build_service(state_dir, SPARK_CAPS, executor, drop_runner=runner)

    with pytest.raises(ControlError) as excinfo:
        await service.execute("drop_caches", {})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "drop_caches_unavailable"
    assert "direct root write" in excinfo.value.message
    assert "sudo is not installed" in excinfo.value.message
    assert executor.calls == []


async def test_drop_caches_sudo_auth_denied_is_typed_unavailable(
    state_dir: Path, tmp_path: Path
) -> None:
    """sudo's own rejection (no NOPASSWD) is a mechanism gap, never exec_failed."""

    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(1, stderr="sudo: a password is required\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(
        state_dir,
        SPARK_CAPS,
        executor,
        drop_runner=sudo_runner(executor, tmp_path / "drop"),
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("drop_caches", {})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "drop_caches_unavailable"
    assert "NOPASSWD sudoers rule" in excinfo.value.message


async def test_drop_caches_sudo_helper_failure_is_exec_failed(
    state_dir: Path, tmp_path: Path
) -> None:
    """A genuine helper failure keeps the 502 exec_failed taxonomy."""

    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(1, stderr="sync: I/O error\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(
        state_dir,
        SPARK_CAPS,
        executor,
        drop_runner=sudo_runner(executor, tmp_path / "drop"),
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("drop_caches", {})
    assert excinfo.value.status == 502
    assert excinfo.value.code == "exec_failed"
    assert "jolt-drop-caches failed" in excinfo.value.message


def test_parse_reclaimed_kib_parsing() -> None:
    assert parse_reclaimed_kib("4096\n") == 4096
    assert parse_reclaimed_kib("  12  \nextra\n") == 12
    assert parse_reclaimed_kib("") is None
    assert parse_reclaimed_kib("garbage") is None


# --------------------------------------------------------------------------
# gpu_clock: curated presets, clamp-to-mode-cap, restore-default, smi lock,
# persistence + migration, boot re-apply, capture-then-cap hooks
# --------------------------------------------------------------------------

# The full L4T-documented AGX Orin devfreq ladder (the 11 official rungs).
ORIN_FULL_LADDER_MHZ = [306, 408, 510, 612, 714, 816, 918, 1020, 1122, 1224, 1300]


def write_gpu_clock_state(state_dir: Path, **overrides: object) -> Path:
    """Seed ``gpu_clock.json``; returns the state path."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "gpu_clock.json"
    seed: dict[str, object] = {
        "mhz": 1020,
        "applied_mhz": 1020,
        "default_mhz": 1300,
        **overrides,
    }
    path.write_text(json.dumps(seed), encoding="utf-8")
    return path


async def test_gpu_clock_devfreq_cap_snaps_to_step_and_writes_raw(
    state_dir: Path, tmp_path: Path
) -> None:
    """The request snaps down to the ladder; the RAW devfreq value is written."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    payload = await service.execute("gpu_clock", {"mhz": 1100}, request_id="req-gc")

    assert executor.commands() == [
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"]
    ]
    assert executor.calls[0][1] == "1020000000"  # realized 1020 MHz, raw Hz scale
    assert payload["accepted"] is True
    assert payload["control"] == "gpu_clock"
    assert payload["requested_mhz"] == 1100
    assert payload["applied_mhz"] == 1020  # the REALIZED step, not the request
    assert payload["mechanism"] == "devfreq"
    assert "mode_limited" not in payload  # the cap (1300) did not bind
    assert payload["request_id"] == "req-gc"
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["mhz"] == 1100 and state["applied_mhz"] == 1020 and state["updated"]
    assert state["default_mhz"] == 1300  # the law carries the learned default


async def test_gpu_clock_devfreq_clamps_to_mode_cap_and_flags_it(
    state_dir: Path, tmp_path: Path
) -> None:
    """A preset above the current mode's cap clamps to it; ``mode_limited`` says so."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ})
    weak_mode = {
        **ORIN_GPU_CLOCK_CAPS,
        "gpu_clock": {**ORIN_GPU_CLOCK_CAPS["gpu_clock"], "default_mhz": 612},
    }
    executor = FakeExecutor()
    service = await build_service(state_dir, weak_mode, executor, devfreq_dir=devfreq)

    payload = await service.execute("gpu_clock", {"mhz": 1122})

    assert executor.calls[0][1] == "612000000"  # the cap binds: min(1122, 612)
    assert payload["requested_mhz"] == 1122
    assert payload["applied_mhz"] == 612
    assert payload["mode_limited"] is True
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["mhz"] == 1122 and state["applied_mhz"] == 612 and state["default_mhz"] == 612


async def test_gpu_clock_devfreq_writes_every_gpu_node(state_dir: Path, tmp_path: Path) -> None:
    """All ``*gpu*`` devfreq nodes get the same realized write; others never do."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": [306, 918, 1020, 1122, 1300], "gpu-nvd-0": [918, 1300]},
    )
    (Path(devfreq) / "cpu@0").mkdir()  # a non-GPU node is never written
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    payload = await service.execute("gpu_clock", {"mhz": 2200})

    assert executor.commands() == [
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/gpu-nvd-0/max_freq"],
    ]
    assert [stdin for _, stdin, _ in executor.calls] == ["1300000000", "1300000000"]
    assert payload["applied_mhz"] == 1300  # above the ladder top: snaps down
    assert payload["mode_limited"] is True  # and above the mode default: the cap binds
    assert str(Path(devfreq) / "cpu@0") not in " ".join(map(str, executor.commands()))


async def test_gpu_clock_devfreq_restore_writes_mode_default_not_ladder_top(
    state_dir: Path, tmp_path: Path
) -> None:
    """Restore (``null``): the MODE DEFAULT goes back on ``max_freq`` — never
    the ladder top, which would override the power mode's cap. The ack and
    the persisted law report ``applied_mhz: null`` — "at default"."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ})
    weak_mode = {
        **ORIN_GPU_CLOCK_CAPS,
        "gpu_clock": {**ORIN_GPU_CLOCK_CAPS["gpu_clock"], "default_mhz": 612},
    }
    executor = FakeExecutor()
    service = await build_service(state_dir, weak_mode, executor, devfreq_dir=devfreq)

    payload = await service.execute("gpu_clock", {"mhz": None})

    assert executor.calls[0][1] == "612000000"  # the learned mode max, verbatim
    assert payload["requested_mhz"] is None and payload["applied_mhz"] is None
    assert "mode_limited" not in payload
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["mhz"] is None and state["applied_mhz"] is None
    assert state["default_mhz"] == 612


async def test_gpu_clock_devfreq_below_lowest_step_is_400(state_dir: Path, tmp_path: Path) -> None:
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1300]})
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("gpu_clock", {"mhz": 10})
    assert excinfo.value.status == 400
    assert "below the lowest available step" in excinfo.value.message
    assert executor.calls == []


async def test_gpu_clock_smi_lock_then_unlock(state_dir: Path) -> None:
    """Spark: ``-lgc 0,<mhz>`` caps (no snap — any MHz is legal), ``-rgc``
    restores the driver default; both ride the sudo seam with the sudoers path."""
    executor = FakeExecutor()
    service = await build_service(state_dir, SPARK_GPU_CLOCK_CAPS, executor)

    capped = await service.execute("gpu_clock", {"mhz": 2200})
    assert executor.commands() == [[SUDO_BIN, "-n", "/usr/bin/nvidia-smi", "-lgc", "0,2200"]]
    assert capped["requested_mhz"] == 2200
    assert capped["applied_mhz"] == 2200 and capped["mechanism"] == "smi"
    assert "mode_limited" not in capped  # 2200 < the 2418 application clock

    reset = await service.execute("gpu_clock", {"mhz": None})
    assert executor.commands() == [
        [SUDO_BIN, "-n", "/usr/bin/nvidia-smi", "-lgc", "0,2200"],
        [SUDO_BIN, "-n", "/usr/bin/nvidia-smi", "-rgc"],
    ]
    assert reset["requested_mhz"] is None and reset["applied_mhz"] is None
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["mhz"] is None and state["applied_mhz"] is None
    assert state["default_mhz"] == 2418


async def test_gpu_clock_smi_clamps_above_mode_default(state_dir: Path) -> None:
    """A raw request above the driver application clock clamps to it."""
    executor = FakeExecutor()
    service = await build_service(state_dir, SPARK_GPU_CLOCK_CAPS, executor)

    payload = await service.execute("gpu_clock", {"mhz": 2600})

    assert executor.commands() == [[SUDO_BIN, "-n", "/usr/bin/nvidia-smi", "-lgc", "0,2418"]]
    assert payload["applied_mhz"] == 2418
    assert payload["mode_limited"] is True


async def test_gpu_clock_mode_default_unknown_is_typed_503(state_dir: Path) -> None:
    """Mechanism advertised but no default anywhere: typed 503, never a guess."""
    caps = {
        **SPARK_CAPS,
        "controls": [*SPARK_CAPS["controls"], "gpu_clock"],
        "gpu_clock": {"presets_mhz": [1400, 1800], "mechanism": "smi"},
    }
    executor = FakeExecutor()
    service = await build_service(state_dir, caps, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("gpu_clock", {"mhz": 1800})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "gpu_clock_unavailable"
    assert "default_mhz" in excinfo.value.message
    assert executor.calls == []


@pytest.mark.parametrize(
    "payload", [{}, {"mhz": "2200"}, {"mhz": True}, {"mhz": 2200.5}, {"mhz": 0}, {"mhz": -5}]
)
async def test_gpu_clock_bad_requests_are_400(state_dir: Path, payload: dict[str, Any]) -> None:
    executor = FakeExecutor()
    service = await build_service(state_dir, SPARK_GPU_CLOCK_CAPS, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("gpu_clock", payload)
    assert excinfo.value.status == 400
    assert executor.calls == []


async def test_gpu_clock_without_probed_mechanism_is_typed_503(state_dir: Path) -> None:
    """The advertised name without the capability sub-dict: typed 503, never a crash."""
    caps = {**SPARK_CAPS, "controls": [*SPARK_CAPS["controls"], "gpu_clock"]}
    executor = FakeExecutor()
    service = await build_service(state_dir, caps, executor)
    with pytest.raises(ControlError) as excinfo:
        await service.execute("gpu_clock", {"mhz": 2200})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "gpu_clock_unavailable"
    assert executor.calls == []


async def test_gpu_clock_devfreq_without_readable_steps_is_typed_503(
    state_dir: Path, tmp_path: Path
) -> None:
    """Hardware drifted under the advert: no readable ladder -> typed 503."""
    devfreq = tmp_path / "devfreq"
    (devfreq / "170000000.gpu").mkdir(parents=True)  # node without available_frequencies
    executor = FakeExecutor()
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=str(devfreq)
    )
    with pytest.raises(ControlError) as excinfo:
        await service.execute("gpu_clock", {"mhz": 900})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "gpu_clock_unavailable"
    assert executor.calls == []


async def test_gpu_clock_mhz_serves_the_applied_ceiling(state_dir: Path, tmp_path: Path) -> None:
    """The stats serve key: int once applied, null when the GPU stands at
    its default (never capped, or restored)."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)
    assert await service.gpu_clock_mhz() is None  # never applied: at default
    await service.execute("gpu_clock", {"mhz": 1100})
    assert await service.gpu_clock_mhz() == 1020
    await service.execute("gpu_clock", {"mhz": None})
    assert await service.gpu_clock_mhz() is None  # restored: at default


async def test_gpu_clock_boot_apply_reapplies_and_stamps_boot(
    state_dir: Path, tmp_path: Path
) -> None:
    """Post-reboot state: the persisted ceiling goes back on, stamped."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    state = write_gpu_clock_state(state_dir)
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_GPU_CLOCK_CAPS,
        executor,
        devfreq_dir=devfreq,
        uptime_reader=lambda: 120.0,
    )

    assert await service.apply_gpu_clock_boot() is True
    assert executor.commands() == [
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"]
    ]
    assert executor.calls[0][1] == "1020000000"
    stamped = json.loads(state.read_text(encoding="utf-8"))
    assert stamped["applied_uptime"] == 120.0
    assert stamped["mhz"] == 1020  # the ceiling law survives


async def test_gpu_clock_boot_skips_within_same_boot(state_dir: Path) -> None:
    """An agent restart after the applied boot must not re-apply (no loop)."""
    state = write_gpu_clock_state(state_dir, applied_uptime=60.0)
    before = state.read_text(encoding="utf-8")
    executor = FakeExecutor()
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, executor, uptime_reader=lambda: 300.0
    )

    assert await service.apply_gpu_clock_boot() is False
    assert executor.calls == []
    assert state.read_text(encoding="utf-8") == before  # stamp untouched


async def test_gpu_clock_boot_reapplies_after_uptime_reset(state_dir: Path, tmp_path: Path) -> None:
    """A real reboot (uptime reset below the stamp) applies again."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    write_gpu_clock_state(state_dir, applied_uptime=300.0)
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_GPU_CLOCK_CAPS,
        executor,
        devfreq_dir=devfreq,
        uptime_reader=lambda: 5.0,
    )
    assert await service.apply_gpu_clock_boot() is True
    assert executor.calls


async def test_gpu_clock_boot_noop_without_a_persisted_ceiling(state_dir: Path) -> None:
    executor = FakeExecutor()
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, executor, uptime_reader=lambda: 120.0
    )
    assert await service.apply_gpu_clock_boot() is False  # no file at all

    state = write_gpu_clock_state(state_dir, mhz=None, applied_mhz=None)  # persisted restore
    before = state.read_text(encoding="utf-8")
    assert await service.apply_gpu_clock_boot() is False
    assert executor.calls == []
    assert state.read_text(encoding="utf-8") == before


async def test_gpu_clock_boot_migrates_a_state_without_default(
    state_dir: Path, tmp_path: Path
) -> None:
    """A pre-v2 ``gpu_clock.json`` (no ``default_mhz``) re-probes at boot:
    the learned mode default lands in the state — never a guess."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ}, ceilings_mhz={"170000000.gpu": 918}
    )
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "gpu_clock.json"
    state_path.write_text(
        json.dumps({"mhz": 1122, "applied_mhz": 1122}), encoding="utf-8"
    )  # the v1 law: no default_mhz
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_GPU_CLOCK_CAPS,
        executor,
        devfreq_dir=devfreq,
        uptime_reader=lambda: 120.0,
    )

    assert await service.apply_gpu_clock_boot() is True
    assert executor.calls[0][1] == "918000000"  # re-asserted, clamped to the learned default
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["default_mhz"] == 918  # learned from sysfs — not the advert's 1300
    assert state["mhz"] == 1122 and state["applied_mhz"] == 918


async def test_gpu_clock_boot_keeps_default_when_sysfs_echoes_the_ceiling(
    state_dir: Path, tmp_path: Path
) -> None:
    """An agent restart with a ceiling applied: sysfs ``max_freq`` IS the
    ceiling we wrote — it must not poison the learned mode default."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ}, ceilings_mhz={"170000000.gpu": 1020}
    )
    state_path = write_gpu_clock_state(state_dir)  # mhz/applied 1020, default 1300
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_GPU_CLOCK_CAPS,
        executor,
        devfreq_dir=devfreq,
        uptime_reader=lambda: 120.0,
    )

    assert await service.apply_gpu_clock_boot() is True
    assert executor.calls[0][1] == "1020000000"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["default_mhz"] == 1300  # the echo was skipped — the mode max survives


async def test_jetson_clocks_enable_reasserts_the_persisted_ceiling(
    state_dir: Path, tmp_path: Path
) -> None:
    """jc start lifts every clock to max — the persisted ceiling goes back on
    after EVERY jc exec (store, start): uniform rule, no exception list."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": [306, 918, 1020, 1122, 1300]},
        ceilings_mhz={"170000000.gpu": 1300},
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    write_gpu_clock_state(state_dir)
    executor = FakeExecutor(max_freq=max_freq)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    await service.execute("jetson_clocks", {"enabled": True})

    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--store", str(state_dir / "l4t_dfs.conf")],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
    ]
    assert executor.calls[1][1] == "1020000000"
    assert executor.calls[3][1] == "1020000000"
    assert max_freq.read_text(encoding="ascii").strip() == "1020000000"


async def test_nvpmodel_bounce_reasserts_ceiling_after_jc_start(
    state_dir: Path, tmp_path: Path
) -> None:
    """The bounce (restore -> mode -> start) ends with the ceiling re-assert."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": [306, 918, 1020, 1122, 1300]},
        ceilings_mhz={"170000000.gpu": 1300},
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    write_gpu_clock_state(state_dir)
    caps = {**ORIN_GPU_CLOCK_CAPS, "jetson_clocks": True}
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor(max_freq=max_freq, ladder_top_hz=1_300_000_000, mode_hz=1_300_000_000)
    service = await build_service(state_dir, caps, executor, devfreq_dir=devfreq)

    await service.execute("nvpmodel", {"id": 0})

    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
        [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
    ]
    assert max_freq.read_text(encoding="ascii").strip() == "1020000000"


async def test_nvpmodel_bounce_learns_the_new_mode_default_then_reasserts(
    state_dir: Path, tmp_path: Path
) -> None:
    """Capture-then-cap: the mode switch rewrites the devfreq cap; the hook
    re-learns the mode default FIRST, then re-applies the ceiling clamped
    to it (a preset above the new mode's cap realizes the cap)."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ}, ceilings_mhz={"170000000.gpu": 1300}
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    caps = {**ORIN_GPU_CLOCK_CAPS, "jetson_clocks": True}
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918)  # default 1300 (MAXN)

    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            max_freq.write_text("408000000\n", encoding="ascii")  # the mode switch
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, caps, executor, devfreq_dir=devfreq)

    await service.execute("nvpmodel", {"id": 0})

    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
        [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
    ]
    # first re-assert: the old default still stands — 918 goes back on
    assert executor.calls[1][1] == "918000000"
    # second re-assert (after the switch): default learned 408, ceiling clamped
    assert executor.calls[4][1] == "408000000"
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408 and state["applied_mhz"] == 408 and state["mhz"] == 918


async def test_nvpmodel_without_bounce_relearns_and_reasserts(
    state_dir: Path, tmp_path: Path
) -> None:
    """The direct mode switch (no jetson_clocks active) runs the same
    capture-then-cap: the new mode default is learned, the ceiling re-applied."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ}, ceilings_mhz={"170000000.gpu": 1300}
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"

    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            max_freq.write_text("408000000\n", encoding="ascii")
        return ExecResult(0)

    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918)
    executor = FakeExecutor(handler)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    await service.execute("nvpmodel", {"id": 0})

    assert executor.commands() == [
        [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"],
        [SUDO_BIN, "-n", "/usr/bin/tee", f"{devfreq}/170000000.gpu/max_freq"],
    ]
    assert executor.calls[1][1] == "408000000"  # clamped to the re-learned default
    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408 and state["applied_mhz"] == 408 and state["mhz"] == 918


async def test_ceiling_reassert_failure_never_fails_the_host_action(
    state_dir: Path, tmp_path: Path
) -> None:
    """A dead tee rung logs and swallows: the jc action still answers 202."""

    async def handler(command: list[str]) -> ExecResult:
        if "tee" in command:
            return ExecResult(1, stderr="sudo: a password is required\n")
        return ExecResult(0)

    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    write_gpu_clock_state(state_dir)
    executor = FakeExecutor(handler)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    payload = await service.execute("jetson_clocks", {"enabled": True})

    assert payload["accepted"] is True  # never fail the host action over the re-assert


# --------------------------------------------------------------------------
# nvfancontrol conf helpers
# --------------------------------------------------------------------------


def test_nvfanconf_helpers() -> None:
    assert decode_nvfan_profiles(NVFANCONF_SAMPLE) == ["quiet", "cool"]
    new_text, replaced = apply_nvfan_default_profile(NVFANCONF_SAMPLE, "quiet")
    assert replaced is True
    assert "FAN_DEFAULT_PROFILE quiet" in new_text
    assert "full_speed" not in new_text
    _, replaced = apply_nvfan_default_profile("FAN_PROFILE x {\n", "quiet")
    assert replaced is False


# --------------------------------------------------------------------------
# Transition lock (409) + idempotency cache
# --------------------------------------------------------------------------


async def test_transition_in_progress_conflicts_409(state_dir: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            entered.set()
            await release.wait()
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, ORIN_CAPS, executor)

    first = asyncio.create_task(service.execute("nvpmodel", {"id": 0}))
    await entered.wait()
    with pytest.raises(ControlError) as excinfo:
        await service.execute("nvpmodel", {"id": 1})
    assert excinfo.value.status == 409
    assert excinfo.value.code == "state_conflict"
    assert excinfo.value.retryable is True
    release.set()
    await first


async def test_jetson_clocks_conflicts_while_nvpmodel_bounces(state_dir: Path) -> None:
    """The bounce holds the jc lock: a concurrent jc POST must 409, not interleave."""
    caps = {**ORIN_CAPS, "jetson_clocks": True}
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            entered.set()
            await release.wait()
        return ExecResult(0)

    executor = FakeExecutor(handler)
    service = await build_service(state_dir, caps, executor)

    first = asyncio.create_task(service.execute("nvpmodel", {"id": 0}))
    await entered.wait()
    with pytest.raises(ControlError) as excinfo:
        await service.execute("jetson_clocks", {"enabled": True})
    assert excinfo.value.status == 409
    assert excinfo.value.code == "state_conflict"
    release.set()
    await first


def test_idempotency_cache_window_and_scoping() -> None:
    now = [1000.0]
    cache = IdempotencyCache(window=10.0, clock=lambda: now[0])

    assert cache.lookup("fan", "r1") is None
    cache.begin("fan", "r1")
    entry = cache.lookup("fan", "r1")
    assert entry is not None and entry.phase == "running"

    cache.complete("fan", "r1", 202, {"accepted": True, "journal_id": "abc"})
    entry = cache.lookup("fan", "r1")
    assert entry is not None and entry.phase == "done"
    assert entry.status == 202 and entry.payload["journal_id"] == "abc"

    now[0] += 10.1  # window expired -> miss (fresh execution allowed)
    assert cache.lookup("fan", "r1") is None

    cache.begin("power", "r1")
    cache.complete("power", "r1", 202, {})
    assert cache.lookup("fan", "r1") is None  # per-control scoping
    cache.discard("power", "r1")
    assert cache.lookup("power", "r1") is None


def test_idempotency_running_entries_are_pruned() -> None:
    """A crashed handler must not pin a request id forever."""
    now = [0.0]
    cache = IdempotencyCache(window=10.0, clock=lambda: now[0], grace=120.0)
    cache.begin("fan", "stuck")
    now[0] += 121.0
    assert cache.lookup("fan", "stuck") is None


# --------------------------------------------------------------------------
# SubprocessExecutor hardening (real, safe subprocesses only)
# --------------------------------------------------------------------------


async def test_subprocess_executor_runs_arg_lists_and_stdin() -> None:
    executor = SubprocessExecutor()
    result = await executor.run([sys.executable, "-c", "import sys; sys.stdout.write('hi')"])
    assert result.returncode == 0 and result.stdout == "hi"

    result = await executor.run(
        [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
        stdin="yes\n",
    )
    assert result.stdout == "YES\n"

    result = await executor.run([sys.executable, "-c", "import sys; sys.exit(3)"])
    assert result.returncode == 3


async def test_subprocess_executor_timeout_kills_process() -> None:
    executor = SubprocessExecutor()
    with pytest.raises(ControlError) as excinfo:
        await executor.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.2)
    assert excinfo.value.status == 504
    assert excinfo.value.code == "exec_timeout"
    assert excinfo.value.retryable is True


async def test_subprocess_executor_missing_binary_degrades() -> None:
    executor = SubprocessExecutor()
    with pytest.raises(ControlError) as excinfo:
        await executor.run(["jolt-agent-no-such-binary-42"])
    assert excinfo.value.status == 503
    assert excinfo.value.code == "exec_unavailable"


def test_no_shell_true_hardening_guard() -> None:
    """Source-level guard: the control module never uses ``shell=True``."""
    source = inspect.getsource(control_module)
    assert "shell=True" not in source
    assert "os.system" not in source
    assert "shell" not in inspect.getsource(SubprocessExecutor.run).lower()


# --------------------------------------------------------------------------
# T18 regressions: GPU clock mode default vs jc ladder top, state serialization,
# fan profile charset, nvfancontrol status-file removal
# --------------------------------------------------------------------------


class DevfreqSimExecutor(FakeExecutor):
    """Convenience constructor over the shared sysfs-emulating FakeExecutor."""

    def __init__(
        self,
        max_freq: Path,
        *,
        ladder_top_hz: int = 1_300_000_000,
        mode_hz: int = 408_000_000,
    ) -> None:
        super().__init__(max_freq=max_freq, ladder_top_hz=ladder_top_hz, mode_hz=mode_hz)


async def test_jetson_clocks_start_does_not_learn_ladder_top(
    state_dir: Path, tmp_path: Path
) -> None:
    """C9: capture the real mode default before jc start; never learn 1300."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ})
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    max_freq.write_text("408000000\n", encoding="ascii")  # current mode default
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918, default_mhz=1300)
    executor = DevfreqSimExecutor(max_freq)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    await service.execute("jetson_clocks", {"enabled": True})

    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408  # learned BEFORE jc start, not ladder top
    assert state["applied_mhz"] == 408 and state["mhz"] == 918
    tees = [
        stdin
        for command, stdin, _ in executor.calls
        if command[-1].endswith("max_freq") and stdin is not None
    ]
    assert tees and tees[-1].strip() == "408000000"
    assert max_freq.read_text(encoding="ascii").strip() == "408000000"
    assert [SUDO_BIN, "-n", JETSON_CLOCKS_BIN] in executor.commands()


async def test_nvpmodel_bounce_captures_mode_default_before_jc_start(
    state_dir: Path, tmp_path: Path
) -> None:
    """C9 bounce path: mode default after nvpmodel -m survives jc start."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ})
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    max_freq.write_text("1300000000\n", encoding="ascii")
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918, default_mhz=1300)
    caps = {**ORIN_GPU_CLOCK_CAPS, "jetson_clocks": True}
    executor = DevfreqSimExecutor(max_freq)
    service = await build_service(state_dir, caps, executor, devfreq_dir=devfreq)

    await service.execute("nvpmodel", {"id": 0})

    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408
    assert state["mhz"] == 918 and state["applied_mhz"] == 408
    tees = [
        stdin
        for command, stdin, _ in executor.calls
        if command[-1].endswith("max_freq") and stdin is not None
    ]
    assert tees[-1].strip() == "408000000"
    assert max_freq.read_text(encoding="ascii").strip() == "408000000"


async def test_gpu_clock_state_writers_serialized_across_locks(
    state_dir: Path, tmp_path: Path
) -> None:
    """H8: refresh under another family lock cannot lose the apply write."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_FULL_LADDER_MHZ})
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    max_freq.write_text("408000000\n", encoding="ascii")
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918, default_mhz=1300)
    executor = DevfreqSimExecutor(max_freq)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    original = service._gpu_clock_default_from_sysfs

    async def slow(state: dict[str, Any], *, skip_applied_echo: bool = True) -> int | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
        return await original(state, skip_applied_echo=skip_applied_echo)

    service._gpu_clock_default_from_sysfs = slow  # type: ignore[method-assign]
    refresh = asyncio.create_task(service._gpu_clock_refresh_default())
    await started.wait()
    apply = asyncio.create_task(service.execute("gpu_clock", {"mhz": 1020}))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(refresh, apply)

    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408  # apply preserved the freshly learned default
    assert state["mhz"] == 1020 and state["applied_mhz"] == 408
    assert not list(state_dir.glob(".*.tmp"))


@pytest.mark.parametrize(
    "value",
    [
        "quiet\nFAN_DEFAULT_PROFILE evil",
        "quiet cool",
        "quiet\x00",
        "quiet\x07",
        "quiet\n",
        "quiet;rm -rf /",
    ],
)
async def test_fan_profile_rejects_control_and_whitespace_chars(
    state_dir: Path, tmp_path: Path, value: str
) -> None:
    """H23: charset validation rejects injection even with an empty profile list."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    conf.write_text("FAN_DEFAULT_PROFILE full_speed\n", encoding="ascii")  # no profiles
    before = conf.read_text(encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        **_pin_local_rung(),
    )

    with pytest.raises(ControlError) as excinfo:
        await service.execute("fan", {"mode": "profile", "value": value})

    assert excinfo.value.status == 400
    assert executor.calls == []
    assert conf.read_text(encoding="ascii") == before


async def test_fan_profile_change_removes_status_before_restart_root(
    state_dir: Path, tmp_path: Path
) -> None:
    """H24: root-direct ladder removes the cached status file before start."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    status = tmp_path / "status"
    status.write_text("old profile\n", encoding="ascii")
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        nvfancontrol_status=str(status),
        euid=lambda: 0,
        which=lambda name: SYSTEMCTL_BIN if name == SYSTEMCTL_BIN else None,
    )

    await service.execute("fan", {"mode": "profile", "value": "quiet"})

    assert not status.exists()
    commands = executor.commands()
    assert commands == [
        [SYSTEMCTL_BIN, "is-active", "nvfancontrol.service"],
        [SYSTEMCTL_BIN, "stop", "nvfancontrol"],
        [SYSTEMCTL_BIN, "start", "nvfancontrol"],
    ]


async def test_fan_profile_change_removes_status_via_sudo_before_restart(
    state_dir: Path, tmp_path: Path
) -> None:
    """H24: non-root ladder removes status via sudo before systemctl start."""
    hwmon, thermal, conf = build_fan_tree(tmp_path)
    status = str(tmp_path / "status")
    executor = FakeExecutor()
    service = await build_service(
        state_dir,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        nvfancontrol_status=status,
        **_pin_local_rung(),
    )

    await service.execute("fan", {"mode": "profile", "value": "quiet"})

    commands = executor.commands()
    rm = [SUDO_BIN, "-n", "/usr/bin/rm", "-f", status]
    start = [SYSTEMCTL_BIN, "start", "nvfancontrol"]
    assert rm in commands and start in commands
    assert commands.index(rm) < commands.index(start)


async def test_gpu_clock_mhz_serves_from_memory_mirror(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status frames hit the in-memory ceiling mirror; the state file is only
    re-read when its stat token changes (external edit/delete)."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    executor = FakeExecutor()
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)
    await service.execute("gpu_clock", {"mhz": 1100})

    calls = 0
    original = service._read_state

    async def counting(path: Path) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return await original(path)

    monkeypatch.setattr(service, "_read_state", counting)
    assert await service.gpu_clock_mhz() == 1020
    assert await service.gpu_clock_mhz() == 1020
    assert calls == 0  # execute() refreshed the mirror; token matches

    state_path = state_dir / "gpu_clock.json"
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    payload["mhz"] = 918
    payload["applied_mhz"] = 918
    state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")  # new size token
    assert await service.gpu_clock_mhz() == 918
    assert calls == 1

    state_path.unlink()
    assert await service.gpu_clock_mhz() is None
    assert calls == 2


async def test_gpu_clock_rev_bumps_only_when_applied_changes(
    state_dir: Path, tmp_path: Path
) -> None:
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, FakeExecutor(), devfreq_dir=devfreq
    )
    assert service.gpu_clock_rev == 0
    await service.execute("gpu_clock", {"mhz": 1100})  # snaps to 1020
    assert service.gpu_clock_rev == 1
    rev = service.gpu_clock_rev
    await service.execute("gpu_clock", {"mhz": 1100})  # same applied value
    assert service.gpu_clock_rev == rev
    await service.execute("gpu_clock", {"mhz": 918})
    assert service.gpu_clock_rev == rev + 1
    await service.execute("gpu_clock", {"mhz": None})
    assert service.gpu_clock_rev == rev + 2


async def test_gpu_clock_mirror_detects_same_size_same_mtime_rewrite(
    state_dir: Path, tmp_path: Path
) -> None:
    """Token includes inode/ctime: same-size, mtime-restored external edit."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, FakeExecutor(), devfreq_dir=devfreq
    )
    await service.execute("gpu_clock", {"mhz": 918})
    assert await service.gpu_clock_mhz() == 918

    state_path = state_dir / "gpu_clock.json"
    stat_before = state_path.stat()
    token_before = service._gpu_clock_state_token()
    text = state_path.read_text(encoding="utf-8")
    assert '"applied_mhz": 918' in text
    rewritten = text.replace('"applied_mhz": 918', '"applied_mhz": 920')
    assert len(rewritten.encode()) == len(text.encode())
    state_path.write_text(rewritten, encoding="utf-8")
    os.utime(state_path, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))

    token_after = service._gpu_clock_state_token()
    assert token_after != token_before
    assert token_after is not None and token_before is not None
    assert token_after[1] == token_before[1]  # mtime preserved
    assert token_after[3] == token_before[3]  # same size
    assert await service.gpu_clock_mhz() == 920


async def test_gpu_clock_mirror_retries_interleaved_external_write(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer racing between read and stat must not cache stale content."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, FakeExecutor(), devfreq_dir=devfreq
    )
    await service.execute("gpu_clock", {"mhz": 918})
    assert await service.gpu_clock_mhz() == 918

    state_path = state_dir / "gpu_clock.json"
    text = state_path.read_text(encoding="utf-8")
    external = text.replace('"applied_mhz": 918', '"applied_mhz": 920')
    original = service._read_state_raw
    calls = 0

    async def racing_read(path: Path) -> dict[str, Any]:
        nonlocal calls
        data = await original(path)
        calls += 1
        if calls == 1:
            state_path.write_text(external, encoding="utf-8")
        return data

    monkeypatch.setattr(service, "_read_state_raw", racing_read)
    service._gpu_clock_loaded = False
    assert await service.gpu_clock_mhz() == 920
    assert calls == 2


async def test_gpu_clock_write_readback_adopts_racing_external_state(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Write read-back keeps the mirror equal to actual disk state."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    service = await build_service(
        state_dir, ORIN_GPU_CLOCK_CAPS, FakeExecutor(), devfreq_dir=devfreq
    )
    state_path = state_dir / "gpu_clock.json"
    real_write = control_module.atomic_write_text
    external = (
        json.dumps(
            {"mhz": 918, "applied_mhz": 920, "default_mhz": 1300},
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    def racing_write(path: str | Path, content: str, *, encoding: str = "utf-8") -> None:
        real_write(path, content, encoding=encoding)
        if Path(path) == state_path:
            real_write(path, external, encoding=encoding)

    monkeypatch.setattr(control_module, "atomic_write_text", racing_write)
    await service.execute("gpu_clock", {"mhz": 918})
    assert await service.gpu_clock_mhz() == 920
