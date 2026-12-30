#!/usr/bin/env bash
# CI checks for client/install.sh + client/uninstall.sh — bats-less.
#
# Covers what CI can honestly assert without root+systemd:
#   - bash -n / shellcheck cleanliness
#   - --dry-run matrix: default, --no-mdns, --uninstall, bad flags
#   - idempotency: dry-run twice with the same JOLT_AGENT_ROOT prefix
#     produces byte-identical plans
#   - generated-file content: rendered systemd unit hardening flags, avahi
#     XML well-formedness + TXT schema, sudoers asset wiring
#   - r23 on-device migration: legacy detection (fresh vs legacy host),
#     state copy fidelity + idempotent re-run, cleanup, dry-run plans
#
# NOT covered here (needs a real device — stays ⛛ in the ticket):
# actual install → agent up → uninstall residue-free.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CLIENT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
INSTALL="${CLIENT_DIR}/install.sh"
UNINSTALL="${CLIENT_DIR}/uninstall.sh"

PASS=0
FAIL=0

ok()   { PASS=$((PASS+1)); printf 'ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL %s\n' "$1"; }

check() { # $1=description, rest=command
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then ok "$desc"; else bad "$desc"; fi
}

# Extract a rendered file block from dry-run output:
# extract_block <outfile> <dst-path>
extract_block() {
    awk -v dst="$2" '
        $1 == "###" && $2 == "FILE" && $3 == dst { inblock=1; next }
        $1 == "###" && $2 == "END" && $3 == dst { inblock=0 }
        inblock { print }
    ' "$1"
}

new_prefix() { mktemp -d; }

# Portable octal mode: GNU stat (-c) on Linux, BSD stat (-f %Lp) on macOS.
file_mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1" 2>/dev/null; }

run_dry() { # $1=prefix, rest=extra args; stdout captured by caller
    JOLT_AGENT_ROOT="$1" bash "$INSTALL" --dry-run "${@:2}" 2>&1
}

# ---------------------------------------------------------------- 1. syntax

check "bash -n install.sh" bash -n "$INSTALL"
check "bash -n uninstall.sh" bash -n "$UNINSTALL"
check "bash -n test_install.sh" bash -n "${SCRIPT_DIR}/test_install.sh"

if command -v shellcheck >/dev/null 2>&1; then
    check "shellcheck install.sh + uninstall.sh" \
        shellcheck "$INSTALL" "$UNINSTALL" "${SCRIPT_DIR}/test_install.sh"
else
    printf 'skip shellcheck (not installed)\n'
fi

# ---------------------------------------------------------------- 2. help

if bash "$INSTALL" --help >/dev/null 2>&1; then
    ok "--help exits 0"
else
    bad "--help exits 0"
fi
if bash -s -- --help < "$INSTALL" >/dev/null 2>&1; then
    ok "curl-pipe-bash --help exits 0 (BASH_SOURCE empty)"
else
    bad "curl-pipe-bash --help exits 0 (BASH_SOURCE empty)"
fi

# ---------------------------------------------------------------- 3. dry-run determinism / idempotency

PREFIX="$(new_prefix)"
OUT1="$(run_dry "$PREFIX")"; RC1=$?
OUT2="$(run_dry "$PREFIX")"; RC2=$?
if (( RC1 == 0 && RC2 == 0 )); then
    ok "dry-run exits 0 (run 1 + 2)"
else
    bad "dry-run exits 0 (run 1 + 2) [rc=${RC1}/${RC2}]"
fi
if [[ "$OUT1" == "$OUT2" ]]; then
    ok "dry-run idempotent: two runs byte-identical"
else
    bad "dry-run idempotent: two runs byte-identical"
fi

# ---------------------------------------------------------------- 4. unit render content

UNIT_OUT="$(extract_block <(printf '%s\n' "$OUT1") "/etc/systemd/system/jolt-agent.service")"
unit_has() { grep -qF "$1" <<<"$UNIT_OUT"; }
for needle in \
    "User=jolt-agent" \
    "Group=jtop" \
    "After=network-online.target jtop.service" \
    "Restart=on-failure" \
    "RestartSec=5" \
    "ProtectSystem=strict" \
    "Type=simple"; do
    if unit_has "$needle"; then ok "unit contains '${needle}'"; else bad "unit contains '${needle}'"; fi
