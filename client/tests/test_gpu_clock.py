# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Unit tests: the shared gpu_clock domain module.

Pure logic against synthesized sysfs trees — no live hardware: the curated
per-family preset tables, ladder parsing, snap-to-step (the Orin evidence
snap 1100 -> 1020), the mode-cap clamp, node discovery, and the Jetson-side
capability probe (unprivileged reads through tmp_path trees in the raw Hz
scale the Tegra devfreq nodes use).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jolt_agent.gpu_clock import (
    FAMILY_GPU_CLOCK_PRESETS_MHZ,
    MECHANISM_DEVFREQ,
    devfreq_gpu_nodes,
    gpu_clock_presets,
    hz_to_mhz,
    mhz_to_hz,
    parse_available_frequencies,
    probe_devfreq_gpu_clock,
    resolve_mode_capped,
    snap_frequency,
)

# The Orin-shaped ladder from the heat-governor evidence sweep
# (306…1300.5 MHz; 1122/918 are the measured ceiling rungs).
ORIN_STEPS_MHZ = [306, 918, 1020, 1122, 1300]

# The full L4T-documented AGX Orin devfreq ladder (the 11 official rungs).
ORIN_FULL_LADDER_MHZ = [306, 408, 510, 612, 714, 816, 918, 1020, 1122, 1224, 1300]


def build_devfreq_tree(
    root: Path, nodes: dict[str, list[int]], ceilings_mhz: dict[str, int] | None = None
) -> str:
    """``devfreq_dir`` fixture: node names -> MHz steps, files in raw Hz scale.

    Newline-separated like the real sysfs files; the parser is
    whitespace-agnostic either way. ``ceilings_mhz`` adds the per-node
    ``max_freq`` file (the mode cap the probe learns the default from).
    """
    ceilings_mhz = ceilings_mhz or {}
    devfreq = root / "devfreq"
    for name, steps in nodes.items():
        node = devfreq / name
        node.mkdir(parents=True)
        (node / "available_frequencies").write_text(
            "\n".join(str(mhz_to_hz(step)) for step in steps) + "\n", encoding="ascii"
        )
        if name in ceilings_mhz:
            (node / "max_freq").write_text(
                str(mhz_to_hz(ceilings_mhz[name])) + "\n", encoding="ascii"
            )
    return str(devfreq)


def test_unit_conversion_between_mhz_and_the_raw_scale() -> None:
    assert mhz_to_hz(2200) == 2_200_000_000
    assert hz_to_mhz(1_300_500_000) == 1300  # whole MHz — the .5 truncates
    assert hz_to_mhz(54_000_000) == 54  # the Thor floor


def test_parse_available_frequencies_drops_junk() -> None:
    text = "\n".join(str(mhz_to_hz(step)) for step in ORIN_STEPS_MHZ) + "\n"
    assert parse_available_frequencies(text) == [mhz_to_hz(step) for step in ORIN_STEPS_MHZ]
    assert parse_available_frequencies("306000000 junk 918000000") == [306_000_000, 918_000_000]
    assert parse_available_frequencies(None) == []
    assert parse_available_frequencies("") == []


def test_snap_frequency_takes_highest_step_at_or_below() -> None:
    steps = [mhz_to_hz(step) for step in ORIN_STEPS_MHZ]
    assert snap_frequency(steps, 1100) == 1_020_000_000  # the evidence snap
    assert snap_frequency(steps, 1300) == 1_300_000_000  # exact step
    assert snap_frequency(steps, 5000) == 1_300_000_000  # above max: snaps down
    assert snap_frequency(steps, 100) is None  # below every step: never fabricate


def test_snap_frequency_realizes_the_floored_advert_rung() -> None:
    """A rung floored from a fractional raw step realizes ITSELF.

    The evidence ladder's top is 1300.5 MHz — the advert can only say
    ``1300``. Requesting 1300 must land on that step (label 1300, the
    selected one), never collapse to the rung below: the label the ack and
    the served stats report has to equal the pending option, or the
    integration's confirm times out on every top-rung selection.
    """
    raw = [
        306_000_000,
        918_000_000,
        1_020_000_000,
        1_122_000_000,
        1_170_000_000,
        1_300_500_000,
    ]
    assert snap_frequency(raw, 1300) == 1_300_500_000  # the floored top rung
    assert hz_to_mhz(snap_frequency(raw, 1300) or 0) == 1300  # label == request
    assert snap_frequency(raw, 1169) == 1_122_000_000  # below the label: rung down
    assert snap_frequency(raw, 1170) == 1_170_000_000  # exact label still exact


def test_preset_tables_are_the_curated_contract_sets() -> None:
    """The product ruling: curated presets per family, never the raw ladder."""
    assert FAMILY_GPU_CLOCK_PRESETS_MHZ == {
        "dgx-spark": (1400, 1800, 2100, 2200),
        "p3767": (408, 612),
        "p3701": (918, 1122),
        "p3834": (1100, 1300),
    }
    for presets in FAMILY_GPU_CLOCK_PRESETS_MHZ.values():
        assert list(presets) == sorted(presets)  # ascending
        assert all(mhz > 0 for mhz in presets)


