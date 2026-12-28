#!/usr/bin/env bash
# dev-env.sh — one-shot developer environment bootstrap.
#
# Creates ONE virtualenv (.venv, repo root) with everything:
#
#   - the pinned Home Assistant 2026.12 test stack via pytest-homeassistant
#     (the core-owned plugin package) — requirements-dev.txt, the same file
#     the CI gate installs;
#   - the agent, editable, with its dev extras (client/pyproject.toml);
#   - the device-parity jetson_stats pin for local authoring.
#
# One venv runs BOTH suites:
#   .venv/bin/python -m pytest tests/            # integration (repo root)
#   (cd client && ../.venv/bin/python -m pytest) # agent (own config)
#
# Python: 3.14 — the HA 2026.3+ floor is 3.14.2 (3.13 wheels dropped);
# CI builds on python:3.14-slim.
#
# Usage:
#   scripts/dev-env.sh [--recreate] [--python <bin>]
#
#     --recreate      wipe .venv first (fresh resolution)
#     --python <bin>  interpreter override ($JOLT_PYTHON also honored)
#
# Idempotent: safe to re-run after pulling; pip no-ops when satisfied.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

say() { printf '[dev-env] %s\n' "$1"; }

python_bin="${JOLT_PYTHON:-}"
recreate=no
while [[ $# -gt 0 ]]; do
    case "$1" in
        --recreate) recreate=yes ;;
        --python) shift; python_bin="${1:?--python needs a value}" ;;
        -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
        *) printf '[dev-env] ERROR: unknown flag: %s\n' "$1" >&2; exit 2 ;;
    esac
    shift
done

# Interpreter pick: prefer 3.14 explicitly, fall back to python3.
# Anything <3.14 cannot run the HA 2026.3+ floor.
if [[ -z "$python_bin" ]]; then
    for cand in python3.14 python3; do
        if command -v "$cand" >/dev/null 2>&1; then python_bin="$cand"; break; fi
    done
fi
[[ -n "$python_bin" ]] || { say "ERROR: no python interpreter found"; exit 1; }
command -v "$python_bin" >/dev/null 2>&1 ||
    { say "ERROR: interpreter not found: $python_bin"; exit 1; }

major="$("$python_bin" -c 'import sys; print(sys.version_info[0])')"
minor="$("$python_bin" -c 'import sys; print(sys.version_info[1])')"
if (( major < 3 || minor < 14 )); then
    say "ERROR: python >= 3.14 required (the HA 2026.3+ floor), found $major.$minor"
    say "       pass --python <bin> / JOLT_PYTHON. CI builds on 3.14-slim."
    exit 1
fi
say "interpreter: $python_bin ($major.$minor)"

if [[ "$recreate" == yes && -d .venv ]]; then
    say "--recreate: removing .venv"
    rm -rf .venv
fi
if [[ ! -d .venv ]]; then
    say "creating .venv"
    "$python_bin" -m venv .venv
fi

pip=(.venv/bin/python -m pip)
"${pip[@]}" install --upgrade pip --quiet

say "installing: agent (editable, dev extras) + requirements-dev.txt"
# One resolve for both requirement sets: the HA pin generation and the
# agent's ranges are compatible by construction, and a single transaction
# surfaces any drift between the two files immediately.
"${pip[@]}" install --no-cache-dir -e 'client[dev]' -r requirements-dev.txt

pytest=".venv/bin/python -m pytest"
say "smoke: $("$pytest" --version 2>/dev/null | head -1) at .venv"

cat <<'EOF'

[dev-env] ready. Daily drivers:

  scripts/dev-up.sh                # card build + dev stack + zero-click onboarding
  .venv/bin/python -m pytest tests/            # integration suite
  .venv/bin/mypy && .venv/bin/ruff check custom_components tests conftest.py
  (cd client && ../.venv/bin/python -m pytest) # agent suite
  .venv/bin/ruff check client                  # agent lint (root config)

Tear the dev stack down with: scripts/dev-down.sh (-v wipes volumes).
EOF