done
# The DIRECTIVE must equal ``no`` — anchored, so the rationale comment
# mentioning "NoNewPrivileges=yes" can never satisfy this assert again.
if grep -q "^NoNewPrivileges=no$" <<<"$UNIT_OUT"; then
    ok "unit NoNewPrivileges directive is the ruled value 'no'"
else
    bad "unit NoNewPrivileges directive is the ruled value 'no'"
fi
# ReadWritePaths must whitelist exactly the control-plane root writes:
# opt root (self-upgrade), state dir, nvfancontrol conf + fan sysfs subtrees.
if grep -qF "ReadWritePaths=${PREFIX}/opt/jolt-agent ${PREFIX}/var/lib/jolt-agent -/etc/nvfancontrol.conf -/var/lib/nvfancontrol -/etc/avahi/services -/sys/class/thermal -/sys/class/hwmon" <<<"$UNIT_OUT" \
    && grep -qF "PrivateTmp=true" <<<"$UNIT_OUT"; then
    ok "unit ReadWritePaths whitelists opt root + state dir + avahi + fan control; PrivateTmp"
else
    bad "unit ReadWritePaths whitelists opt root + state dir + avahi + fan control; PrivateTmp"
fi
if grep -qF "ExecStart=${PREFIX}/opt/jolt-agent/current/venv/bin/jolt-agent" <<<"$UNIT_OUT"; then
    ok "unit ExecStart uses current symlink + venv"
else
    bad "unit ExecStart uses current symlink + venv"
fi
# Self-upgrade runs as jolt-agent under ProtectSystem=strict: the installer
# must hand OPT_ROOT and staging ownership back to the service user.
if grep -qF "chown -R \"\${SERVICE_USER}:\${JTOP_GROUP}\" \"\$OPT_ROOT\"" "$INSTALL" \
    && grep -qF "chown -R \"\${SERVICE_USER}:\${JTOP_GROUP}\" \"\$staging\"" "$INSTALL"; then
    ok "installer chowns opt root + staging for in-service self-upgrade"
else
    bad "installer chowns opt root + staging for in-service self-upgrade"
fi
if [[ "$(grep -c "^ExecStartPre=" <<<"$UNIT_OUT")" == "3" ]]; then
    ok "unit has 3 ExecStartPre (2 waits + actmon chmod)"
else
    bad "unit has 3 ExecStartPre (2 waits + actmon chmod)"
fi
if grep -q "jtop.sock" <<<"$UNIT_OUT" && grep -q "nvidia-smi -L" <<<"$UNIT_OUT"; then
    ok "ExecStartPre waits: jtop socket + nvidia-smi (#950)"
else
    bad "ExecStartPre waits: jtop socket + nvidia-smi (#950)"
fi
if grep -q "chmod -R a+rX /sys/kernel/debug/tegra-host1x/actmon" <<<"$UNIT_OUT" \
    && grep -q "sudo -n /usr/bin/chmod" <<<"$UNIT_OUT"; then
    ok "ExecStartPre actmon chmod rides the sudoers path (sudo -n)"
else
    bad "ExecStartPre actmon chmod rides the sudoers path (sudo -n)"
fi

# ---------------------------------------------------------------- 5. avahi render content

AVAHI_OUT="$(extract_block <(printf '%s\n' "$OUT1") "/etc/avahi/services/jolt.service")"
if [[ -n "$AVAHI_OUT" ]]; then
    ok "avahi service file rendered"
    if command -v python3 >/dev/null 2>&1; then
        if printf '%s\n' "$AVAHI_OUT" | python3 -c 'import sys, xml.dom.minidom; xml.dom.minidom.parseString(sys.stdin.read())' >/dev/null 2>&1; then
            ok "avahi XML well-formed"
        else
            bad "avahi XML well-formed"
        fi
    else
        printf 'skip avahi XML parse (no python3)\n'
    fi
    for txt in "id=" "v=1" "api=8720" "board=" "fw=" "auth=token" "tk="; do
        if grep -qF "<txt-record>${txt}" <<<"$AVAHI_OUT"; then
            ok "avahi TXT has '${txt}…'"
        else
            bad "avahi TXT has '${txt}…'"
        fi
    done
    if grep -q "_jolt._tcp" <<<"$AVAHI_OUT" && grep -q "<port>8720</port>" <<<"$AVAHI_OUT"; then
        ok "avahi type _jolt._tcp port 8720"
    else
        bad "avahi type _jolt._tcp port 8720"
    fi
    if grep -q 'replace-wildcards="yes">%h-' <<<"$AVAHI_OUT"; then
        ok "avahi instance name %h-<id8>"
    else
        bad "avahi instance name %h-<id8>"
    fi
