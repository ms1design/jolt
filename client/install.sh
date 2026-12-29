#!/usr/bin/env bash
# jolt-agent installer — the 8-step provisioning contract.
#
# One command on a Jetson / DGX Spark host:
#   curl -fsSL https://raw.githubusercontent.com/ms1design/jolt/<tag>/client/install.sh | sudo bash
#
# Idempotent: re-running is safe (existing user/token/device-id are kept).
# Migration: re-running on a legacy `jetson-agent` install migrates in
# place (old unit stopped, state copied, old artifacts cleaned up — see the
# migration section).
# Rollback: any failure undoes this run's changes and exits non-zero with a
# journal hint. `--dry-run` prints the full plan (rendered unit + avahi file)
# without touching the system — CI runs exactly that mode.
#
# Host tools (``python3``, ``systemctl``, ``apt-get``, ``sudo``) are
# PATH-resolved on purpose: the installer runs on bare/host images and CI's
# dry-run stubs PATH; the installed agent's privileged runtime calls use
# absolute paths (client/jolt_agent/binaries.py).
#
# Path overrides for testability:
#   JOLT_AGENT_ROOT=/fake/prefix   → opt root $PREFIX/opt/jolt-agent,
#                                       state dir $PREFIX/var/lib/jolt-agent
#   JOLT_AGENT_BASE_URL=<url>      → release/manifest base (default: this
#                                       project's GitHub releases — assets
#                                       live at releases/download/v<ver>/)
set -Eeuo pipefail

# ---------------------------------------------------------------- constants

readonly SERVICE_NAME="jolt-agent"
readonly SERVICE_USER="jolt-agent"
readonly JTOP_GROUP="jtop"
readonly JTOP_FLOOR="7.2.0"          # Thor needs >=7.2.0
readonly AGENT_PORT="8720"
readonly MDNS_PORT="5353"
readonly MDNS_TYPE="_jolt._tcp"

readonly DEFAULT_BASE_URL="https://github.com/ms1design/jolt"
readonly DEFAULT_OPT_ROOT="/opt/jolt-agent"
readonly DEFAULT_STATE_DIR="/var/lib/jolt-agent"   # sudoers invariant

# System destinations (assets — contents installed verbatim).
readonly UNIT_DST="/etc/systemd/system/${SERVICE_NAME}.service"
readonly POLKIT_DST="/etc/polkit-1/rules.d/50-jolt-agent.rules"
readonly SUDOERS_DST="/etc/sudoers.d/50-jolt-agent"
readonly HELPER_DST="/usr/local/sbin/jolt-drop-caches"
readonly AVAHI_DST="/etc/avahi/services/jolt.service"

# Legacy (jetson-agent) artifact locations — on-device migration (see
# the migration section below). Plain assignments, NOT readonly:
# tests/test_install.sh re-point them at tmp paths when they source this
# file. The legacy install announced itself through its own avahi file
# (/etc/avahi/services/jetson-ha.service, type _jetson-ha._tcp) — the new
# install publishes jolt.service/_jolt._tcp and phase C retires the old
# file, so no phantom announcement survives the rename.
LEGACY_SERVICE_NAME="jetson-agent"
LEGACY_AVHI_DST="/etc/avahi/services/jetson-ha.service"
LEGACY_OPT_ROOT="/opt/${LEGACY_SERVICE_NAME}"
LEGACY_STATE_DIR="/var/lib/${LEGACY_SERVICE_NAME}"
LEGACY_UNIT_DST="/etc/systemd/system/${LEGACY_SERVICE_NAME}.service"
LEGACY_POLKIT_DST="/etc/polkit-1/rules.d/50-${LEGACY_SERVICE_NAME}.rules"
LEGACY_SUDOERS_DST="/etc/sudoers.d/50-${LEGACY_SERVICE_NAME}"
LEGACY_HELPER_DST="/usr/local/sbin/${LEGACY_SERVICE_NAME}-drop-caches"

# ---------------------------------------------------------------- globals

# curl-pipe-bash has no script path (BASH_SOURCE is empty); keep the local
# checkout lookup only when there is a real directory.
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
    SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
else
    SCRIPT_DIR=""
fi

BASE_URL="${JOLT_AGENT_BASE_URL:-$DEFAULT_BASE_URL}"
ROOT_PREFIX="${JOLT_AGENT_ROOT:-}"
if [[ -n "$ROOT_PREFIX" ]]; then
    OPT_ROOT="${ROOT_PREFIX%/}/opt/jolt-agent"
    STATE_DIR="${ROOT_PREFIX%/}/var/lib/jolt-agent"
    LEGACY_OPT_ROOT="${ROOT_PREFIX%/}/opt/${LEGACY_SERVICE_NAME}"
    LEGACY_STATE_DIR="${ROOT_PREFIX%/}/var/lib/${LEGACY_SERVICE_NAME}"
else
    OPT_ROOT="$DEFAULT_OPT_ROOT"
    STATE_DIR="$DEFAULT_STATE_DIR"
fi

DRY_RUN=0
ARG_VERSION=""
ARG_TOKEN=""
NO_MDNS=0
UNINSTALL=0
REGEN_ID=0
WITH_SYSTEM_JTOP=0
# Device-tree serial node (test seam): the installer always
# reads the real node in production; the test harness points this at a fake
# file to exercise the serial-persist branch without device hardware.
SERIAL_NODE="/proc/device-tree/serial-number"

# Rollback bookkeeping: what THIS run created/touched (partial undo on ERR).
CLEANUP_FILES=()
CLEANUP_DIRS=()
PREV_CURRENT=""
CREATED_USER=0
CREATED_STATE=0
FAILED=0

# Migration bookkeeping (see the migration section): LEGACY_FOUND — a
# legacy install was detected; LEGACY_UNIT_PRESENT — its unit file
# existed at detection (rollback can re-enable it); MIGRATED_STATE — this
# run copied legacy state into STATE_DIR (rollback must remove the copy).
LEGACY_FOUND=0
LEGACY_UNIT_PRESENT=0
MIGRATED_STATE=0

# ---------------------------------------------------------------- helpers

