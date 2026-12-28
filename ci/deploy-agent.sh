#!/usr/bin/env bash
# deploy-agent.sh — deploy-agent job body, run ON the device:
# installer rerun pinned to a release version, then post-check
# (`jolt-agent doctor` + /api/v1/ping). Single-device-first discipline:
# the pipeline invokes this once per manual run with one device_host —
# routine fleet updates stay user-driven via the update entity.
#
# Usage (on device):
#   deploy-agent.sh --version 1.2.3 [--installer-url URL]
#                   [--agent-url http://127.0.0.1:8720] [--token TOKEN]
#                   [--dry-run]
#
# Discipline (Orpheus runbook pattern): no git metadata on device, the
# release venv layout is installer-owned, one device first, explicit soak.
# Exit 0 deployed+healthy · 1 install/health failed · 2 bad input.
set -euo pipefail

log() { printf '[deploy-agent] %s\n' "$*"; }

VERSION=""
INSTALLER_URL="${JOLT_INSTALLER_URL:-https://raw.githubusercontent.com/ms1design/jolt/main/client/install.sh}"
AGENT_URL="http://127.0.0.1:8720"
TOKEN=""
DRY=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version) VERSION="$2"; shift 2 ;;
        --installer-url) INSTALLER_URL="$2"; shift 2 ;;
        --agent-url) AGENT_URL="$2"; shift 2 ;;
        --token) TOKEN="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        *) printf '[deploy-agent] ERROR: bad argument %q\n' "$1" >&2; exit 2 ;;
    esac
done
[[ -n "$VERSION" ]] || {
    printf '[deploy-agent] ERROR: --version is required\n' >&2
    exit 2
}

if ((DRY)); then
    log "dry-run: would rerun installer pinned to ${VERSION}"
    log "dry-run: would run doctor + ping ${AGENT_URL}/api/v1/ping"
    exit 0
fi

# 1. Installer rerun pinned to the release version.
log "rerunning installer pinned to ${VERSION}"
curl -fsSL "$INSTALLER_URL" | sudo bash -s -- --version "$VERSION" || {
    printf '[deploy-agent] ERROR: installer rerun failed\n' >&2
    exit 1
}

# 2. Post-check: doctor + ping.
if command -v jolt-agent >/dev/null 2>&1; then
    jolt-agent doctor || {
        printf '[deploy-agent] ERROR: jolt-agent doctor failed\n' >&2
        exit 1
    }
else
    log "jolt-agent not on PATH — skipping doctor (installer manages the venv)"
fi

ping_args=(-sS -f -o /dev/null)
if [[ -n "$TOKEN" ]]; then
    ping_args+=(-H "Authorization: Bearer ${TOKEN}")
fi
curl "${ping_args[@]}" "${AGENT_URL}/api/v1/ping" || {
    printf '[deploy-agent] ERROR: post-deploy ping failed\n' >&2
    exit 1
}

log "deploy-agent green: ${VERSION} healthy on $(hostname)"
exit 0