else
    bad "avahi service file rendered"
fi

# ---------------------------------------------------------------- 6. asset wiring

for asset in "/etc/polkit-1/rules.d/50-jolt-agent.rules" \
             "/etc/sudoers.d/50-jolt-agent" \
             "/usr/local/sbin/jolt-drop-caches"; do
    if grep -qF "### FILE ${asset} " <<<"$OUT1"; then
        ok "asset wired: ${asset}"
    else
        bad "asset wired: ${asset}"
    fi
done
SUDOERS_OUT="$(extract_block <(printf '%s\n' "$OUT1") "/etc/sudoers.d/50-jolt-agent")"
if grep -q "/var/lib/jolt-agent" <<<"$SUDOERS_OUT"; then
    ok "sudoers references default state dir"
else
    bad "sudoers references default state dir"
fi
if grep -qF "/usr/bin/systemctl reload avahi-daemon" <<<"$SUDOERS_OUT"; then
    ok "sudoers grants the exact avahi reload (tk= refresh)"
else
    bad "sudoers grants the exact avahi reload (tk= refresh)"
fi
POLKIT_OUT="$(extract_block <(printf '%s\n' "$OUT1") "/etc/polkit-1/rules.d/50-jolt-agent.rules")"
if grep -qF 'action.lookup("unit")' <<<"$POLKIT_OUT" \
    && ! grep -qF 'action.details' <<<"$POLKIT_OUT"; then
    ok "polkit rule matches manage-units via action.lookup('unit')"
else
    bad "polkit rule matches manage-units via action.lookup('unit')"
fi

# ---------------------------------------------------------------- 7. flag matrix

NOMDNS="$(run_dry "$(new_prefix)" --no-mdns)"
if ! grep -q "### FILE /etc/avahi/services/jolt.service" <<<"$NOMDNS"; then
    ok "--no-mdns skips avahi file"
else
    bad "--no-mdns skips avahi file"
fi
if grep -q "\[dry-run\] ufw allow in 5353/udp" <<<"$NOMDNS"; then
    bad "--no-mdns skips 5353/udp rule"
else
    ok "--no-mdns skips 5353/udp rule"
fi

BYO="$(run_dry "$(new_prefix)" --token DEADBEEF --version 1.2.3)"
if grep -q "mode=0600 owner=jolt-agent" <<<"$BYO" && grep -q "/token" <<<"$BYO"; then
    ok "--token writes state token 0600 (content omitted in dry-run)"
else
    bad "--token writes state token 0600 (content omitted in dry-run)"
fi
if grep -q "fw=1.2.3" <<<"$BYO"; then
    ok "--version reaches avahi TXT fw="
else
    bad "--version reaches avahi TXT fw="
fi
if grep -qF "<txt-record>tk=DEADBEEF</txt-record>" <<<"$BYO"; then
    ok "--token reaches avahi TXT tk= (discovery confirmation)"
else
    bad "--token reaches avahi TXT tk= (discovery confirmation)"
fi

UNINST="$(run_dry "$(new_prefix)" --uninstall)"
if grep -q "rm -f /etc/systemd/system/jolt-agent.service" <<<"$UNINST" \
    && grep -q "userdel jolt-agent" <<<"$UNINST"; then
    ok "--uninstall dry-run removes unit + user"
else
    bad "--uninstall dry-run removes unit + user"
fi

if bash "$INSTALL" --bogus >/dev/null 2>&1; then
    bad "unknown flag exits non-zero"
else
    ok "unknown flag exits non-zero"
fi
if bash "$INSTALL" --dry-run --version "not-a-version" >/dev/null 2>&1; then
    bad "invalid --version exits non-zero"
else
    ok "invalid --version exits non-zero"
fi
if bash "$UNINSTALL" --help >/dev/null 2>&1; then
    ok "uninstall.sh --help passthrough"
else
    bad "uninstall.sh --help passthrough"
fi

