#!/usr/bin/env bash
# Regenerate every documentation screenshot from the live dev stack.
#
#   scripts/screenshots.sh            # full set (light + dark)
#   scripts/screenshots.sh -g shot    # grep-filter the single test
#
# Requires the dev stack up + prepared (dev/prepare.py) — the same
# prereq as the e2e suite; rebuild the card and re-run prepare after
# frontend changes (the spec preflights the served bundle hash and fails
# fast on a stale resource URL). Shots land in docs/assets/screens/;
# stale PNGs not in the manifest are removed after a clean run.
set -euo pipefail
cd "$(dirname "$0")/../e2e"
exec npx playwright test --config screenshots.config.ts "$@"