say()  { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Run a command (or, in dry-run, print it quoted).
do_run() {
    if (( DRY_RUN )); then
        local q=() arg
        for arg in "$@"; do q+=("$(printf '%q' "$arg")"); done
        printf '[dry-run] %s\n' "${q[*]}"
    else
        "$@"
    fi
}

# Emit a rendered file: dry-run prints it between markers (testable), real
# run installs it with the given mode/owner via `install`.
emit_file() { # $1=dst $2=mode $3=src-file [$4=owner] [$5=group]
    local dst="$1" mode="$2" src="$3" owner="${4:-root}" group="${5:-root}"
    if (( DRY_RUN )); then
        printf '### FILE %s mode=%s owner=%s\n' "$dst" "$mode" "$owner"
        cat -- "$src"
        printf '### END %s\n' "$dst"
    else
        # Track only files THIS run created (rollback must not destroy a
        # pre-existing install on a re-run).
        local preexisting=0
        [[ -e "$dst" ]] && preexisting=1
        install -D -m "$mode" -o "$owner" -g "$group" "$src" "$dst"
        (( preexisting )) || CLEANUP_FILES+=("$dst")
    fi
}

# Write dynamic content (token/device-id) to a state file.
emit_state_file() { # $1=dst $2=mode $3=content
    local dst="$1" mode="$2" content="$3"
    if (( DRY_RUN )); then
        printf '### FILE %s mode=%s owner=%s\n' "$dst" "$mode" "$SERVICE_USER"
        printf '%s\n' "<content omitted in dry-run>"
        printf '### END %s\n' "$dst"
    else
        install -d -m 0700 -o "$SERVICE_USER" -g "$JTOP_GROUP" "$STATE_DIR"
        local preexisting=0 tmp
        [[ -e "$dst" ]] && preexisting=1
        tmp="$(mktemp "${dst}.XXXXXX")"
        printf '%s\n' "$content" > "$tmp"
        chmod "$mode" "$tmp"
        chown "${SERVICE_USER}:${JTOP_GROUP}" "$tmp"
        mv -f -- "$tmp" "$dst"
        (( preexisting )) || CLEANUP_FILES+=("$dst")
    fi
}

xml_escape() { sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

# TXT budget parity: fit the avahi board
# value the way the agent's ``build_txt_records`` does — sanitize (no "=",
# printable-only, whitespace collapsed), then truncate so the TOTAL record
# set (1 length byte per record) stays within the 200 B wire budget.
# UTF-8-safe byte truncation: never cuts a multi-byte character. The value
# is fitted BEFORE XML escaping — the same order the agent uses, so the
# installer's file and the agent's render stay byte-identical (the
# idempotent-overwrite invariant of ``write_avahi_service_file``).
txt_fit_board() { # $1=board $2=device_id $3=api_port $4=fw — echoes fitted value
    python3 -c '
import sys

TXT_MAX_BYTES = 200  # mirrors jolt_agent.mdns.TXT_MAX_BYTES


def sanitize(raw: str) -> str:
    cleaned = raw.replace("=", " ")
    cleaned = "".join(ch for ch in cleaned if ch.isprintable())
    return " ".join(cleaned.split())


board, device_id, api_port, fw = sys.argv[1:5]
fixed = [
    f"id={sanitize(device_id)}",
    "v=1",
    f"api={api_port}",
    f"fw={sanitize(fw)}",
    "auth=token",
]
fixed_wire = sum(1 + len(record.encode("utf-8")) for record in fixed)
budget = max(0, TXT_MAX_BYTES - fixed_wire - 1 - len("board="))

board = sanitize(board)
encoded = board.encode("utf-8")
if len(encoded) > budget:
    board = encoded[:budget].decode("utf-8", errors="ignore")
print(board)
' "$1" "$2" "$3" "$4"
}

# Asset resolution: prefer a local checkout, fall back to the unpacked
# release tarball (the curl-pipe-bash flow has no client/ tree next to it).
asset_src() { # $1=relative path under client/ ; echoes resolved path or ""
    local rel="$1"
    if [[ -n "$SCRIPT_DIR" && -f "${SCRIPT_DIR}/${rel}" ]]; then
        printf '%s\n' "${SCRIPT_DIR}/${rel}"
    elif [[ -n "$RELEASE_DIR" && -f "${RELEASE_DIR}/${rel}" ]]; then
        printf '%s\n' "${RELEASE_DIR}/${rel}"
    else
        printf ''
    fi
}

RELEASE_DIR=""   # set once the release tarball is unpacked (real runs)

require_root() {
    if (( ! DRY_RUN )) && (( EUID != 0 )); then
        die "must run as root (try: sudo bash install.sh ...)"
    fi
}

usage() {
    cat <<'EOF'
Usage: install.sh [options]

Options:
  --version <x.y.z>   Agent release version to install (default: stable
                      channel from the release manifest)
  --token <tok>      Use this bearer token instead of generating one
  --no-mdns          Skip mDNS advertisement (avahi file + 5353/udp rule);
                      the agent's embedded zeroconf fallback applies
  --uninstall        Remove the agent completely (unit, user, files, state)
  --regen-id         Force a fresh UUIDv4 device id (cloned-device advice)
  --with-system-jtop Accepted for compatibility (the pinned system
                      jetson-stats + jtop.service are ensured on every
                      install — the telemetry providers require them)
  --dry-run          Print the full plan incl. rendered unit/avahi file;
                      touch nothing
  -h, --help         This help

Environment:
  JOLT_AGENT_ROOT       Prefix override (fakeroot-ish, for tests)
  JOLT_AGENT_BASE_URL   Release/manifest base URL override
EOF
}

# ---------------------------------------------------------------- arg parsing

parse_args() {
    while (( $# > 0 )); do
        case "$1" in
            --version)
                [[ $# -ge 2 ]] || die "--version needs an argument"
                ARG_VERSION="$2"; shift 2 ;;
            --token)
                [[ $# -ge 2 ]] || die "--token needs an argument"
                ARG_TOKEN="$2"; shift 2 ;;
            --no-mdns)    NO_MDNS=1; shift ;;
            --uninstall)  UNINSTALL=1; shift ;;
            --regen-id)   REGEN_ID=1; shift ;;
            --with-system-jtop) WITH_SYSTEM_JTOP=1; shift ;;  # compat no-op (SC2034 silenced via use below)
            --dry-run)     DRY_RUN=1; shift ;;
            -h|--help)     usage; exit 0 ;;
            *)              usage >&2; die "unknown option: $1" ;;
        esac
    done
    if [[ -n "$ARG_VERSION" && ! "$ARG_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.]+)?$ ]]; then
        die "invalid --version '$ARG_VERSION' (expected x.y.z)"
    fi
}

# ---------------------------------------------------------------- rollback

rollback() {
    if (( FAILED )); then return 0; fi
    FAILED=1
    warn "install failed — rolling back this run's changes"
    local f
    for f in "${CLEANUP_FILES[@]-}"; do
        [[ -n "$f" ]] && rm -f -- "$f"
    done
    for f in "${CLEANUP_DIRS[@]-}"; do
        [[ -n "$f" ]] && rm -rf -- "$f"
    done
    if [[ -n "$PREV_CURRENT" ]]; then
        ln -sfn "$PREV_CURRENT" "${OPT_ROOT}/current" || true
    fi
    if (( CREATED_USER )); then
        userdel "$SERVICE_USER" 2>/dev/null || true
    fi
    if (( CREATED_STATE )); then
        rm -rf -- "$STATE_DIR"
    fi
    # Migration interlock: undo THIS run's state copy (the legacy source is
    # intact until the success-path cleanup) and put the old unit back, so a
    # failed migration leaves the host exactly as it was found.
    if (( MIGRATED_STATE )); then
        rm -rf -- "$STATE_DIR"
    fi
    if (( LEGACY_FOUND && LEGACY_UNIT_PRESENT )); then
        systemctl enable --now "${LEGACY_SERVICE_NAME}.service" 2>/dev/null \
            || warn "could not re-enable ${LEGACY_SERVICE_NAME}.service — check: systemctl status ${LEGACY_SERVICE_NAME}"
    fi
    if [[ -f "$UNIT_DST" ]] && (( ! DRY_RUN )); then
        systemctl daemon-reload || true
    fi
    warn "rollback done; for details: journalctl -u ${SERVICE_NAME} -e"
    exit 1
}

trap rollback ERR

# ------------------------------------------------ on-device migration -----
#
# The legacy release shipped as ``jetson-agent`` (unit, system user,
# /opt/jetson-agent, /var/lib/jetson-agent, sudoers/polkit/helper). Re-running
# THIS installer on such a host migrates in place, in three phases:
#
#   A. detect + stop  — probe every legacy artifact path; on a hit, stop and
#      disable the old unit BEFORE anything touches state (the copy must not
#      race a still-running old agent writing token/device-id).
#   B. state copy     — legacy state dir → new state dir, a COPY never a
#      move: legacy data survives until the whole install has succeeded.
#      State filenames are rename-invariant (device-id, token, token.prev,
#      token.rotating, upgrade-state.json), so the copy preserves identity,
#      token and history byte-for-byte. The device-id hash-key rename in the
#      agent only affects the machine-id derivation fallback — nothing here
#      to migrate; the persisted device-id file wins.
#   C. cleanup        — after the new install is fully up: best-effort,
#      logged removal of old unit/sudoers/polkit/helper/opt-root/state-dir/
#      user + the legacy avahi announcement (the rename gave the new install
#      its own service file). Never touches ufw (frozen/same-spec).
#
# The OLD agent's self-update cannot cross the rename (its shipped upgrade
# code hard-codes the jetson-agent wheel/unit/root), so this installer re-run
# is the transition mechanism — the agent-side upgrade stays jolt-internal
# from here on. A failed run rolls back to the old unit (see rollback()).

detect_legacy() {
    LEGACY_FOUND=0
    LEGACY_UNIT_PRESENT=0
    if [[ -e "$LEGACY_STATE_DIR" || -e "$LEGACY_OPT_ROOT" || -e "$LEGACY_UNIT_DST" \
        || -e "$LEGACY_SUDOERS_DST" || -e "$LEGACY_POLKIT_DST" || -e "$LEGACY_HELPER_DST" ]] \
        || getent passwd "$LEGACY_SERVICE_NAME" >/dev/null 2>&1; then
        LEGACY_FOUND=1
        if [[ -f "$LEGACY_UNIT_DST" ]]; then
            LEGACY_UNIT_PRESENT=1
        fi
        say "Detected a previous ${LEGACY_SERVICE_NAME} install — migrating to ${SERVICE_NAME}"
    fi
    return 0
}

legacy_stop() {
    (( LEGACY_FOUND )) || return 0
    say "[migration] stopping ${LEGACY_SERVICE_NAME}.service"
    do_run systemctl disable --now "${LEGACY_SERVICE_NAME}.service" || true
}

legacy_migrate_state() {
    (( LEGACY_FOUND )) || return 0
    [[ -d "$LEGACY_STATE_DIR" ]] || return 0
    if [[ -d "$STATE_DIR" && -n "$(ls -A -- "$STATE_DIR" 2>/dev/null)" ]]; then
        # Already migrated (or independently provisioned): never clobber —
        # the new state may hold a rotated token. Legacy stays for review.
        warn "state dir ${STATE_DIR} already populated — keeping it; legacy state left in place at ${LEGACY_STATE_DIR}"
        return 0
    fi
    say "[migration] copying legacy state ${LEGACY_STATE_DIR} -> ${STATE_DIR}"
    do_run mkdir -p "$STATE_DIR"
    if ! do_run cp -a "${LEGACY_STATE_DIR}/." "$STATE_DIR/"; then
        warn "state copy failed — removing the partial copy at ${STATE_DIR}"
        (( DRY_RUN )) || rm -rf -- "$STATE_DIR"
        return 1
    fi
    if (( ! DRY_RUN )); then
        chmod 0700 "$STATE_DIR"
        chown -R "${SERVICE_USER}:${JTOP_GROUP}" "$STATE_DIR" \
            || warn "could not chown migrated state to ${SERVICE_USER} — verify ownership before relying on the agent"
        MIGRATED_STATE=1
    fi
}

legacy_cleanup() {
    (( LEGACY_FOUND )) || return 0
    say "[migration] removing previous ${LEGACY_SERVICE_NAME} artifacts (best effort)"
    if (( DRY_RUN )); then
        local p
        for p in "$LEGACY_UNIT_DST" "$LEGACY_SUDOERS_DST" "$LEGACY_POLKIT_DST" "$LEGACY_HELPER_DST"; do
            printf '[dry-run] rm -f %s\n' "$p"
        done
        printf '[dry-run] rm -f %s\n' "$LEGACY_AVHI_DST"
        printf '[dry-run] rm -rf %s\n' "$LEGACY_OPT_ROOT"
        printf '[dry-run] rm -rf %s\n' "$LEGACY_STATE_DIR"
        printf '[dry-run] userdel %s (if present)\n' "$LEGACY_SERVICE_NAME"
        printf '[dry-run] systemctl daemon-reload\n'
        return 0
    fi
    do_run rm -f "$LEGACY_UNIT_DST" || true
    do_run systemctl daemon-reload || true
    do_run rm -f "$LEGACY_SUDOERS_DST" || true
    do_run rm -f "$LEGACY_POLKIT_DST" || true
    do_run rm -f "$LEGACY_HELPER_DST" || true
    # the legacy announcement rides the old service name — retire it with
    # the rest, the new agent publishes jolt.service/_jolt._tcp
    do_run rm -f "$LEGACY_AVHI_DST" || true
    do_run rm -rf "$LEGACY_OPT_ROOT" || true
    # Data was copied in phase B and the new install is verified up — now the
    # legacy state may go.
    if [[ -d "$LEGACY_STATE_DIR" ]]; then
        do_run rm -rf "$LEGACY_STATE_DIR" || true
    fi
    if getent passwd "$LEGACY_SERVICE_NAME" >/dev/null 2>&1; then
        do_run userdel "$LEGACY_SERVICE_NAME" || warn "userdel ${LEGACY_SERVICE_NAME} failed — remove it manually"
    fi
    say "[migration] cleanup complete"
}

# ---------------------------------------------------------------- step 1: deps

check_python() {
    if ! command -v python3 >/dev/null 2>&1; then
        die "python3 not found (>=3.10 required)"
    fi
    if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
        die "python3 >= 3.10 required (found: $(python3 --version 2>&1))"
    fi
    if ! python3 -c 'import ensurepip' >/dev/null 2>&1; then
        # python3-venv missing — install if missing
        do_run apt-get update -y
        do_run apt-get install -y python3-venv
    fi
    if ! python3 -m pip --version >/dev/null 2>&1; then
        # system pip missing — the jtop alignment needs it (the agent venv's
        # pip cannot own the system site-packages); install if missing
        do_run apt-get update -y
        do_run apt-get install -y python3-pip
    fi
}

check_curl() {
    command -v curl >/dev/null 2>&1 || die "curl not found (needed to fetch the release)"
}

# avahi: CHECK, don't assume (DGX OS may lack it).
AVAHISVC_PRESENT=0
check_avahi() {
    if (( DRY_RUN )); then
        # Dry-run always renders the avahi file so CI can assert its content.
        AVAHISVC_PRESENT=1
        return 0
    fi
    if command -v avahi-daemon >/dev/null 2>&1 || [[ -d /etc/avahi ]]; then
        AVAHISVC_PRESENT=1
    else
        warn "avahi not found — skipping static mDNS; the agent's embedded python-zeroconf fallback will advertise instead"
    fi
}

# ---------------------------------------------------------------- version resolution

MANIFEST_JSON=""

resolve_version() {
    if [[ -n "$ARG_VERSION" ]]; then
        say "Installing agent version ${ARG_VERSION}"
        return 0
    fi
    if (( DRY_RUN )); then
        ARG_VERSION="0.0.0"
        say "[dry-run] no --version given; manifest fetch skipped, using ${ARG_VERSION}"
        return 0
    fi
    say "No --version given; resolving stable channel from ${BASE_URL%/}/releases/latest/download/agent-manifest.json"
    local tmp
    tmp="$(mktemp)"
    if curl -fsSL -o "$tmp" "${BASE_URL%/}/releases/latest/download/agent-manifest.json"; then
        MANIFEST_JSON="$tmp"
        ARG_VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["stable"]["version"])' "$tmp")"
        [[ -n "$ARG_VERSION" ]] || die "manifest has no stable.version"
    else
        rm -f -- "$tmp"
        die "cannot resolve version: pass --version <x.y.z> (manifest fetch failed)"
    fi
}

