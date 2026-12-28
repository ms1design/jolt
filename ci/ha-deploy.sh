#!/usr/bin/env bash
# ha-deploy.sh — the deploy-ha sequence, run ON the HA target:
# SCP has already delivered the tarball; this script does
#
#   backup -> unpack -> door check -> restart -> REST poll -> smoke
#   -> last-known-good marker, with AUTO-RESTORE of jolt.bak on any
#   failure after the unpack.
#
# Usage:
#   ha-deploy.sh --door container|haos222 --config-dir DIR --tarball FILE
#                [--rest-url URL] [--rest-token TOKEN] [--entity ID]
#                [--marker-info TEXT] [--dry-run] [--fail-at STAGE]
#
#   --dry-run   runs the FULL sequence against the local fixture layout:
#               door check/restart and REST verify are stubbed. The red
#               path is injectable: --fail-at check|restart|poll|smoke
#               fails that stage, proving auto-rollback restores .bak.
#   --fail-at   staged-failure injection (dry-run test rig; also honoured
#               in live mode so a bad build can be rehearsed deliberately).
#
# Exit 0 green · 1 deploy failed (rollback executed when a .bak existed)
# 2 bad input.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/ha-check.sh
source "$SCRIPT_DIR/ha-check.sh"
# shellcheck source=ci/ha-verify.sh
source "$SCRIPT_DIR/ha-verify.sh"

log() { printf '[ha-deploy] %s\n' "$*"; }

DOOR=""
CONFIG_DIR=""
TARBALL=""
REST_URL=""
REST_TOKEN=""
ENTITY=""
MARKER_INFO=""
DRY=0
FAIL_AT=""

parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --door) DOOR="$2"; shift 2 ;;
            --config-dir) CONFIG_DIR="$2"; shift 2 ;;
            --tarball) TARBALL="$2"; shift 2 ;;
            --rest-url) REST_URL="$2"; shift 2 ;;
            --rest-token) REST_TOKEN="$2"; shift 2 ;;
            --entity) ENTITY="$2"; shift 2 ;;
            --marker-info) MARKER_INFO="$2"; shift 2 ;;
            --dry-run) DRY=1; shift ;;
            --fail-at) FAIL_AT="$2"; shift 2 ;;
            *) printf '[ha-deploy] ERROR: bad argument %q\n' "$1" >&2; return 2 ;;
        esac
    done
    [[ -n "$DOOR" && -n "$CONFIG_DIR" && -n "$TARBALL" ]] || {
        printf '[ha-deploy] ERROR: --door --config-dir --tarball are required\n' >&2
        return 2
    }
    [[ "$DOOR" == "container" || "$DOOR" == "haos222" ]] || {
        printf '[ha-deploy] ERROR: door must be container|haos222\n' >&2
        return 2
    }
}

cc_dir() { printf '%s/custom_components' "$CONFIG_DIR"; }

have_backup() { [[ -d "$(cc_dir)/jolt.bak" ]]; }

restore_backup() {
    log "restoring jolt.bak (auto-rollback)"
    rm -rf "$(cc_dir)/jolt"
    if have_backup; then
        mv "$(cc_dir)/jolt.bak" "$(cc_dir)/jolt"
    else
        log "no backup existed — target left without jolt (manual fix required)"
    fi
}

# Door check / restart honour --dry-run and --fail-at.
run_check() {
    if [[ "$FAIL_AT" == "check" ]]; then
        log "INJECTED failure at check stage"
        return 1
    fi
    if ((DRY)); then
        log "dry-run: door check stubbed (door=$DOOR)"
        return 0
    fi
    ha_check_door "$DOOR"
}

run_restart() {
    if [[ "$FAIL_AT" == "restart" ]]; then
        log "INJECTED failure at restart stage"
        return 1
    fi
    if ((DRY)); then
        log "dry-run: door restart stubbed (door=$DOOR)"
        return 0
    fi
    ha_restart_door "$DOOR"
}

run_verify() {
    if [[ -z "$REST_URL" ]]; then
        log "no --rest-url given — skipping REST verify (live target must pass one)"
        return 0
    fi
    if [[ "$FAIL_AT" == "poll" || "$FAIL_AT" == "smoke" ]]; then
        log "INJECTED failure at ${FAIL_AT} stage"
        return 1
    fi
    if ((DRY)); then
        log "dry-run: REST poll+smoke stubbed green"
        return 0
    fi
    HA_VERIFY_URL="$REST_URL"
    HA_VERIFY_TOKEN="$REST_TOKEN"
    HA_VERIFY_ENTITY="$ENTITY"
    ha_verify_all
}

write_marker() {
    local marker="$CONFIG_DIR/.jolt-last-known-good"
    {
        printf 'build=%s\n' "${ONODEV_BUILD_NUMBER:-unknown}"
        printf 'commit=%s\n' "${ONODEV_BUILD_COMMIT:-unknown}"
        if [[ -n "$MARKER_INFO" ]]; then
            printf 'info=%s\n' "$MARKER_INFO"
        fi
        printf 'ts=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } >"$marker"
    log "last-known-good marker written: $marker"
}

main() {
    parse_args "$@" || return $?
    local cc; cc="$(cc_dir)"
    [[ -f "$TARBALL" ]] || {
        printf '[ha-deploy] ERROR: tarball not found: %s\n' "$TARBALL" >&2
        return 2
    }
    mkdir -p "$cc"

    log "backup: previous install -> jolt.bak"
    rm -rf "$cc/jolt.bak"
    if [[ -d "$cc/jolt" ]]; then
        cp -a "$cc/jolt" "$cc/jolt.bak"
    else
        log "no previous install to back up"
    fi

    log "unpack: $TARBALL -> $cc"
    if ((DRY)); then
        # Fixture unpack: copy the tarball's sibling jolt/ payload when the
        # rig stages one, otherwise touch the directory so the layout exists.
        if [[ -d "$(dirname "$TARBALL")/jolt" ]]; then
            rm -rf "$cc/jolt"
            cp -a "$(dirname "$TARBALL")/jolt" "$cc/jolt"
        else
            mkdir -p "$cc/jolt"
        fi
    else
        tar xzf "$TARBALL" -C "$cc"
    fi

    local rc=0
    run_check || rc=$?
    if ((rc == 0)); then
        run_restart || rc=$?
    fi
    if ((rc == 0)); then
        run_verify || rc=$?
    fi

    if ((rc != 0)); then
        log "deploy failed (rc=$rc) — rolling back"
        local had_backup=0
        if have_backup; then
            had_backup=1
        fi
        restore_backup
        if ((DRY == 0)) && ((had_backup)); then
            run_restart || log "rollback restart failed — manual intervention required"
        fi
        return 1
    fi

    write_marker
    log "deploy green"
    return 0
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi