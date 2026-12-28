# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""T24 regressions: control executor sysfs emulation for jetson_clocks.

The shared FakeExecutor now emulates jetson_clocks/nvpmodel rewriting the GPU
devfreq ``max_freq`` file. These cases pin the capture-then-cap contract on
the paths that were previously invisible to a fake executor that never
changed sysfs: no-baseline enable (store -> start) and disable (--restore).
"""

from __future__ import annotations

import json
from pathlib import Path

from test_control import (
    ORIN_FULL_LADDER_MHZ,
    ORIN_GPU_CLOCK_CAPS,
    FakeExecutor,
    build_gpu_devfreq_tree,
    build_service,
    write_gpu_clock_state,
)

from jolt_agent.binaries import SUDO_BIN
from jolt_agent.control import JETSON_CLOCKS_BIN


async def test_jetson_clocks_enable_without_baseline_sysfs_rewrite(
    state_dir: Path, tmp_path: Path
) -> None:
    """jc start rewriting max_freq to the ladder top must not become the mode default."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": ORIN_FULL_LADDER_MHZ},
        ceilings_mhz={"170000000.gpu": 408},
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918, default_mhz=1300)
    executor = FakeExecutor(max_freq=max_freq, ladder_top_hz=1_300_000_000, mode_hz=408_000_000)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    await service.execute("jetson_clocks", {"enabled": True})

    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 408  # the mode ceiling, not the 1300 ladder top
    assert state["mhz"] == 918 and state["applied_mhz"] == 408
    assert max_freq.read_text(encoding="ascii").strip() == "408000000"
    assert [SUDO_BIN, "-n", JETSON_CLOCKS_BIN] in executor.commands()


async def test_jetson_clocks_disable_restore_sysfs_rewrite(state_dir: Path, tmp_path: Path) -> None:
    """--restore rewriting max_freq re-learns the restored mode default and recaps."""
    devfreq = build_gpu_devfreq_tree(
        tmp_path,
        {"170000000.gpu": ORIN_FULL_LADDER_MHZ},
        ceilings_mhz={"170000000.gpu": 1300},
    )
    max_freq = Path(devfreq) / "170000000.gpu" / "max_freq"
    store = state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    write_gpu_clock_state(state_dir, mhz=918, applied_mhz=918, default_mhz=1300)
    executor = FakeExecutor(max_freq=max_freq, ladder_top_hz=1_300_000_000, mode_hz=510_000_000)
    service = await build_service(state_dir, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)

    await service.execute("jetson_clocks", {"enabled": False})

    state = json.loads((state_dir / "gpu_clock.json").read_text(encoding="utf-8"))
    assert state["default_mhz"] == 510
    assert state["mhz"] == 918 and state["applied_mhz"] == 510
    assert max_freq.read_text(encoding="ascii").strip() == "510000000"
    assert [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)] in executor.commands()