# ---------------------------------------------------------------- 8. installer function units
#
# Source install.sh (its BASH_SOURCE guard keeps `main` off the sourcing
# path) and exercise the resolved-id persist + TXT-budget helpers directly.
# install.sh's top-level `set -Eeuo pipefail` + ERR trap would corrupt the
# harness, so both are reset right after the source; SCRIPT_DIR is restored
# (install.sh redefines it to its own directory).

HARNESS_SCRIPT_DIR="$SCRIPT_DIR"
set +e
# shellcheck source=/dev/null
source "$INSTALL"
trap - ERR
set -uo pipefail
SCRIPT_DIR="$HARNESS_SCRIPT_DIR"

if command -v python3 >/dev/null 2>&1; then
    # TXT-budget parity helper: recomputes the record-set wire length the
    # way the agent's build_txt_records does (1 length byte per record).
    txt_within_budget() { # $1=fitted-board $2=device_id $3=api_port $4=fw
        python3 - "$1" "$2" "$3" "$4" <<'PY' >/dev/null 2>&1
import sys

fitted, device_id, api_port, fw = sys.argv[1:5]
fixed = [f"id={device_id}", "v=1", f"api={api_port}", f"fw={fw}", "auth=token"]
total = (
    sum(1 + len(record.encode("utf-8")) for record in fixed)
    + 1
    + len("board=")
    + len(fitted.encode("utf-8"))
)
sys.exit(0 if total <= 200 else 1)
PY
    }

    LONG_BOARD="$(printf 'A%.0s' $(seq 1 500))"
    check "txt_fit_board: 500-char board fits the 200 B TXT budget" \
        txt_within_budget "$(txt_fit_board "$LONG_BOARD" deadbeef 8720 1.0.0)" deadbeef 8720 1.0.0
    if [[ "$(txt_fit_board 'a= b' deadbeef 8720 1.0.0)" == "a b" ]]; then
        ok "txt_fit_board: sanitizes '=' + collapses whitespace (agent parity)"
    else
        bad "txt_fit_board: sanitizes '=' + collapses whitespace (agent parity)"
    fi
    UTF8_BOARD="$(printf 'é%.0s' $(seq 1 200))"
    UTF8_FITTED="$(txt_fit_board "$UTF8_BOARD" deadbeef 8720 1.0.0)"
    # A char-slice regression (``board[:budget]``) would blow the byte
    # budget here; errors="ignore" truncation never cuts mid-character.
    if txt_within_budget "$UTF8_FITTED" deadbeef 8720 1.0.0; then
        ok "txt_fit_board: multibyte board stays inside the byte budget (no mid-char cut)"
    else
        bad "txt_fit_board: multibyte board stays inside the byte budget (no mid-char cut)"
    fi
    if [[ "$(txt_fit_board 'NVIDIA Jetson' deadbeef 8720 1.0.0)" == "NVIDIA Jetson" ]]; then
        ok "txt_fit_board: short board passes through untouched"
    else
        bad "txt_fit_board: short board passes through untouched"
    fi
else
    printf 'skip txt_fit_board units (no python3)\n'
fi

# I-1: the serial-derived id gets persisted — emit_state_file rides OUT of
# the uuid-only branch (the agent falls through serial → persisted, so a
# serial node that later goes unreadable must not fork the identity).
SERIAL_STATE="$(new_prefix)"
printf 'SERIAL-XYZ-001\n' > "$SERIAL_STATE/serial-node"  # fake device-tree node
EMITTED=""
emit_state_file() { EMITTED="$3"; }  # capture stub (redefines the sourced function)
# shellcheck disable=SC2034 # consumed by the SOURCED ensure_device_id, invisible to shellcheck
SERIAL_NODE="$SERIAL_STATE/serial-node"
STATE_DIR="$SERIAL_STATE/state"
# shellcheck disable=SC2034
REGEN_ID=0
# shellcheck disable=SC2034
DRY_RUN=0
ensure_device_id >/dev/null
if [[ "$EMITTED" == "SERIAL-XYZ-001" && "$DEVICE_ID" == "SERIAL-XYZ-001" ]]; then
    ok "ensure_device_id: serial-derived id gets persisted"
else
    bad "ensure_device_id: serial-derived id gets persisted [emitted: '$EMITTED']"
fi

# An existing persisted file wins and is never re-written.
EMITTED=""
mkdir -p "$STATE_DIR"
printf 'EXISTING-ID\n' > "$STATE_DIR/device-id"
ensure_device_id >/dev/null
if [[ -z "$EMITTED" && "$DEVICE_ID" == "EXISTING-ID" ]]; then
    ok "ensure_device_id: existing persisted id wins, no re-write"
