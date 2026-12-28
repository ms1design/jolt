#!/usr/bin/env bash
# ha-check.sh — door-specific validate/restart commands for the HA test box
# validate door. Runs ON the HA target.
#
# Doors (HA_TARGET):
#   container — docker compose HA (container name via HA_CONTAINER):
#       check:   docker exec <container> python -m homeassistant \
#                    --script check_config --config /config
#       restart: docker restart <container>
#   haos222 — HAOS via the developer Dropbear on port 22222 (root SSH):
#       check:   bash -lc "ha core check"
#       restart: bash -lc "ha core restart"
#     The `bash -lc` wrap is mandatory: non-interactive SSH sessions lack
#     SUPERVISOR_TOKEN and bare `ha …` answers 401 (documented addon gotcha).
#
# Usage:
#   ha-check.sh --door container|haos222 check
#   ha-check.sh --door container|haos222 restart
#
# Sourced helpers: ha_check_door <door>, ha_restart_door <door>. Env seams
# parametrization:
#   HA_CHECK_CMD / HA_RESTART_CMD — replace the door command entirely
#     (dry-run test rigs, dev containers, non-standard installs).
#   HA_CONTAINER — the container name for the ``container`` door (default
#     ``homeassistant``). Compose stacks: the generated name
#     ``<project>-<service>-1`` (``docker ps`` shows it) — this is also the
#     dev-stack retarget hook (docs/CI.md).
set -euo pipefail

log() { printf '[ha-check] %s\n' "$*"; }

ha_check_door() {
    local door="$1"
    if [[ -n "${HA_CHECK_CMD:-}" ]]; then
        log "check via HA_CHECK_CMD override"
        bash -lc "$HA_CHECK_CMD"
        return 0
    fi
    case "$door" in
        container)
            docker exec "${HA_CONTAINER:-homeassistant}" \
                python -m homeassistant --script check_config --config /config
            ;;
        haos222)
            bash -lc "ha core check"
            ;;
        *)
            printf '[ha-check] ERROR: unknown door %q (container|haos222)\n' "$door" >&2
            return 2
            ;;
    esac
}

ha_restart_door() {
    local door="$1"
    if [[ -n "${HA_RESTART_CMD:-}" ]]; then
        log "restart via HA_RESTART_CMD override"
        bash -lc "$HA_RESTART_CMD"
        return 0
    fi
    case "$door" in
        container)
            docker restart "${HA_CONTAINER:-homeassistant}"
            ;;
        haos222)
            bash -lc "ha core restart"
            ;;
        *)
            printf '[ha-check] ERROR: unknown door %q (container|haos222)\n' "$door" >&2
            return 2
            ;;
    esac
}

main() {
    local door="" action=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --door) door="$2"; shift 2 ;;
            check|restart) action="$1"; shift ;;
            *) printf '[ha-check] ERROR: bad argument %q\n' "$1" >&2; return 2 ;;
        esac
    done
    [[ -n "$door" && -n "$action" ]] || {
        printf '[ha-check] ERROR: need --door and check|restart\n' >&2
        return 2
    }
    if [[ "$action" == "check" ]]; then
        log "validating config (door: $door)"
        ha_check_door "$door"
    else
        log "restarting HA (door: $door)"
        ha_restart_door "$door"
    fi
}

# Only run main() when executed, not when sourced (ha-deploy.sh sources this).
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi