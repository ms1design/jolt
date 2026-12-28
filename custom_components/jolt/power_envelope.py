"""Board × power-mode maximum-envelope resolution.

Pure functions — no Home Assistant imports — so the resolution is unit-
testable without HA and reusable by any caller that has the two strings.

Resolution order (:func:`envelope_w`):

1. The **mode name** carries the budget: nvpmodel mode names like ``15W``,
   ``7W_AI``, ``120W`` embed their power budget (jtop serves the same
   vocabulary, space-separated: ``MAXN SUPER``). A parsed value of zero or
   less is a placeholder (``MODE_0W`` is jtop's mode-id vocabulary, not a
   zero-watt budget) and counts as unparseable.
2. Otherwise — ``MAXN``/``MAXN_SUPER`` (unbudgeted by design: they throttle
   when module power exceeds TDP, so the TDP **is** the effective ceiling),
   an absent mode (DGX Spark has no nvpmodel at all), or an unparseable
   name — the **module TDP** is the envelope, matched from the board
   identity string.

Module TDP basis (NVIDIA Jetson Linux Developer Guide TDP/OC tables):
these are average-power throttle ceilings, i.e. the maximum the module is
allowed to draw — deliberately NOT the nvpmodel per-mode budget (which only
covers the budgeted modes) and NOT a PSU rating. For DGX Spark the figure is
the GB10 **module** TDP of 140 W (chip, CPU+GPU together) — the like-for-like
module basis of every other row; the 240 W number sometimes quoted for Spark
is the external power-supply rating, never returned here.

Ambiguity is answered with ``None`` (caller omits the attribute), never a
guess: a bare family string ("Jetson AGX Orin", "Orin NX", "NVIDIA Jetson
Orin Nano (Developer kit)") does not say which variant it is, and the
variants have different TDPs (8 GB: Nano 15 W vs NX 20 W; AGX 32 GB 40 W vs
64 GB 60 W).
"""

from __future__ import annotations

import re
from typing import Final

# Mode-name budget parse: "15W" -> 15.0, "7W_AI" -> 7.0, "120W" -> 120.0.
_MODE_WATTAGE_RE: Final = re.compile(r"(\d+(?:\.\d+)?)W", re.IGNORECASE)

# Ordered module-TDP rules: (required substrings, module TDP in W).
# Most-specific-first; a rule matches only when ALL its substrings occur in
# the (lower-cased) board string, and the FIRST matching rule wins.
#
# Ordering rationale:
# - "industrial" first: the AGX Orin Industrial is a distinct variant (75 W)
# that must not fall into an agx/size rule.
# - family-scoped "super" before bare "super": Super is a flash
# configuration; only product/module names carrying it matter
# ("Orin Nano Super" 25 W, NX Super 40 W, AGX Orin 32 GB Super 60 W).
# - t5000/t4000 before "thor": the concrete module names beat the family
# word (an "AGX Thor" devkit string means the T5000's 130 W).
# - spark/gb10: DGX Spark has no nvpmodel — the GB10 module TDP stands in.
# - size-scoped nano/nx/agx last: bare family strings stay ambiguous (None).
_MODULE_TDP_RULES: Final[tuple[tuple[tuple[str, ...], float], ...]] = (
    (("industrial",), 75.0),
    (("super", "nano"), 25.0),
    (("super", "nx"), 40.0),
    (("super", "agx"), 60.0),
    (("super",), 25.0),
    (("t5000",), 130.0),
    (("t4000",), 90.0),
    (("thor",), 130.0),
    (("spark",), 140.0),
    (("gb10",), 140.0),
    (("nano", "4gb"), 10.0),
    (("nano", "8gb"), 15.0),  # also covers the NanoE 8 GB (15 W)
    (("nx", "8gb"), 20.0),
    (("nx", "16gb"), 25.0),
    (("agx", "32gb"), 40.0),
    (("agx", "64gb"), 60.0),
)


def _mode_wattage(power_mode: str | None) -> float | None:
    """The budget wattage embedded in an nvpmodel mode name, if any."""
    if not power_mode:
        return None
    match = _MODE_WATTAGE_RE.search(power_mode)
    if match is None:
        return None
    watts = float(match.group(1))
    # A zero/negative parse is a placeholder ("MODE_0W"), not a budget.
    return watts if watts > 0 else None


def _normalize(board_module: str) -> str:
    """Lowercase and fuse size tokens — ``AGX 32 GB`` → ``agx 32gb`` — so
    spaced variants match the literal rules (real strings use both forms)."""
    text = board_module.lower()
    return re.sub(r"(\d)\s+(gb)", r"\1\2", text)


def _module_tdp(board_module: str | None) -> float | None:
    """The module TDP ceiling by ordered substring match; None if unknown.

    Bare-``super`` → 25 W is a deliberate last-resort, not a guess-by-
    omission: NVIDIA ships exactly one Super module (Orin Nano Super, 25 W);
    every family-scoped rule precedes it, so real strings never reach it.
    """
    if not board_module:
        return None
    text = _normalize(board_module)
    for required, tdp in _MODULE_TDP_RULES:
        if all(token in text for token in required):
            return tdp
    return None


def envelope_w(board_module: str | None, power_mode: str | None) -> float | None:
    """Maximum power envelope in W for a board identity + power-mode name.

    ``board_module`` is the board identity string (jtop ``Module``, falling
    back to ``Model`` — the Spark provider serves an empty ``Module``);
    ``power_mode`` is the served nvpmodel mode name. Returns the mode's
    budget when the name carries one, else the module TDP, else ``None``
    (unresolvable — the caller omits the attribute rather than guessing).
    """
    wattage = _mode_wattage(power_mode)
    if wattage is not None:
        return wattage
    return _module_tdp(board_module)
