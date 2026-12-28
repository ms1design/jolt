#!/usr/bin/env bash
# dev-down.sh — tear the dev stack down.
#
#   scripts/dev-down.sh          # down + volumes: full clean slate
#                                # (dev/ha-config is reseeded on next up)
#   scripts/dev-down.sh --keep   # stop, but keep volumes/config
#
# Any other args are forwarded to docker compose down verbatim.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

args=(-v)
if [[ "${1:-}" == "--keep" ]]; then
    args=()
    shift
fi

printf '[dev-down] docker compose down %s\n' "${args[*]:-(none)}"
exec docker compose -f dev/docker-compose.yml down "${args[@]:+${args[@]}}" "$@"
