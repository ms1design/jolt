#!/usr/bin/env python3
"""check-translations.py — strings.json ≡ translations/en.json drift guard.

The integration's user-facing strings live ONCE: ``strings.json`` is the
source of truth and ``translations/en.json`` must stay a byte-identical
mirror of it (the HA frontend serves the translations copy verbatim; see the
repo convention "strings.json is the source; translations/en.json must
mirror it"). Nothing else keeps the two in sync, so this gate diffs them and
fails the run on the first drift:

    check-translations.py [STRINGS_JSON] [EN_JSON]

Exit codes: 0 identical · 1 drifted (unified diff on stderr) ·
2 unreadable input.
"""

from __future__ import annotations

import difflib
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STRINGS = REPO_ROOT / "custom_components" / "jolt" / "strings.json"
DEFAULT_EN = REPO_ROOT / "custom_components" / "jolt" / "translations" / "en.json"


def _read(path: Path) -> str:
    """File contents; exits 2 when unreadable (missing/unreadable file)."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as err:
        print(
            f"[check-translations] ERROR: cannot read {path}: {err}",
            file=sys.stderr,
        )
        raise SystemExit(2) from err


def main(argv: list[str]) -> int:
    """0 identical · 1 drifted · 2 unreadable (see module docstring)."""
    strings_path = Path(argv[0]) if len(argv) > 0 else DEFAULT_STRINGS
    en_path = Path(argv[1]) if len(argv) > 1 else DEFAULT_EN
    strings, en = _read(strings_path), _read(en_path)
    if strings == en:
        return 0
    print(
        f"[check-translations] DRIFT: {strings_path} and {en_path} differ.\n"
        "translations/en.json must stay a byte-identical mirror of\n"
        "strings.json — copy it over and commit both files:",
        file=sys.stderr,
    )
    sys.stderr.writelines(
        difflib.unified_diff(
            strings.splitlines(keepends=True),
            en.splitlines(keepends=True),
            fromfile=str(strings_path),
            tofile=str(en_path),
        )
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