def test_gpu_clock_presets_resolve_per_family() -> None:
    assert gpu_clock_presets("p3767") == (408, 612)
    assert gpu_clock_presets("p9999") == ()  # unknown family: no presets
    assert gpu_clock_presets(None) == ()


def test_resolve_mode_capped_clamps_to_the_mode_cap() -> None:
    """A request above the mode default clamps; the flag says so."""
    ladder = [mhz_to_hz(step) for step in ORIN_FULL_LADDER_MHZ]
    # 1122 requested in a mode whose cap is 612: the cap binds, 612 is a rung.
    realized, mode_limited = resolve_mode_capped(ladder, 1122, 612)
    assert realized == 612_000_000
    assert mode_limited is True
    # A request at/below the cap: no clamp, ladder snapping alone decides.
    realized, mode_limited = resolve_mode_capped(ladder, 1100, 1300)
    assert realized == 1_020_000_000  # the evidence snap, not the cap
    assert mode_limited is False
    realized, mode_limited = resolve_mode_capped(ladder, 918, 612 + 306)
    assert realized == 918_000_000
    assert mode_limited is False
    # The clamped target below the lowest step: nothing to realize, and the
    # cap did not bind (the request itself is simply below every rung).
    realized, mode_limited = resolve_mode_capped(ladder, 10, 20)
    assert realized is None
    assert mode_limited is False


def test_devfreq_gpu_nodes_filters_and_sorts(tmp_path: Path) -> None:
    tree = build_devfreq_tree(
        tmp_path, {"gpu-nvd-0": ORIN_STEPS_MHZ, "170000000.gpu": ORIN_STEPS_MHZ, "cpu@0": [300]}
    )
    names = [node.name for node in devfreq_gpu_nodes(tree)]
    assert names == ["170000000.gpu", "gpu-nvd-0"]  # sorted; non-GPU nodes never match
    assert devfreq_gpu_nodes(str(tmp_path / "absent")) == []


def test_probe_advert_serves_presets_and_the_probed_mode_default(tmp_path: Path) -> None:
    """v2 advert: curated presets + the ``max_freq`` mode default; no ladder."""
    tree = build_devfreq_tree(
        tmp_path,
        {"170000000.gpu": ORIN_STEPS_MHZ},
        ceilings_mhz={"170000000.gpu": 612},
    )
    caps: dict[str, Any] = probe_devfreq_gpu_clock(tree, "p3767") or {}
    assert caps == {
        "presets_mhz": [408, 612],  # the family table — never the ladder
        "default_mhz": 612,  # the devfreq max_freq read before any cap
        "mechanism": MECHANISM_DEVFREQ,
    }


def test_probe_mode_default_is_the_lowest_node_ceiling(tmp_path: Path) -> None:
    """One write goes to every node — only the minimum respects every cap."""
    tree = build_devfreq_tree(
        tmp_path,
        {"170000000.gpu": ORIN_STEPS_MHZ, "gpu-nvd-0": [918, 1300]},
        ceilings_mhz={"170000000.gpu": 918, "gpu-nvd-0": 1300},
    )
    caps: dict[str, Any] = probe_devfreq_gpu_clock(tree, "p3701") or {}
    assert caps["default_mhz"] == 918
    assert caps["presets_mhz"] == [918, 1122]


def test_probe_mode_default_falls_back_to_the_ladder_top(tmp_path: Path) -> None:
    """No readable ``max_freq``: the ladder top stands in as the reference."""
    tree = build_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_STEPS_MHZ})
    caps: dict[str, Any] = probe_devfreq_gpu_clock(tree, "p3767") or {}
    assert caps["default_mhz"] == 1300
    assert caps["mechanism"] == MECHANISM_DEVFREQ


def test_probe_devfreq_gpu_clock_none_without_readable_nodes(tmp_path: Path) -> None:
    assert probe_devfreq_gpu_clock(str(tmp_path / "absent"), "p3767") is None
    empty = tmp_path / "devfreq"
    empty.mkdir()
    assert probe_devfreq_gpu_clock(str(empty), "p3767") is None
    # a node without a readable ladder contributes nothing
    (empty / "gpu-0").mkdir()
    assert probe_devfreq_gpu_clock(str(empty), "p3767") is None


def test_probe_devfreq_gpu_clock_none_without_family_presets(tmp_path: Path) -> None:
    """An unknown family never advertises a ceiling, ladder or no ladder."""
    tree = build_devfreq_tree(tmp_path, {"170000000.gpu": ORIN_STEPS_MHZ})
    assert probe_devfreq_gpu_clock(tree, "p9999") is None
    assert probe_devfreq_gpu_clock(tree, None) is None