else
    bad "ensure_device_id: existing persisted id wins, no re-write"
fi

# ---------------------------------------------------------------- 8b. jtop restart gate + mDNS reload handoff
#
# Helper-level tests with fake systemctl/python3: the installer must not
# bounce jtop.service on a same-version reinstall, and install_mdns must not
# reload avahi before the agent's listener is live.

write_fake_tools() { # $1=bin dir
    local bin="$1"
    mkdir -p "$bin"
    cat > "$bin/systemctl" <<'SH'
#!/usr/bin/env bash
printf 'systemctl %s\n' "$*" >> "${FAKE_CALLS:?}"
if [[ "${1:-}" == "is-active" && "${2:-}" == "--quiet" ]]; then
    [[ "${FAKE_JTOP_ACTIVE:-0}" == "1" ]] && exit 0
    exit 3
fi
exit 0
SH
    cat > "$bin/python3" <<'SH'
#!/usr/bin/env bash
printf 'python3 %s\n' "$*" >> "${FAKE_CALLS:?}"
if [[ "${1:-}" == "-" ]]; then
    exec "${REAL_PYTHON:?}" "$@"
fi
if [[ "${1:-}" == "-c" ]]; then
    printf '%s\n' "${FAKE_SYS_JTOP_VERSION:-7.2.2}"
fi
exit 0
SH
    cat > "$bin/install" <<'SH'
#!/usr/bin/env bash
# Minimal install(1) stand-in for emit_file: copy src to MDNS_CAPTURE when set.
printf 'install %s\n' "$*" >> "${FAKE_CALLS:?}"
src="${@: -2:1}"
dst="${@: -1}"
dest="${MDNS_CAPTURE:-$dst}"
cp -- "$src" "$dest"
SH
    chmod +x "$bin/systemctl" "$bin/python3" "$bin/install"
}

jtop_case() { # $1=name $2=venv_ver $3=sys_ver $4=active(0|1) $5=expect_restart(0|1)
    local root calls venv_py restarted
    root="$(new_prefix)/$1"
    calls="$root/tools-calls"
    mkdir -p "$root/bin" "$root/opt/jolt-agent/releases/1.0.0/venv/bin"
    write_fake_tools "$root/bin"
    venv_py="$root/opt/jolt-agent/releases/1.0.0/venv/bin/python"
    cat > "$venv_py" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "${FAKE_VENV_JTOP_VERSION:?}"
SH
    chmod +x "$venv_py"
    : > "$calls"
    (
        # shellcheck disable=SC2030
        export PATH="$root/bin:$PATH"
        # shellcheck disable=SC2030
        export FAKE_CALLS="$calls"
        export FAKE_VENV_JTOP_VERSION="$2"
        export FAKE_SYS_JTOP_VERSION="$3"
        export FAKE_JTOP_ACTIVE="$4"
        # shellcheck disable=SC2034
        DRY_RUN=0
        # shellcheck disable=SC2034
        OPT_ROOT="$root/opt/jolt-agent"
        # shellcheck disable=SC2034
        ARG_VERSION=1.0.0
        ensure_system_jetson_stats >/dev/null 2>&1
    )
    if grep -q 'systemctl restart jtop.service' "$calls"; then
        restarted=1
    else
        restarted=0
    fi
    if (( restarted == $5 )); then
        ok "ensure_system_jetson_stats: $1 restart=$restarted"
    else
        bad "ensure_system_jetson_stats: $1 restart=$restarted (want $5) [calls: $(tr '\n' ';' < "$calls")]"
    fi
}

# Same version + active service: no restart (the regression that stalled
# ExecStartPre for up to 90 s on every reinstall).
jtop_case same_version_active 7.2.2 7.2.2 1 0
# Changed version + active service: restart so the new code is served.
jtop_case changed_version_active 7.2.2 7.2.1 1 1

