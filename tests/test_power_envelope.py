"""Power-envelope resolution tests.

Table-driven against the researched NVIDIA envelopes: every budgeted mode
name from the Jetson Linux Developer Guide tables, the module-TDP fallback
matrix (real board identity strings incl. the ambiguous bare-family shapes),
and the DGX Spark no-nvpmodel path (module TDP 140 W — the 240 W PSU rating
is deliberately never returned).
"""

from __future__ import annotations

import pytest

from custom_components.jolt.power_envelope import envelope_w


@pytest.mark.parametrize(
    ("mode", "board", "expected"),
    [
        # -- budgeted mode names (nvpmodel vocabulary, JP6 + JP7) ------------
        ("10W", None, 10.0),
        ("7W_AI", None, 7.0),
        ("7W_CPU", None, 7.0),
        ("15W", None, 15.0),
        ("7W", None, 7.0),
        ("25W", None, 25.0),
        ("20W", None, 20.0),
        ("40W", None, 40.0),
        ("30W", None, 30.0),
        ("50W", None, 50.0),
        ("35W", None, 35.0),
        ("60W", None, 60.0),
        ("120W", None, 120.0),
        ("90W", None, 90.0),
        ("70W", None, 70.0),
        # -- name shapes: suffixes, case, decimals ---------------------------
        ("25W_SUPER", None, 25.0),
        ("MODE_15W", None, 15.0),
        ("120w", None, 120.0),
        ("1.5W", None, 1.5),
        # -- the budget always beats the board TDP --------------------------
        ("120W", "Jetson AGX Thor", 120.0),
        ("70W", "Jetson T4000", 70.0),
        ("25W", "Orin Nano Super", 25.0),
        # -- unbudgeted / unparseable / absent -> module TDP ----------------
        ("MAXN", "Orin NX 16GB", 25.0),
        ("MAXN_SUPER", "Jetson AGX Orin 64GB", 60.0),
        ("MAXN SUPER", "DGX Spark", 140.0),  # jtop space vocabulary
        ("MODE_0W", "Orin NX 8GB", 20.0),  # 0 W is a placeholder, not a budget
        (None, "Jetson AGX Orin Industrial", 75.0),
        ("", "Jetson AGX Orin Industrial", 75.0),
        ("garbage", "Jetson T5000", 130.0),
        # -- neither input resolvable ---------------------------------------
        (None, None, None),
        ("MAXN", None, None),
        ("MAXN", "", None),
        ("15W", None, 15.0),  # a budget needs no board at all
    ],
)
def test_envelope(mode: str | None, board: str | None, expected: float | None) -> None:
    """Mode budget first; module TDP fallback; None only when unresolvable."""
    assert envelope_w(board, mode) == expected


@pytest.mark.parametrize(
    ("board", "expected"),
    [
        # -- DGX Spark: no nvpmodel, module TDP basis (NOT the 240 W PSU) ---
        ("DGX Spark", 140.0),
        ("NVIDIA DGX Spark 1a2b", 140.0),
        ("dgx spark", 140.0),  # case-insensitive
        ("GB10", 140.0),
        ("NVIDIA GB10 Grace Blackwell", 140.0),
        # -- Thor family ----------------------------------------------------
        ("Jetson AGX Thor", 130.0),
        ("Jetson AGX Thor Developer Kit", 130.0),
        ("Jetson T5000", 130.0),
        ("Jetson T4000", 90.0),
        # -- AGX Orin variants ------------------------------------------------
        ("Jetson AGX Orin 32GB", 40.0),
        ("Jetson AGX Orin 64GB", 60.0),
        ("Jetson AGX Orin Industrial", 75.0),
        # -- Super flash-config product names -------------------------------
        ("Orin Nano Super", 25.0),
        ("Jetson Orin Nano Super Developer Kit", 25.0),
        ("Jetson Orin NX 16GB Super", 40.0),
        ("Jetson AGX Orin 32GB Super", 60.0),
        # -- size-scoped Orin Nano / NX -------------------------------------
        ("Orin Nano 4GB", 10.0),
        ("Orin Nano 8GB", 15.0),
        ("Orin NanoE 8GB", 15.0),
        ("Orin NX 8GB", 20.0),
        ("Orin NX 16GB", 25.0),
        ("NVIDIA Jetson Orin NX 16GB", 25.0),
        # -- genuinely ambiguous board strings: None, never a guess ----------
        ("Jetson AGX Orin", None),  # 32 GB 40 W vs 64 GB 60 W
        ("Orin NX", None),  # 8 GB 20 W vs 16 GB 25 W
        ("NVIDIA Jetson Orin Nano (Developer kit)", None),  # 4 GB vs 8 GB
        ("Some Other Board", None),
        ("", None),
        (None, None),
    ],
)
def test_module_tdp_fallback(board: str | None, expected: float | None) -> None:
    """MAXN/absent-mode path resolves the module TDP; ambiguity stays None."""
    assert envelope_w(board, "MAXN") == expected
    assert envelope_w(board, None) == expected


def test_spaced_size_tokens_match() -> None:
    """'32 GB' space forms fuse to the literal rules."""
    assert envelope_w("Jetson AGX Orin 32 GB", "MAXN") == 40.0
    assert envelope_w("Orin NX 16 GB", "MAXN") == 25.0
    # bare-super last-resort, documented: one Super product exists
    assert envelope_w("Jetson Super", "MAXN") == 25.0
