#!/usr/bin/env bash
# check-version.sh — version==tag enforcement.
#
# HACS Marketplace refuses an install unless manifest.json version == git
# tag; the agent package version must track the same release. This script
# wires that gate into ci + release:
#
#   check-version.sh [EXPECTED_TAG]
#
# - EXPECTED_TAG given (e.g. "v1.2.3"): a leading "v" is stripped, and
#   client/jolt_agent/__init__.py __version__, custom_components/jolt/manifest.json
#   version, and frontend/package.json version must all equal it.
# - No argument: uses `git describe --tags --exact-match` when HEAD is
#   exactly on a tag; otherwise falls back to a cross-check that the three
#   versions agree with each other (branch/PR builds).
#
# Test seams (env overrides, used by tests/test_ci_assets.py):
#   CLIENT_INIT     path to the agent __init__.py   (default: client/…/__init__.py)
#   MANIFEST_JSON    path to the integration manifest.json
#   FRONTEND_PACKAGE path to frontend/package.json
#
# Exit codes: 0 consistent · 1 mismatch · 2 unreadable/invalid input.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
client_init="${CLIENT_INIT:-$repo_root/client/jolt_agent/__init__.py}"
manifest_json="${MANIFEST_JSON:-$repo_root/custom_components/jolt/manifest.json}"
frontend_package="${FRONTEND_PACKAGE:-$repo_root/frontend/package.json}"

die() { printf '[check-version] ERROR: %s\n' "$1" >&2; exit "${2:-2}"; }

read_client_version() {
    local file="$1"
    [[ -f "$file" ]] || die "agent __init__.py not readable: $file"
    sed -n 's/^__version__[[:space:]]*=[[:space:]]*"\([0-9][^"]*\)".*/\1/p' "$file" \
        | head -n1
}

read_manifest_version() {
    local file="$1"
    [[ -f "$file" ]] || die "manifest.json not readable: $file"
    sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([0-9][^"]*\)".*/\1/p' "$file" \
        | head -n1
}

read_frontend_version() {
    local file="$1"
    [[ -f "$file" ]] || die "frontend/package.json not readable: $file"
    sed -n 's/^[[:space:]]*"version"[[:space:]]*:[[:space:]]*"\([0-9][^"]*\)".*/\1/p' "$file" \
        | head -n1
}

client_version="$(read_client_version "$client_init")"
manifest_version="$(read_manifest_version "$manifest_json")"
frontend_version="$(read_frontend_version "$frontend_package")"
[[ -n "$client_version" ]] || die "could not parse __version__ from $client_init"
[[ -n "$manifest_version" ]] || die "could not parse version from $manifest_json"
[[ -n "$frontend_version" ]] || die "could not parse version from $frontend_package"

expected_tag="${1:-}"
if [[ -z "$expected_tag" ]]; then
    expected_tag="$(git -C "$repo_root" describe --tags --exact-match 2>/dev/null || true)"
fi

if [[ -z "$expected_tag" ]]; then
    # No tag context (branch/PR build): cross-check only.
    if [[ "$client_version" != "$manifest_version" ]] || [[ "$frontend_version" != "$manifest_version" ]]; then
        die "version drift without a tag: agent $client_version manifest $manifest_version frontend $frontend_version" 1
    fi
    printf '[check-version] OK: no tag context; agent == manifest == frontend (%s)\n' "$client_version"
    exit 0
fi

expected_version="${expected_tag#v}"
if [[ "$client_version" != "$expected_version" ]] || [[ "$manifest_version" != "$expected_version" ]] || [[ "$frontend_version" != "$expected_version" ]]; then
    die "tag $expected_tag expects version $expected_version, but agent=$client_version manifest=$manifest_version frontend=$frontend_version" 1
fi
printf '[check-version] OK: tag %s == agent == manifest == frontend (%s)\n' "$expected_tag" "$expected_version"
exit 0