# build_venv repair: a self-upgrade-created venv has the jolt-agent console
# script but lacks jetson-stats; the installer must install it instead of
# skipping the whole venv build and leaving the agent jtop-less.
build_venv_case() { # $1=name $2=agent_version_ok(0|1) $3=expect_venv_create(0|1)
    local name="$1" agent_ok="$2" expect_recreate="$3"
    local root calls out ok_case=1
    root="$(new_prefix)/$name"
    calls="$root/calls"
    out="$root/out"
    mkdir -p "$root/bin" "$root/release/venv/bin" "$root/release/wheelhouse"
    : > "$calls"
    cat > "$root/bin/python3" <<'SH'
#!/usr/bin/env bash
printf 'python3 %s\n' "$*" >> "${FAKE_CALLS:?}"
exit 0
SH
    cat > "$root/release/venv/bin/jolt-agent" <<'SH'
#!/usr/bin/env bash
exit 0
SH
    cat > "$root/release/venv/bin/python" <<'SH'
#!/usr/bin/env bash
if [[ "$*" == *'import jtop'* ]]; then
    [[ -f "${FAKE_JTOP_MARKER:?}" ]]
    exit $?
fi
if [[ "$*" == *'version("jolt-agent")'* ]]; then
    exit "${FAKE_AGENT_OK:-0}"
fi
exit 0
SH
    cat > "$root/release/venv/bin/pip" <<'SH'
#!/usr/bin/env bash
printf 'venv-pip %s\n' "$*" >> "${FAKE_CALLS:?}"
if [[ "$*" == *"jetson-stats"* ]]; then
    : > "${FAKE_JTOP_MARKER:?}"
fi
exit 0
SH
    chmod +x "$root/bin/python3" "$root/release/venv/bin/jolt-agent" \
        "$root/release/venv/bin/python" "$root/release/venv/bin/pip"
    (
        # shellcheck disable=SC2030,SC2031
        export PATH="$root/bin:$PATH"
        # shellcheck disable=SC2030,SC2031
        export FAKE_CALLS="$calls"
        export FAKE_AGENT_OK="$agent_ok"
        export FAKE_JTOP_MARKER="$root/jtop-installed"
        # shellcheck disable=SC2034
        DRY_RUN=0
        # shellcheck disable=SC2034
        ARG_VERSION="0.1.9"
        # shellcheck disable=SC2034
        RELEASE_DIR="$root/release"
        # shellcheck disable=SC2034
        MANIFEST_JSON=""
        build_venv >"$out" 2>&1
    )
    if ! grep -q 'venv-pip install jetson-stats' "$calls"; then
        ok_case=0
    fi
    if (( expect_recreate == 1 )); then
        grep -q 'python3 -m venv' "$calls" \
            && grep -q 'venv-pip install --no-index --find-links .* jolt-agent==0.1.9' "$calls" \
            || ok_case=0
    else
        if grep -q 'python3 -m venv' "$calls" \
            || grep -q 'jolt-agent==0.1.9' "$calls"; then
            ok_case=0
        fi
    fi
    if grep -q 'jtop not importable' "$out"; then
        ok_case=0
    fi
    if (( ok_case == 1 )); then
        ok "build_venv repair: $name"
    else
        bad "build_venv repair: $name [calls: $(tr '\n' ';' < "$calls")]"
    fi
}

build_venv_case agent_present_jtop_missing 0 0
build_venv_case agent_missing_jtop_missing 1 1

# install_mdns must NOT reload avahi: the agent reloads after HTTP is live.
mdns_root="$(new_prefix)"
mkdir -p "$mdns_root/bin"
write_fake_tools "$mdns_root/bin"
: > "$mdns_root/tools-calls"
mdns_ok=0
mdns_real_python="$(command -v python3 2>/dev/null || true)"
if [[ -n "$mdns_real_python" ]]; then
    (
        # shellcheck disable=SC2031
        export PATH="$mdns_root/bin:$PATH"
        # shellcheck disable=SC2031
        export FAKE_CALLS="$mdns_root/tools-calls"
        export REAL_PYTHON="$mdns_real_python"
        # shellcheck disable=SC2034
        DRY_RUN=0
        # shellcheck disable=SC2034
        NO_MDNS=0
        # shellcheck disable=SC2034
        AVAHISVC_PRESENT=1
        # shellcheck disable=SC2034
        DEVICE_ID="deadbeef"
        # shellcheck disable=SC2034
        ARG_VERSION="1.0.0"
        # shellcheck disable=SC2034
        TOKEN_VALUE="test-token"
        MDNS_CAPTURE="$mdns_root/captured.service"
        export MDNS_CAPTURE
        install_mdns >/dev/null 2>&1
    )
    if [[ -s "$mdns_root/captured.service" ]] \
        && ! grep -q 'systemctl reload avahi-daemon' "$mdns_root/tools-calls"; then
        mdns_ok=1
    fi