# jetson-stats pin from the manifest (client/service minor-version match),
# else the supported-module floor.
jtop_pin() {
    if [[ -n "$MANIFEST_JSON" ]]; then
        python3 -c 'import json,sys; v=json.load(open(sys.argv[1])).get("stable",{}).get("jetson_stats",""); print(v or "")' "$MANIFEST_JSON" 2>/dev/null || true
    else
        printf ''
    fi
}

# ---------------------------------------------------------------- step 3: user, groups, state

ensure_user_and_group() {
    if ! getent group "$JTOP_GROUP" >/dev/null 2>&1; then
        do_run groupadd --system "$JTOP_GROUP"
    fi
    if ! getent passwd "$SERVICE_USER" >/dev/null 2>&1; then
        do_run useradd --system --no-create-home --shell /usr/sbin/nologin \
            --gid "$JTOP_GROUP" "$SERVICE_USER"
        CREATED_USER=1
    else
        do_run usermod -aG "$JTOP_GROUP" "$SERVICE_USER"
    fi
}

ensure_state_dir() {
    if [[ ! -d "$STATE_DIR" ]]; then
        if (( DRY_RUN )); then
            printf '[dry-run] mkdir -m 0700 -o %s %s\n' "$SERVICE_USER" "$STATE_DIR"
        else
            install -d -m 0700 -o "$SERVICE_USER" -g "$JTOP_GROUP" "$STATE_DIR"
            CREATED_STATE=1
        fi
    fi
}

