#!/usr/bin/env bash
# ha-verify.sh — REST verify + smoke for a deployed jolt integration
# verify step of the deploy sequence. Runs where the HA REST API is reachable
# (deploy-ha runs it on the target against localhost).
#
# Sequence:
#   poll   GET <rest-url>/api/ with the bearer token until 200 (<=120 s;
#          the API 503s during a restart — expected).
#   smoke  GET /api/states/sensor.<dev>_cpu_utilization must carry a
#          last_updated timestamp, and
#          /api/config/config_entries/entry?domain=jolt must be non-empty.
#
# Usage:
#   ha-verify.sh --rest-url http://127.0.0.1:8123 --token <long-lived> \
#                [--entity sensor.dev_cpu_utilization] [--timeout 120]
#
# Sourcing contract (ha-deploy.sh sources this): functions set/read the
# HA_VERIFY_URL / HA_VERIFY_TOKEN / HA_VERIFY_ENTITY globals and NEVER
# exit — they return non-zero on failure so the caller can roll back.
#
# Tooling: curl required; jq OR python3 for JSON (jq preferred, matching
# scripts/e2e_lan.sh). Exit 0 green · 1 verify/smoke failure · 2 bad input.
set -euo pipefail

log() { printf '[ha-verify] %s\n' "$*"; }

have_jq() { command -v jq >/dev/null 2>&1; }

# ha_api <path> — GET <url><path> with bearer; prints body.
ha_api() {
    curl -sS -f -H "Authorization: Bearer ${HA_VERIFY_TOKEN}" \
        "${HA_VERIFY_URL}$1"
}

# ha_poll_api — wait until GET /api/ answers 200 within the timeout.
ha_poll_api() {
    local deadline=$((SECONDS + HA_VERIFY_TIMEOUT))
    while true; do
        if curl -sS -f -o /dev/null -H "Authorization: Bearer ${HA_VERIFY_TOKEN}" \
            "${HA_VERIFY_URL}/api/"; then
            log "REST API is up"
            return 0
        fi
        if ((SECONDS >= deadline)); then
            log "REST API did not come up within ${HA_VERIFY_TIMEOUT}s"
            return 1
        fi
        sleep 2
    done
}

# ha_smoke — entity freshness + jolt config entry present.
ha_smoke() {
    local states entries
    if [[ -n "${HA_VERIFY_ENTITY:-}" ]]; then
        if ! states="$(ha_api "/api/states/${HA_VERIFY_ENTITY}")"; then
            log "smoke entity ${HA_VERIFY_ENTITY} not reachable"
            return 1
        fi
        if ! printf '%s' "$states" | grep -q '"last_updated"'; then
            log "smoke entity payload has no last_updated"
            return 1
        fi
        log "smoke entity ${HA_VERIFY_ENTITY} present"
    fi
    if ! entries="$(ha_api '/api/config/config_entries/entry?domain=jolt')"; then
        log "config-entry query failed"
        return 1
    fi
    if have_jq; then
        if [[ "$(printf '%s' "$entries" | jq 'length')" -lt 1 ]]; then
            log "no jolt config entries found"
            return 1
        fi
    else
        if ! command -v python3 >/dev/null 2>&1; then
            log "jq or python3 required"
            return 1
        fi
        if ! printf '%s' "$entries" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin) else 1)'; then
            log "no jolt config entries found"
            return 1
        fi
    fi
    log "smoke passed: jolt config entry loaded"
    return 0
}

# ha_verify_all — poll + smoke; returns non-zero on any failure.
ha_verify_all() {
    if [[ -z "${HA_VERIFY_URL:-}" || -z "${HA_VERIFY_TOKEN:-}" ]]; then
        log "HA_VERIFY_URL / HA_VERIFY_TOKEN not set"
        return 2
    fi
    HA_VERIFY_ENTITY="${HA_VERIFY_ENTITY:-}"
    HA_VERIFY_TIMEOUT="${HA_VERIFY_TIMEOUT:-120}"
    command -v curl >/dev/null 2>&1 || { log "curl is required"; return 2; }
    have_jq || command -v python3 >/dev/null 2>&1 || { log "jq or python3 required"; return 2; }
    ha_poll_api || return 1
    ha_smoke
}

main() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --rest-url) HA_VERIFY_URL="$2"; shift 2 ;;
            --token) HA_VERIFY_TOKEN="$2"; shift 2 ;;
            --entity) HA_VERIFY_ENTITY="$2"; shift 2 ;;
            --timeout) HA_VERIFY_TIMEOUT="$2"; shift 2 ;;
            *) log "bad argument: $1"; exit 2 ;;
        esac
    done
    ha_verify_all
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi