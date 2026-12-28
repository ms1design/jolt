# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# The clock-ceiling approach adapts agentculture/heat-governor
# (Apache-2.0, © 2026 Ori Nachum) — see NOTICE.

"""GPU clock ceiling (``gpu_clock``): the shared domain vocabulary.

One module owns the ceiling logic both sides of the control consume:

- the **curated presets** the UI offers per device family — never the raw
  devfreq ladder (the product ruling);
- the **mode default** — the current power mode's own GPU max, the "default"
  option: Jetson families read the devfreq ``max_freq`` at probe BEFORE any
  cap is applied (nvpmodel mode changes rewrite it); DGX Spark reads the
  driver's application clock (``clocks.applications.graphics``);
- the **apply path** in ``control.py`` — a request clamps to the mode default
  and snaps to a legal ladder step; a restore writes the mode default back,
  never the ladder top (that would override the power mode's cap).

Unit contract: the Tegra devfreq nodes report frequencies in Hz — the raw
``available_frequencies``/``max_freq`` scale (Orin ladders run
306…1300.5 MHz, Thor 54…1692 MHz). The control surface speaks MHz and
converts at the boundary; ``max_freq`` writes carry the raw step value.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

# The devfreq class directory; GPU nodes are the ``*gpu*`` names (``170000000.gpu``
# on Orin, ``gpu-gpc-0``/``gpu-nvd-0`` on Thor — the module-dependent name is
# exactly why the sudoers rule carries the subtree wildcard).
DEVFREQ_DIR = "/sys/class/devfreq"
DEVFREQ_GPU_NAME_MARK = "gpu"
AVAILABLE_FREQUENCIES_FILE = "available_frequencies"
MAX_FREQ_FILE = "max_freq"

# The mechanism ids served in the capabilities sub-dict and the 202 ack.
MECHANISM_DEVFREQ = "devfreq"
MECHANISM_SMI = "smi"

# The curated preset tables (MHz, ascending) — what the UI offers per device
# family. The raw devfreq ladder is an apply-time implementation detail and
# never rides the advert: presets above the current mode's default stay in
# the advert regardless of mode (the apply clamps them to the mode cap and
# says so via ``mode_limited``). Values are the measured heat-governor
# sweep rungs and the L4T nameplate rungs per family.
FAMILY_GPU_CLOCK_PRESETS_MHZ: dict[str, tuple[int, ...]] = {
    "dgx-spark": (1400, 1800, 2100, 2200),  # GB10 smi: the decode sweet spot on top
    "p3767": (408, 612),  # Orin Nano / Orin NX
    "p3701": (918, 1122),  # AGX Orin
    "p3834": (1100, 1300),  # Thor
}

# Tegra devfreq frequencies are Hz; the control surface is MHz.
HZ_PER_MHZ = 1_000_000


def gpu_clock_presets(family: str | None) -> tuple[int, ...]:
    """The curated presets of a family; ``()`` for an unknown/absent family."""
    if family is None:
        return ()
    return FAMILY_GPU_CLOCK_PRESETS_MHZ.get(family, ())


def mhz_to_hz(mhz: int) -> int:
    """A ceiling in MHz as the raw devfreq scale (Hz)."""
    return mhz * HZ_PER_MHZ


def hz_to_mhz(hz: int) -> int:
    """A raw devfreq frequency (Hz) as whole MHz."""
    return hz // HZ_PER_MHZ


def parse_available_frequencies(text: str | None) -> list[int]:
    """The raw frequency list of an ``available_frequencies`` file; junk dropped."""
    if text is None:
        return []
    frequencies: list[int] = []
    for token in text.split():
        try:
            frequencies.append(int(token))
        except ValueError:
            continue  # a malformed token never fabricates a step
    return frequencies


def snap_frequency(frequencies: Sequence[int], mhz: int) -> int | None:
    """The highest available frequency whose whole-MHz label fits ``mhz``.

    The comparison runs in the advert's label domain (whole MHz), not raw
    Hz: a rung floored from a fractional raw step (the Orin 1300.5 MHz top
    advertises as ``1300``) must realize ITSELF when requested — the label
    the ack and the served stats report has to equal the selected one, or
    the integration's pending-confirm never confirms. The realized label
    never exceeds the request, and the write stays a true ladder step.
    ``None`` when no label fits — the caller answers a 400, never silently
    applies a different ceiling.
    """
    return max(
        (step for step in frequencies if hz_to_mhz(step) <= mhz),
        default=None,
    )


def resolve_mode_capped(
    frequencies: Sequence[int], requested_mhz: int, default_mhz: int
) -> tuple[int | None, bool]:
    """The realized ceiling of a capped request: ``(raw step | None, mode_limited)``.

    The mode default is the ceiling of ceilings — a lower nvpmodel mode caps
    the GPU max, so a request above it clamps: ``applied =
    snap-to-legal-step(min(requested, mode_default))``. ``mode_limited`` says
    the mode cap (not the ladder) forced the realized value below the
    request — the honest ack flag for a preset-above-cap in a weak mode.
    ``None`` when even the clamped target sits below the lowest step (the
    caller answers a 400).
    """
    target = min(requested_mhz, default_mhz)
    return snap_frequency(frequencies, target), default_mhz < requested_mhz


def devfreq_gpu_nodes(devfreq_dir: str) -> list[Path]:
    """Sorted GPU devfreq nodes (``*gpu*`` names); ``[]`` when the dir is absent."""
    try:
        entries = sorted(Path(devfreq_dir).iterdir())
    except OSError:
        return []
    return [entry for entry in entries if entry.is_dir() and DEVFREQ_GPU_NAME_MARK in entry.name]


def _read_node_file(node: Path, name: str) -> str | None:
    """Internal helper: read one sysfs file of a devfreq node; None if unreadable."""
    try:
        return (node / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _read_node_ceiling(node: Path) -> int | None:
    """The node's raw ``max_freq`` in Hz; ``None`` when unreadable/junk."""
    text = _read_node_file(node, MAX_FREQ_FILE)
    if text is None:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def probe_devfreq_gpu_clock(devfreq_dir: str, family: str | None) -> dict[str, Any] | None:
    """The Jetson-side ``gpu_clock`` capability; ``None`` when nothing answers.

    The advert serves the family's curated presets plus the **mode default**:
    the devfreq ``max_freq`` read at probe time — before any agent cap is
    applied, which is exactly the value nvpmodel wrote for the current power
    mode. With several GPU nodes the LOWEST readable ``max_freq`` wins: the
    apply and the restore write one value to every node, and only the minimum
    respects every node's mode cap. Unprivileged reads only — a board without
    a readable ladder (or a family without presets) simply has no ceiling
    control; when no ``max_freq`` answers, the ladder top stands in as the
    best available mode reference.
    """
    presets = gpu_clock_presets(family)
    if not presets:
        return None  # an unknown family never advertises a ceiling
    steps: set[int] = set()
    ceilings: list[int] = []
    for node in devfreq_gpu_nodes(devfreq_dir):
        ladder = _read_node_file(node, AVAILABLE_FREQUENCIES_FILE)
        steps.update(hz_to_mhz(value) for value in parse_available_frequencies(ladder))
        ceiling = _read_node_ceiling(node)
        if ceiling is not None:
            ceilings.append(hz_to_mhz(ceiling))
    if not steps:
        return None
    return {
        "presets_mhz": sorted(presets),
        "default_mhz": min(ceilings) if ceilings else max(steps),
        "mechanism": MECHANISM_DEVFREQ,
    }


__all__ = [
    "AVAILABLE_FREQUENCIES_FILE",
    "DEVFREQ_DIR",
    "FAMILY_GPU_CLOCK_PRESETS_MHZ",
    "MAX_FREQ_FILE",
    "MECHANISM_DEVFREQ",
    "MECHANISM_SMI",
    "devfreq_gpu_nodes",
    "gpu_clock_presets",
    "hz_to_mhz",
    "mhz_to_hz",
    "parse_available_frequencies",
    "probe_devfreq_gpu_clock",
    "resolve_mode_capped",
    "snap_frequency",
]