# ---------------------------------------------------------------- step 4: device id

# Chain (installer side; the agent CLI documents the same semantics):
#   1. /proc/device-tree/serial-number  2. persisted device-id file
#   3. fresh UUIDv4 (0600). Never /etc/machine-id raw.
ensure_device_id() {
    local id_file="${STATE_DIR}/device-id" id="" persisted=0
    if [[ -f "$id_file" ]] && (( ! REGEN_ID )); then
        id="$(head -c 64 "$id_file" | tr -d '[:space:]')"
        [[ -n "$id" ]] && persisted=1
    fi
    # Dry-run never reads real hardware identity — deterministic placeholder
    # (CI diffs double-runs); an existing state file inside the prefix wins.
    if (( DRY_RUN )) && [[ -z "$id" ]]; then
        id="00000000-0000-4000-8000-000000000000"
        say "[dry-run] device-id: would resolve chain -> ${id_file} (placeholder shown)"
    fi
    if [[ -z "$id" && $REGEN_ID -eq 0 && -r "$SERIAL_NODE" ]]; then
        id="$(tr -d '\0' < "$SERIAL_NODE" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' || true)"
    fi
    if [[ -z "$id" ]] && (( ! DRY_RUN )); then
        id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
    fi
    # Persist WHATEVER id was resolved — the serial branch included: the
    # agent resolves serial-first and falls through to the
    # persisted file, so a serial node that later becomes unreadable must
    # not fork the identity into a fresh UUID. An existing persisted file
    # is untouched; --regen-id overwrites.
    if [[ -n "$id" ]] && (( ! DRY_RUN )) && (( ! persisted )); then
        emit_state_file "$id_file" 0600 "$id"
    fi
    DEVICE_ID="$id"
    DEVICE_ID8="${id:0:8}"
    say "device-id: ${DEVICE_ID8}… (source: ${id_file:-generated})"
}

