#!/usr/bin/env bash
# dev-up.sh — the whole dev loop in one command.
#
#   1. builds the card bundle (npm ci on first run) — the bundle md5 is
#      the resource cache key, so every build rotates the pin and the
#      browser can never serve a stale card (HA caches /local for 31d);
#   2. boots the dev stack (dev/docker-compose.yml: HA + real agent) —
#      a HA that was already running gets restarted so integration-code
#      edits load (the tree is bind-mounted read-only);
#   3. runs dev/prepare.py — zero-click onboarding, config entry,
#      dashboard, and the cache-busted resource URL, idempotent.
#
# Usage:
#   scripts/dev-up.sh [flags] [prepare.py args...]
#
# Flags:
#   --fresh           wipe-and-reseed: stack down, prepare --fresh (fresh
#                     config dir), up, orchestrate. Use when onboarding
#                     state or the agent token changes.
#   --no-build        skip the card build (serve the last dist as-is)
#   --no-restart      never restart a running HA (pure re-orchestration)
#   --restart-agent   also restart the agent container (picks up agent
#                     dependency changes; agent code itself is live via
#                     the editable mount)
#   -h|--help         this text
#
# Everything else is forwarded to dev/prepare.py (--agent-host,
# --boot-timeout, ... — see its --help).
#
# The stack is disposable (HA loopback-only, agent on host net with token auth):
# scripts/dev-down.sh -v.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
compose=(docker compose -f dev/docker-compose.yml)

fresh=no build=yes restart=yes restart_agent=no
forwarded=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --fresh) fresh=yes ;;
        --no-build) build=no ;;
        --no-restart) restart=no ;;
        --restart-agent) restart_agent=yes ;;
        -h|--help) sed -n '2,32p' "$0"; exit 0 ;;
        --) shift; forwarded+=("$@"); break ;;
        *) forwarded+=("$1") ;;
    esac
    shift
done

say() { printf '[dev-up] %s\n' "$1"; }
need() { command -v "$1" >/dev/null 2>&1 || { say "ERROR: '$1' not on PATH"; exit 1; }; }
need docker; need npm

# --- 1. card build (the md5 IS the cache-busting pin) ----------------
if [[ "$build" == yes ]]; then
    say "building card bundle"
    [[ -d frontend/node_modules ]] || npm --prefix frontend ci --no-fund --no-audit
    npm --prefix frontend run build
else
    say "skipping card build (--no-build)"
fi
[[ -s frontend/dist/jolt-ha-card.js ]] ||
    { say "ERROR: frontend/dist/jolt-ha-card.js missing — run with the build"; exit 1; }
pin="$(python3 - frontend/dist/jolt-ha-card.js <<'PY'
import hashlib, json, sys
digest = hashlib.md5(open(sys.argv[1], "rb").read()).hexdigest()[:8]
version = json.load(open("frontend/package.json"))["version"]
print(f"{version}-{digest}")
PY
)"
say "resource pin: /jolt/jolt-ha-card.js?v=${pin}"

# --- 2. stack lifecycle ----------------------------------------------
if [[ "$fresh" == yes ]]; then
    say "--fresh: down (volumes kept: config is reseeded, not destroyed)"
    "${compose[@]}" down
    python3 dev/prepare.py --fresh
fi

was_running="$("${compose[@]}" ps --status running -q ha 2>/dev/null | grep -c . || true)"
"${compose[@]}" up -d

if [[ "$restart" == yes && "$fresh" != yes && "${was_running:-0}" -gt 0 ]]; then
    # HA was already up: restart so bind-mounted integration edits load.
    say "restarting HA (integration code reload)"
    restart_svcs=(ha)
    [[ "$restart_agent" == yes ]] && restart_svcs+=(agent)
    "${compose[@]}" restart "${restart_svcs[@]}"
elif [[ "$restart_agent" == yes ]]; then
    "${compose[@]}" restart agent
fi

# --- 3. orchestrate (waits for boot itself; idempotent) ---------------
say "orchestrating (onboarding → entry → entities → dashboard)"
if (( ${#forwarded[@]} > 0 )); then
    python3 dev/prepare.py "${forwarded[@]}"
else
    python3 dev/prepare.py
fi

say "ready: http://localhost:${HA_PORT:-8123} — card pin ?v=${pin} (browser cache safe)"
say "tear down with: scripts/dev-down.sh -v"