fi
if (( mdns_ok == 1 )); then
    ok "install_mdns: writes file without early avahi reload"
else
    bad "install_mdns: writes file without early avahi reload"
fi

# ---------------------------------------------------------------- 9. r23 on-device migration
#
# Continues in the sourced context: re-point the (plain, non-readonly)
# LEGACY_* vars at tmp paths and exercise the three migration phases.
# The fake legacy unit file lives under the prefix too, so no test ever
# touches a real /etc path or needs root.

repoint_legacy() { # $1=prefix — LEGACY_* + STATE_DIR into a fake root
    MIG_PREFIX="$1"
    LEGACY_OPT_ROOT="$MIG_PREFIX/opt/jetson-agent"
    LEGACY_STATE_DIR="$MIG_PREFIX/var/lib/jetson-agent"
    LEGACY_UNIT_DST="$MIG_PREFIX/etc/systemd/system/jetson-agent.service"
    LEGACY_POLKIT_DST="$MIG_PREFIX/etc/polkit-1/rules.d/50-jetson-agent.rules"
    LEGACY_SUDOERS_DST="$MIG_PREFIX/etc/sudoers.d/50-jetson-agent"
    LEGACY_HELPER_DST="$MIG_PREFIX/usr/local/sbin/jetson-drop-caches"
    STATE_DIR="$MIG_PREFIX/var/lib/jolt-agent"
}

# 9a. fresh host: nothing legacy -> detection silent, every phase a no-op.
FRESH="$(new_prefix)"
# shellcheck disable=SC2034
repoint_legacy "$FRESH"
LEGACY_FOUND=0
detect_legacy >/dev/null 2>&1
if (( LEGACY_FOUND == 0 )); then
    ok "detect_legacy: fresh host -> no legacy found"
else
    bad "detect_legacy: fresh host -> no legacy found"
fi
# shellcheck disable=SC2034
DRY_RUN=1
NOOP_OUT="$(legacy_stop 2>&1; legacy_migrate_state 2>&1; legacy_cleanup 2>&1)"
if [[ -z "$NOOP_OUT" ]]; then
    ok "migration phases: fresh host -> silent no-ops"
else
    bad "migration phases: fresh host -> silent no-ops [output: '$NOOP_OUT']"
fi

# 9b. legacy host: prefix-scoped artifacts -> detection + unit-present flag.
LEGACY_HOST="$(new_prefix)"
# shellcheck disable=SC2034
repoint_legacy "$LEGACY_HOST"
mkdir -p "$(dirname "$LEGACY_UNIT_DST")" "$LEGACY_STATE_DIR"
printf '[Unit]\nDescription=fake legacy\n' > "$LEGACY_UNIT_DST"
printf 'LEGACY-DEVICE-ID\n' > "$LEGACY_STATE_DIR/device-id"
printf 'LEGACY-TOKEN\n' > "$LEGACY_STATE_DIR/token"
chmod 0600 "$LEGACY_STATE_DIR/token"
LEGACY_FOUND=0
detect_legacy >/dev/null 2>&1
if (( LEGACY_FOUND == 1 && LEGACY_UNIT_PRESENT == 1 )); then
    ok "detect_legacy: legacy artifacts found, unit file present"
else
    bad "detect_legacy: legacy artifacts found, unit file present [found=$LEGACY_FOUND unit=$LEGACY_UNIT_PRESENT]"
fi

# 9c. phase B in dry-run: prints the copy plan, touches nothing.
# shellcheck disable=SC2034
DRY_RUN=1
rm -rf -- "$STATE_DIR"
MIG_DRY_OUT="$(legacy_migrate_state 2>&1)"
if grep -qF "[dry-run] cp -a ${LEGACY_STATE_DIR}/. ${STATE_DIR}/" <<<"$MIG_DRY_OUT" && [[ ! -e "$STATE_DIR" ]]; then
    ok "legacy_migrate_state: dry-run prints copy plan, creates nothing"
else
    bad "legacy_migrate_state: dry-run prints copy plan, creates nothing"
fi