# ---------------------------------------------------------------- step 5: token

TOKEN_GENERATED=0
ensure_token() {
    local token_file="${STATE_DIR}/token"
    if [[ -n "$ARG_TOKEN" ]]; then
        emit_state_file "$token_file" 0600 "$ARG_TOKEN"
        TOKEN_GENERATED=1
        TOKEN_VALUE="$ARG_TOKEN"
        return 0
    fi
    if (( DRY_RUN )); then
        TOKEN_VALUE="DRY-RUN-TOKEN"
    elif [[ ! -f "$token_file" ]]; then
        local tok
        tok="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
        emit_state_file "$token_file" 0600 "$tok"
        TOKEN_GENERATED=1
        TOKEN_VALUE="$tok"
    else
        # Existing token kept; read it for the avahi announcement but never
        # re-print it (TOKEN_GENERATED stays 0).
        TOKEN_VALUE="$(cat "$token_file")"
    fi
}

# ---------------------------------------------------------------- release fetch + venv

fetch_and_unpack_release() {
    local ver="$ARG_VERSION"
    local tarball="jolt-agent-${ver}.tar.gz"
    RELEASE_DIR="${OPT_ROOT}/releases/${ver}"
    if [[ -d "$RELEASE_DIR" ]] && (( ! DRY_RUN )); then
        say "release ${ver} already unpacked — skipping fetch"
        return 0
    fi
    local base="${BASE_URL%/}/releases/download/v${ver}"
    local staging="${STATE_DIR}/staging"
    do_run mkdir -p "$staging"
    do_run curl -fsSL -o "${staging}/${tarball}" "${base}/${tarball}"
    do_run curl -fsSL -o "${staging}/SHA256SUMS" "${base}/SHA256SUMS"
    # The root-run install creates staging with root ownership unless we
    # hand it back to the service user; the in-service self-upgrade runs as
    # jolt-agent and must be able to write (root-owned staging surfaced as a
    # generic "release download failed" PermissionError).
    if (( ! DRY_RUN )); then
        chown -R "${SERVICE_USER}:${JTOP_GROUP}" "$staging" \
            || warn "could not chown ${staging} to ${SERVICE_USER} — self-upgrade may fail"
    fi
    if (( ! DRY_RUN )); then
        (cd "$staging" && grep " ${tarball}\$" SHA256SUMS | sha256sum -c -) \
            || die "sha256 verification failed for ${tarball}"
        mkdir -p "$RELEASE_DIR"
        CLEANUP_DIRS+=("$RELEASE_DIR")
        tar -xzf "${staging}/${tarball}" -C "$RELEASE_DIR"
    fi
}

build_venv() {
    local ver="$ARG_VERSION"
    local venv="${RELEASE_DIR}/venv"
    local pin agent_ok=0 jtop_ok=0
    # Completeness, not bare existence: a self-upgrade- or failed-run-created
    # venv can have the console script but lack jetson-stats (never bundled in
    # the release wheelhouse), or carry the wrong agent version. Repair only
    # the missing pieces instead of rebuilding/reinstalling everything.
    if (( DRY_RUN )); then
        do_run python3 -m venv "$venv"
        pin="$(jtop_pin)"
        [[ -n "$pin" ]] || pin=">=${JTOP_FLOOR}"
        if [[ -d "${RELEASE_DIR}/wheelhouse" ]]; then
            # Offline: wheelhouse carries the agent wheel + runtime deps
            # (including jetson-stats); the PyPI install is a repair fallback.
            do_run "${venv}/bin/pip" install --no-index --find-links "${RELEASE_DIR}/wheelhouse" "jolt-agent==${ver}"
            do_run "${venv}/bin/pip" install "jetson-stats${pin}"
        else
            do_run "${venv}/bin/pip" install "${RELEASE_DIR}"
            do_run "${venv}/bin/pip" install "jetson-stats${pin}"
        fi
    else
        if [[ -x "${venv}/bin/jolt-agent" && -x "${venv}/bin/python" ]] \
            && "${venv}/bin/python" -c 'import sys; from importlib.metadata import version; sys.exit(0 if version("jolt-agent") == sys.argv[1] else 1)' "$ver" >/dev/null 2>&1; then
            agent_ok=1
        fi
        if [[ -x "${venv}/bin/python" ]] \
            && "${venv}/bin/python" -c 'import jtop' >/dev/null 2>&1; then
            jtop_ok=1
        fi
        if (( ! agent_ok )); then
            do_run python3 -m venv "$venv"
            if [[ -d "${RELEASE_DIR}/wheelhouse" ]]; then
                do_run "${venv}/bin/pip" install --no-index --find-links "${RELEASE_DIR}/wheelhouse" "jolt-agent==${ver}"
            else
                do_run "${venv}/bin/pip" install "${RELEASE_DIR}"
            fi
        fi
        if (( ! jtop_ok )) \
            && ! "${venv}/bin/python" -c 'import jtop' >/dev/null 2>&1; then
            pin="$(jtop_pin)"
            [[ -n "$pin" ]] || pin=">=${JTOP_FLOOR}"
            do_run "${venv}/bin/pip" install "jetson-stats${pin}"
        fi
    fi
    # jtop floor check inside the agent venv (system package untouched).
    if (( ! DRY_RUN )) && [[ -x "${venv}/bin/python" ]]; then
        if ! "${venv}/bin/python" -c 'import jtop' >/dev/null 2>&1; then
            warn "jtop not importable in the agent venv — the agent falls back to proc/nvidia-smi providers"
        fi
    fi
}

