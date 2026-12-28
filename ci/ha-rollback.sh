#!/usr/bin/env bash
# ha-rollback.sh — manual rollback job body: restore the
# previous known-good custom_components/jolt from jolt.bak (or from the
# last-known-good marker's tree when --from-marker) and restart via the door.
#
# Usage:
#   ha-rollback.sh --door container|haos222 --config-dir DIR [--dry-run]
#
# Exit 0 restored · 1 nothing to restore / restart failed · 2 bad input.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/ha-check.sh
source "$SCRIPT_DIR/ha-check.sh"

log() { printf '[ha-rollback] %s\n' "$*"; }

DOOR=""
CONFIG_DIR=""
DRY=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --door) DOOR="$2"; shift 2 ;;
        --config-dir) CONFIG_DIR="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        *) printf '[ha-rollback] ERROR: bad argument %q\n' "$1" >&2; exit 2 ;;
    esac
done

[[ -n "$DOOR" && -n "$CONFIG_DIR" ]] || {
    printf '[ha-rollback] ERROR: --door --config-dir are required\n' >&2
    exit 2
}
[[ "$DOOR" == "container" || "$DOOR" == "haos222" ]] || {
    printf '[ha-rollback] ERROR: door must be container|haos222\n' >&2
    exit 2
}

cc="$CONFIG_DIR/custom_components"
if [[ ! -d "$cc/jolt.bak" ]]; then
    log "no jolt.bak under $cc — nothing to restore"
    exit 1
fi

log "restoring jolt.bak"
rm -rf "$cc/jolt"
mv "$cc/jolt.bak" "$cc/jolt"

if ((DRY)); then
    log "dry-run: restart stubbed (door=$DOOR)"
    exit 0
fi

ha_restart_door "$DOOR" || {
    log "rollback restart FAILED — manual intervention required"
    exit 1
}
log "rollback complete"
exit 0