# 9d. phase B real (non-root): contents + modes copied, MIGRATED_STATE set.
# (chown to the service user cannot succeed as non-root — the warn branch is
# exercised and harmless; file fidelity is what matters.)
# shellcheck disable=SC2034
DRY_RUN=0
rm -rf -- "$STATE_DIR"
legacy_migrate_state >/dev/null 2>&1
if [[ "$(cat "$STATE_DIR/device-id" 2>/dev/null)" == "LEGACY-DEVICE-ID" \
    && "$(cat "$STATE_DIR/token" 2>/dev/null)" == "LEGACY-TOKEN" \
    && "$(file_mode "$STATE_DIR/token")" == "600" \
    && "$(file_mode "$STATE_DIR")" == "700" \
    && "$MIGRATED_STATE" == "1" ]]; then
    ok "legacy_migrate_state: device-id/token copied with modes 0600, dir 0700"
else
    bad "legacy_migrate_state: device-id/token copied with modes 0600, dir 0700"
fi

# 9e. idempotency: second run keeps the populated new state, legacy survives
# (never deleted before a successful install).
BEFORE="$(cat "$STATE_DIR/token")"
legacy_migrate_state >/dev/null 2>&1
if [[ "$(cat "$STATE_DIR/token" 2>/dev/null)" == "$BEFORE" \
    && -f "$LEGACY_STATE_DIR/device-id" && -d "$LEGACY_STATE_DIR" ]]; then
    ok "legacy_migrate_state: re-run skips populated state, legacy kept"
else
    bad "legacy_migrate_state: re-run skips populated state, legacy kept"
fi

# 9f. phase C real: legacy artifacts under the fake root removed.
# shellcheck disable=SC2034
DRY_RUN=0
legacy_cleanup >/dev/null 2>&1
if [[ ! -e "$LEGACY_OPT_ROOT" && ! -e "$LEGACY_STATE_DIR" \
    && ! -e "$LEGACY_UNIT_DST" && ! -e "$LEGACY_SUDOERS_DST" \
    && ! -e "$LEGACY_POLKIT_DST" && ! -e "$LEGACY_HELPER_DST" ]]; then
    ok "legacy_cleanup: unit/sudoers/polkit/helper/opt-root/state removed"
else
    bad "legacy_cleanup: unit/sudoers/polkit/helper/opt-root/state removed"
fi
# And a post-cleanup detection run is silent (migration truly finished).
LEGACY_FOUND=0
detect_legacy >/dev/null 2>&1
if (( LEGACY_FOUND == 0 )); then
    ok "detect_legacy: post-cleanup host -> silent (idempotent migration)"
else
    bad "detect_legacy: post-cleanup host -> silent (idempotent migration)"
fi

# 9g. full dry-run plan on a legacy prefix: deterministic, with migration
# lines; a fresh prefix stays free of them.
LEG="$(new_prefix)"
mkdir -p "$LEG/var/lib/jetson-agent" "$LEG/opt/jetson-agent"
L1="$(JOLT_AGENT_ROOT="$LEG" bash "$INSTALL" --dry-run --version 1.0.0 2>&1)"; LRC1=$?
L2="$(JOLT_AGENT_ROOT="$LEG" bash "$INSTALL" --dry-run --version 1.0.0 2>&1)"; LRC2=$?
if (( LRC1 == 0 && LRC2 == 0 )) && [[ "$L1" == "$L2" ]]; then
    ok "legacy-prefix dry-run: exits 0 twice, byte-identical"
else
    bad "legacy-prefix dry-run: exits 0 twice, byte-identical [rc=${LRC1}/${LRC2}]"
fi
if [[ "$L1" == *"[migration] copying legacy state"* && "$L1" == *"[migration] removing previous jetson-agent artifacts"* ]]; then
    ok "legacy-prefix dry-run: migration phases planned"
else
    bad "legacy-prefix dry-run: migration phases planned"
fi
FRESH2="$(new_prefix)"
F2="$(JOLT_AGENT_ROOT="$FRESH2" bash "$INSTALL" --dry-run --version 1.0.0 2>&1)"
if [[ "$F2" != *"[migration]"* ]]; then
    ok "fresh-prefix dry-run: no migration lines (fresh installs untouched)"
else
    bad "fresh-prefix dry-run: no migration lines (fresh installs untouched)"
fi

# ---------------------------------------------------------------- summary

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
printf 'NOTE: real install (root+systemd) and real double-run idempotency\n'
printf 'remain real-device acceptance.\n'
(( FAIL == 0 ))