# Optional opt-in flag, kept for compatibility: the pinned system jetson-stats
# is ensured unconditionally by ensure_system_jetson_stats — the flag is a
# no-op retained so existing scripts/CI keep working.
maybe_system_jtop() {
    (( WITH_SYSTEM_JTOP )) || return 0  # referenced here: shellcheck SC2034
    : # legacy no-op (was: opt-in system jetson-stats; now unconditional)
}

# System jetson-stats alignment — the OTHER half of the client/service
# contract, and NOT optional: every telemetry provider rides the jtop socket,
# and its protocol is version-checked (agent venv client X vs system service
# Y mismatches are a fatal ``provider_down`` — Orin incident: 7.2.1 service
# vs 7.3.0 client). The venv pin is the truth; the system package is driven
# to EXACTLY that version (installed from scratch if absent — a host without
# system jetson-stats is the fresh-device case, not an exception), and the
# packaged unit (venv ``share/jetson_stats/jtop.service``) is installed
# verbatim so the service bit-for-bit matches the pin. The release wheelhouse
# carries a jetson-stats wheel as a jolt-agent dependency on aarch64 Linux;
# PyPI remains the repair fallback for cached/partial venvs.
# Never downgrades; never blocks the install: any failure degrades to a
# warning and the pre-existing alignment contract (pin == system at provision
# time) still holds on the happy path.
ensure_system_jetson_stats() {
    (( DRY_RUN )) && return 0
    local venv="${OPT_ROOT}/releases/${ARG_VERSION}/venv"
    [[ -x "${venv}/bin/python" ]] || return 0
    local venv_ver sys_ver aligned=0 was_active=0
    venv_ver="$("${venv}/bin/python" -c 'from importlib.metadata import version; print(version("jetson-stats"))' 2>/dev/null)" || return 0
    sys_ver="$(python3 -c 'from importlib.metadata import version; print(version("jetson-stats"))' 2>/dev/null)" || sys_ver=""
    systemctl is-active --quiet jtop.service && was_active=1
    if [[ -n "$sys_ver" ]] && [[ "$sys_ver" == "$venv_ver" ]]; then
        aligned=1  # already aligned — still (re)install the paired unit below
    elif [[ -n "$sys_ver" ]] \
        && [[ "$(printf '%s\n' "$sys_ver" "$venv_ver" | sort -V | head -1)" != "$sys_ver" ]]; then
        warn "system jetson-stats ${sys_ver} is NEWER than the agent pin ${venv_ver} — leaving it; verify client/service compatibility"
        return 0
    else
        if [[ -n "$sys_ver" ]]; then
            say "aligning system jetson-stats ${sys_ver} -> ${venv_ver} (client/service match)"
        else
            say "installing system jetson-stats ${venv_ver} (the jtop service every provider rides)"
        fi
        if ! python3 -m pip install --upgrade "jetson-stats==${venv_ver}" >/dev/null 2>&1; then
            python3 -m pip install --break-system-packages --upgrade "jetson-stats==${venv_ver}" >/dev/null 2>&1 \
                || { warn "system jetson-stats install failed — run: python3 -m pip install --break-system-packages 'jetson-stats==${venv_ver}', then restart jtop"; return 0; }
        fi
    fi
    # The native installer (jtop --install-service) copies the version-paired
    # unit shipped inside the system package, daemon-reloads and enables it —
    # the official jetson_stats provisioning path, no hand-rolled unit files.
    # Run through the SYSTEM interpreter: the service must match the system
    # site-packages, not the agent venv.
    if ! python3 -m jtop --install-service >/dev/null 2>&1; then
        warn "jtop --install-service failed — run it manually, then restart jtop (provider_down until then)"
        return 0
    fi
    # jtop --install-service enables and starts the unit without restarting an
    # already-active one. Restart only when the system package actually
    # changed: an unconditional restart drops /run/jtop.sock and stalls the
    # agent's ExecStartPre for up to 90 s (all sections unavailable) on every
    # same-version reinstall.
    if (( ! aligned && was_active )); then
        systemctl restart jtop.service 2>/dev/null \
            || warn "jtop.service restart failed — the old server keeps running; restart it manually"
    fi
}

flip_current() {
    local target="${OPT_ROOT}/releases/${ARG_VERSION}"
    if (( ! DRY_RUN )) && [[ -L "${OPT_ROOT}/current" ]]; then
        PREV_CURRENT="$(readlink -f "${OPT_ROOT}/current")"
    fi
    do_run mkdir -p "$OPT_ROOT"
    if (( DRY_RUN )); then
        printf '[dry-run] ln -sfn %s %s/current\n' "$target" "$OPT_ROOT"
    else
        mkdir -p "$OPT_ROOT"
        ln -sfn "$target" "${OPT_ROOT}/current"
    fi
}

# The agent self-upgrade runs as SERVICE_USER under ProtectSystem=strict:
# it must own OPT_ROOT (releases/ + current symlink) and have it in
# ReadWritePaths. Repair ownership on every install/re-run so older
# root-owned trees become self-upgradable.
ensure_opt_ownership() {
    (( DRY_RUN )) && return 0
    if [[ -d "$OPT_ROOT" ]]; then
        chown -R "${SERVICE_USER}:${JTOP_GROUP}" "$OPT_ROOT" \
            || warn "could not chown ${OPT_ROOT} to ${SERVICE_USER} — self-upgrade may fail"
    fi
}

# ---------------------------------------------------------------- step 6: unit

render_unit() { # $1=dst-file — writes rendered unit there
    local src
    src="$(asset_src unit/jolt-agent.service.in)"
    [[ -n "$src" ]] || die "unit template not found (looked in ${SCRIPT_DIR}/unit and ${RELEASE_DIR:-<none>})"
    sed -e "s|@OPT_ROOT@|${OPT_ROOT}|g" -e "s|@STATE_DIR@|${STATE_DIR}|g" "$src" > "$1"
}

