#!/usr/bin/env bash
# jolt-agent uninstaller — thin wrapper around `install.sh --uninstall`
# (single implementation). Residue-free: unit, user, polkit /
# sudoers / helper, avahi file, /opt + state dirs (token, device-id).
#
# Usage: sudo bash uninstall.sh [--dry-run]
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

exec bash "${SCRIPT_DIR}/install.sh" --uninstall "$@"