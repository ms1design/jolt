"""HA/agent control-matrix parity: ``offered_controls`` == ``allowed_controls``.

The integration mirrors the agent's capability gating in
``custom_components/jolt/control.py``; this isolated test pins the two pure
functions to the same result for every family/capability shape so the mirror
cannot drift silently.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from jolt_agent.control import allowed_controls  # noqa: E402

from custom_components.jolt.control import offered_controls  # noqa: E402

CASES: list[dict[str, Any]] = [
    {},
    {"controls": []},
    {"controls": ["gpu_clock"]},
    {"family": "p3767", "controls": ["nvpmodel", "jetson_clocks", "fan"]},
    {"family": "p3767", "controls": []},
    {"family": "p3701", "controls": ["fan"]},
    {"family": "p3834", "controls": ["nvpmodel", "jetson_clocks", "fan", "gpu_clock"]},
    {"family": "unknown", "controls": ["gpu_clock", "fan"]},
    {"family": "dgx-spark", "controls": ["power", "drop_caches", "fan"]},
    {"family": "dgx-spark", "controls": ["power", "drop_caches", "suspend"]},
    {"family": "dgx-spark", "controls": ["power", "drop_caches", "gpu_clock"]},
    {
        "family": "dgx-spark",
        "controls": ["power", "drop_caches", "suspend", "gpu_clock"],
    },
]


@pytest.mark.parametrize("caps", CASES)
def test_ha_agent_allowed_controls_parity(caps: dict[str, Any]) -> None:
    assert offered_controls(caps) == allowed_controls(caps)