install_unit() {
    local rendered
    rendered="$(mktemp)"
    render_unit "$rendered"
    emit_file "$UNIT_DST" 0644 "$rendered"
    if (( ! DRY_RUN )); then
        systemctl daemon-reload
        if ! systemctl is-enabled --quiet "$SERVICE_NAME" 2>/dev/null; then
            do_run systemctl enable "$SERVICE_NAME"
        fi
        do_run systemctl restart "$SERVICE_NAME"
        rm -f -- "$rendered"
    fi
}

# ---------------------------------------------------------------- step 7: mDNS

render_avahi() { # $1=dst-file — writes the avahi service XML there
    local board="unknown"
    if [[ -r /proc/device-tree/model ]]; then
        board="$(tr -d '\0' < /proc/device-tree/model | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    elif [[ -r /sys/devices/virtual/dmi/id/product_name ]]; then
        board="$(head -1 /sys/devices/virtual/dmi/id/product_name 2>/dev/null | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' || true)"
    fi
    # Mirror jolt_agent.mdns.render_avahi_service exactly (TXT budget, board
    # truncation, tk= token record, XML escaping) so the installer's file is
    # byte-identical to the agent's startup render: no rewrite/inotify race.
    python3 - "$board" "$DEVICE_ID" "$AGENT_PORT" "$ARG_VERSION" "$TOKEN_VALUE" <<'PY' > "$1"
import sys
from xml.sax.saxutils import escape

TXT_MAX_BYTES = 200
TXT_MAX_RECORD_BYTES = 255


def sanitize(raw: str) -> str:
    cleaned = raw.replace("=", " ")
    cleaned = "".join(ch if ch.isprintable() else "" for ch in cleaned)
    return " ".join(cleaned.split())


def xml_escape(raw: str) -> str:
    return escape(raw, {'"': "&quot;", "'": "&apos;"})


board, device_id, api_port, fw, token = sys.argv[1:6]
api_port = int(api_port)
board = sanitize(board)
records = [
    f"id={sanitize(device_id)}",
    "v=1",
    f"api={api_port}",
    f"board={board}",
    f"fw={sanitize(fw)}",
    "auth=token",
]
if token:
    token_record = f"tk={sanitize(token).replace(' ', '')}"
    minimal_wire = (
        sum(1 + len(r.encode("utf-8")) for r in records if not r.startswith(("board=", "fw=")))
        + 1 + len("board=")
        + 1 + len("fw=")
        + 1 + len(token_record.encode("utf-8"))
    )
    if len(token_record.encode("utf-8")) <= TXT_MAX_RECORD_BYTES and minimal_wire <= TXT_MAX_BYTES:
        records.append(token_record)
fixed_wire = sum(1 + len(r.encode("utf-8")) for r in records if not r.startswith("board="))
budget = max(0, TXT_MAX_BYTES - fixed_wire - 1 - len("board="))
encoded = board.encode("utf-8")
if len(encoded) > budget:
    board = encoded[:budget].decode("utf-8", errors="ignore")
records[3] = f"board={board}"
for index in (3, 4):
    total = sum(1 + len(r.encode("utf-8")) for r in records)
    if total <= TXT_MAX_BYTES:
        break
    records[index] = f"{records[index].partition('=')[0]}="

lines = [
    '<?xml version="1.0" standalone=\'no\'?>',
    '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">',
    "<service-group>",
    f'  <name replace-wildcards="yes">{xml_escape(f"%h-{device_id[:8]}")}</name>',
    "  <service>",
    "    <type>_jolt._tcp</type>",
    f"    <port>{api_port}</port>",
]
for record in records:
    lines.append(f"    <txt-record>{xml_escape(record)}</txt-record>")
lines += ["  </service>", "</service-group>", ""]
print("\n".join(lines), end="")
PY
}

install_mdns() {
    if (( NO_MDNS )); then
        say "--no-mdns: skipping avahi service file and ${MDNS_PORT}/udp firewall rule"
        return 0
    fi
    if (( ! AVAHISVC_PRESENT )); then
        warn "avahi absent — no static mDNS file; rely on the agent's zeroconf fallback"
        return 0
    fi
    local rendered
    rendered="$(mktemp)"
    render_avahi "$rendered"
    emit_file "$AVAHI_DST" 0644 "$rendered"
    # Agent-writable: the daemon re-renders the file at every start (and
    # after a token rotation) to keep the announcement — zero-touch ``tk``
    # included — in sync with its state. Root-owned 0644 in a root dir
    # would silence that update (the agent's best-effort write warns and
    # keeps the stale installer render).
    if (( ! DRY_RUN )); then
        chown "${SERVICE_USER}:${JTOP_GROUP}" "$AVAHI_DST" 2>/dev/null || true
    fi
    if (( ! DRY_RUN )); then
        rm -f -- "$rendered"
        # No reload here: the agent reloads avahi on startup AFTER its HTTP
        # listener is live, so HA discovery/re-announcement probes never race
        # a not-yet-listening API during the service restart.
    fi
}

# ---------------------------------------------------------------- step 8: firewall

configure_firewall() {
    command -v ufw >/dev/null 2>&1 || { say "ufw not present — skipping firewall config"; return 0; }
    if (( DRY_RUN )); then
        if (( ! NO_MDNS )); then
            printf '[dry-run] ufw allow in %s/udp comment jolt-mdns\n' "$MDNS_PORT"
        fi
        printf '[dry-run] ufw allow in %s/tcp comment jolt-agent\n' "$AGENT_PORT"
        return 0
    fi
    local ufw_status
    ufw_status="$(ufw status 2>/dev/null)"
    if [[ "${ufw_status%%$'\n'*}" != *active* ]]; then
        say "ufw inactive — skipping firewall rules (best effort)"
        return 0
    fi
    if (( ! NO_MDNS )); then
        ufw allow in "${MDNS_PORT}/udp" comment jolt-mdns \
            || warn "ufw: could not allow ${MDNS_PORT}/udp (best effort)"
    fi
    ufw allow in "${AGENT_PORT}/tcp" comment "$SERVICE_NAME" \
        || warn "ufw: could not allow ${AGENT_PORT}/tcp (best effort)"
}

# ---------------------------------------------------------------- assets

install_assets() {
    # polkit ruleset
    local src
    src="$(asset_src data/polkit/50-jolt-agent.rules)"
    if [[ -z "$src" ]]; then
        warn "polkit rules asset not found — skipping (power/reboot polkit path unavailable)"
    else
        emit_file "$POLKIT_DST" 0644 "$src"
    fi
    # sudoers allowlist — validate with visudo after install (paths assume
    # state dir /var/lib/jolt-agent; only valid under the defaults).
    src="$(asset_src data/sudoers/50-jolt-agent)"
    if [[ -z "$src" ]]; then
        warn "sudoers asset not found — skipping (sudo controls path unavailable)"
    else
        emit_file "$SUDOERS_DST" 0440 "$src"
        if (( ! DRY_RUN )); then
            visudo -cf "$SUDOERS_DST" >/dev/null \
                || die "sudoers validation failed for ${SUDOERS_DST}"
        fi
    fi
    # host1x actmon (engine-load overlay): debugfs ships root-only — open
    # the traverse parents + subtree read-only now (root context); the
    # unit's ExecStartPre re-applies per boot via the sudoers rules. An
    # absent tree (older kernels) is fine — the overlay no-ops.
    if [[ -d /sys/kernel/debug/tegra-host1x/actmon ]]; then
        do_run chmod a+rX /sys/kernel/debug /sys/kernel/debug/tegra-host1x || true
        do_run chmod -R a+rX /sys/kernel/debug/tegra-host1x/actmon || true
    fi
    # drop-caches helper (root-owned, argument-free)
    src="$(asset_src data/sbin/jolt-drop-caches)"
    if [[ -z "$src" ]]; then
        warn "jolt-drop-caches asset not found — skipping (cache-drop control unavailable)"
    else
        emit_file "$HELPER_DST" 0755 "$src"
    fi
}

# ---------------------------------------------------------------- uninstall

do_uninstall() {
    say "Uninstalling ${SERVICE_NAME} from this host…"
    # Best-effort throughout: uninstall must succeed even on a half/broken
    # install; `|| true` also keeps the ERR-rollback trap from re-firing.
    do_run systemctl disable --now "$SERVICE_NAME" || true
    do_run rm -f "$UNIT_DST"
    do_run rm -f "$POLKIT_DST"
    do_run rm -f "$SUDOERS_DST"
    do_run rm -f "$HELPER_DST"
    if [[ -e "$AVAHI_DST" ]]; then
        do_run rm -f "$AVAHI_DST"
        do_run systemctl reload avahi-daemon || true
    fi
    do_run rm -rf "$OPT_ROOT"
    do_run rm -rf "$STATE_DIR"   # token + device-id go too: residue-free
    if (( DRY_RUN )); then
        printf '[dry-run] userdel %s (if present)\n' "$SERVICE_USER"
    elif getent passwd "$SERVICE_USER" >/dev/null 2>&1; then
        do_run userdel "$SERVICE_USER"
    fi
    if command -v ufw >/dev/null 2>&1; then
        local ufw_status
        ufw_status="$(ufw status 2>/dev/null)"
        if [[ "${ufw_status%%$'\n'*}" == *active* ]]; then
            do_run ufw --force delete allow "${MDNS_PORT}/udp" || true
            do_run ufw --force delete allow "${AGENT_PORT}/tcp" || true
        fi
    fi
    if (( DRY_RUN )); then
        say "[dry-run] done — nothing was touched"
    else
        systemctl daemon-reload || true
        say "Uninstall complete: unit, user, files, state removed."
    fi
}

# ---------------------------------------------------------------- summary

print_summary() {
    if (( DRY_RUN )); then
        say ""
        say "[dry-run] plan complete — nothing was written. Re-run without --dry-run as root to install."
        return 0
    fi
    say ""
    say "=== ${SERVICE_NAME} installed ==="
    say "  state dir : ${STATE_DIR} (0700)"
    say "  release    : ${OPT_ROOT}/current -> releases/${ARG_VERSION}"
    say "  service    : systemctl status ${SERVICE_NAME}"
    say "  API        : http://<host>:${AGENT_PORT}/api/v1  (mDNS: ${MDNS_TYPE}, port ${AGENT_PORT})"
    if (( TOKEN_GENERATED )) && [[ -n "${TOKEN_VALUE:-}" ]]; then
        say ""
        say "  AGENT TOKEN (printed once — store it now):"
        say "    ${TOKEN_VALUE}"
    else
        say "  token     : kept from a previous install (see ${STATE_DIR}/token)"
    fi
    if (( NO_MDNS )) || (( ! AVAHISVC_PRESENT )); then
        say "  mDNS      : disabled/absent — agent zeroconf fallback applies"
    fi
}

# ---------------------------------------------------------------- main

main() {
    parse_args "$@"
    require_root

    if (( UNINSTALL )); then
        do_uninstall
        exit 0
    fi

    check_python
    check_curl
    check_avahi
    resolve_version

    # On-device migration — phase A (detect + stop the old unit) before
    # anything else touches the system.
    detect_legacy
    if (( LEGACY_FOUND )); then
        legacy_stop
    fi

    say ""
    say "=== Installing ${SERVICE_NAME} ${ARG_VERSION} ==="
    say "  opt root   : ${OPT_ROOT}"
    say "  state dir   : ${STATE_DIR}"

    ensure_user_and_group
    # Phase B — legacy state must land in the new state dir BEFORE
    # ensure_state_dir/ensure_device_id/ensure_token run, or a fresh id and
    # token would be generated and the legacy copy would be skipped.
    legacy_migrate_state
    ensure_state_dir
    ensure_device_id
    ensure_token
    fetch_and_unpack_release
    build_venv
    ensure_system_jetson_stats
    maybe_system_jtop
    flip_current
    ensure_opt_ownership
    install_assets
    install_mdns
    install_unit
    configure_firewall
    print_summary
    # Phase C — only on the success path (any earlier failure exits via
    # the ERR rollback, which restores the old unit instead).
    legacy_cleanup
}

# Source guard (testability): test_install.sh sources this
# file to exercise the helper functions (txt_fit_board, ensure_device_id)
# directly; the guarded call keeps `main` off the sourcing path.
if [[ -z "${BASH_SOURCE[0]:-}" || "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi