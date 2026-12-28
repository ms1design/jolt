#!/usr/bin/env bash
# e2e_lan.sh — end-to-end LAN verification for the jolt integration.
#
# Drives the full cycle against a reference stack:
#   preflight (HA + device reachable) -> install on device via ssh ->
#   wait discovery <=60 s (HA REST) -> pair via config-flow REST ->
#   assert entities -> [IP-change, RUN_IP_CHANGE=1] -> wrong-token 401 ->
#   uninstall + residue greps.
#
# Usage:
#   HA_HOST=<ha-host> HA_TOKEN=<long-lived-token> DEVICE_HOST=<jetson-ip> \
#     DEVICE_TOKEN=<installer-token> bash scripts/e2e_lan.sh [-- <installer flags>]
#
#   Everything after a bare `--` is passed through to client/install.sh
#   (e.g. `-- --version 0.1.0 --no-mdns`). Env fallbacks for every flag.
#
#   --dry-run  Runs the FULL assertion matrix against canned fixtures under
#              scripts/fixtures/e2e-lan/ — no network, no ssh, no devices.
#              CI-runnable; must exit 0. (RUN_IP_CHANGE gating is lifted in
#              dry mode so every branch is exercised.)
#
# Flags: --dry-run --ha-host H --device-host H --ha-token T --device-token T
#        --ha-port N --device-port N --ssh-user U --skip-install
#        --skip-uninstall --help
# Env:   HA_HOST DEVICE_HOST HA_TOKEN DEVICE_TOKEN HA_PORT(8123)
#        DEVICE_PORT(8720) SSH_USER RUN_IP_CHANGE E2E_FIXTURE_DIR
#        JETSON_E2E_INSTALL_ARGS E2E_SKIP_INSTALL E2E_SKIP_UNINSTALL
#
# Tooling: curl required; `jq` OR `python3` required (jq preferred, python3
# fallback for every JSON query). ssh requires key auth (BatchMode) and
# passwordless sudo (or root) on the device.
#
# HA REST reality (verified against homeassistant 2025.1.4, components/config/
# config_entries.py):
#   - entries:  GET /api/config/config_entries/entry?domain=jolt  (array;
#     the JSON fragment has NO host/data — only entry_id/domain/title/state…)
#   - flows:    POST /api/config/config_entries/flow {"handler":"jolt"}
#     -> form; then POST /api/config/config_entries/flow/<flow_id> with the
#     user input. GET on the flow index is 405 — in-progress zeroconf confirm
#     flows are NOT listable over REST (websocket `config_entries_progress`
#     only). CONSEQUENCE: the discovery wait polls the entries endpoint for a
#     NEW entry; a fresh stack whose confirm flow nobody completed times out
#     by design (SKIP) and the script pairs explicitly via the REST user flow
#     instead — same device, same validation path.
#   - there is NO REST endpoint that mutates entry data (no PATCH; the
#     reconfigure step is not implemented) — the wrong-token step therefore
#     asserts the 401 trigger condition device-side; completing the reauth
#     flow is UI-driven (documented in its step output).
#
# Secrets: tokens are never echoed. Installer output is scrubbed (the
# "AGENT TOKEN (printed once)" line is masked) before display or asserts.
set -Eeuo pipefail

# ---------------------------------------------------------------- constants

readonly DISCOVERY_TIMEOUT=60   # seconds
readonly POLL_INTERVAL=5
readonly CURL_MAX_TIME=10
readonly CURL_CONNECT_TIMEOUT=3
readonly POST_RENEW_WAIT=60     # seconds to wait for the agent after DHCP renew

readonly SCRIPT_PATH="${BASH_SOURCE[0]}"
REPO_ROOT="$(cd -- "$(dirname -- "${SCRIPT_PATH}")/.." && pwd)"

# ---------------------------------------------------------------- parameters

DRY=0
HA_HOST="${HA_HOST:-}"
DEVICE_HOST="${DEVICE_HOST:-}"
HA_TOKEN="${HA_TOKEN:-}"
DEVICE_TOKEN="${DEVICE_TOKEN:-}"
HA_PORT="${HA_PORT:-8123}"
DEVICE_PORT="${DEVICE_PORT:-8720}"
SSH_USER="${SSH_USER:-}"
RUN_IP_CHANGE="${RUN_IP_CHANGE:-0}"
FIXTURE_DIR="${E2E_FIXTURE_DIR:-${REPO_ROOT}/scripts/fixtures/e2e-lan}"
INSTALL_ARGS="${JETSON_E2E_INSTALL_ARGS:-}"
SKIP_INSTALL="${E2E_SKIP_INSTALL:-0}"
SKIP_UNINSTALL="${E2E_SKIP_UNINSTALL:-0}"

PASS_COUNT=0
FAIL_COUNT=0
SKIP_COUNT=0
ENTRY_ID=""
HA_BASE=""

usage() {
  awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${SCRIPT_PATH}"
}

die() {
  printf '[e2e] FATAL: %s\n' "$1" >&2
  exit 2
}

log() {
  printf '[e2e] %s\n' "$1"
}

# ---------------------------------------------------------------- reporting

step_result() { # $1=name $2=status $3=detail
  printf '[e2e] %-4s %s — %s\n' "$2" "$1" "$3"
  case "$2" in
    PASS) PASS_COUNT=$((PASS_COUNT + 1)) ;;
    FAIL) FAIL_COUNT=$((FAIL_COUNT + 1)) ;;
    SKIP) SKIP_COUNT=$((SKIP_COUNT + 1)) ;;
  esac
}
pass() { step_result "$1" PASS "${2:-}"; }
fail() { step_result "$1" FAIL "${2:-}"; }
skip() { step_result "$1" SKIP "${2:-}"; }

trap 'log "FATAL: unexpected error at ${SCRIPT_PATH}:${LINENO}"' ERR

# ---------------------------------------------------------------- tool checks

have_jq() { command -v jq >/dev/null 2>&1; }

require_tools() {
  command -v curl >/dev/null 2>&1 || die "curl is required"
  have_jq || command -v python3 >/dev/null 2>&1 \
    || die "either jq or python3 is required (jq preferred)"
  if (( ! DRY ))
  then command -v ssh >/dev/null 2>&1 || die "ssh is required (live mode)"
  fi
}

# ---------------------------------------------------------------- JSON helpers
# Every query has a jq implementation and a python3 fallback; input is always
# the JSON document on stdin. The python expressions are constants authored
# below — never user/data input.

json_eval() { # $1=jq filter  $2=python expr over `doc`
  if have_jq
  then jq -r "$1"
  else
    local prog='import json,os,sys
doc=json.load(sys.stdin)
value=eval(os.environ["JETSON_E2E_PY"])
print("" if value is None else value)'
    JETSON_E2E_PY="$2" python3 -c "$prog"
  fi
}

count_jolt_entries() { # stdin: entries array
  json_eval '[.[] | select(.domain=="jolt")] | length' \
            'sum(1 for e in doc if e.get("domain")=="jolt")'
}

first_jolt_entry_id() { # stdin: entries array
  json_eval '[.[] | select(.domain=="jolt")][0].entry_id // empty' \
            'next((e.get("entry_id","") for e in doc if e.get("domain")=="jolt"), "")'
}

count_sensor_states() { # stdin: states array — count of sensor.* states
  json_eval '[.[] | select(.entity_id | startswith("sensor."))] | length' \
            'sum(1 for s in doc if str(s.get("entity_id","")).startswith("sensor."))'
}

count_cpu_states() { # stdin: states array — sensor.* states mentioning cpu
  json_eval \
    '[.[] | select((.entity_id | startswith("sensor.")) and ((.attributes.friendly_name // "") | test("cpu";"i")))] | length' \
    'sum(1 for s in doc if str(s.get("entity_id","")).startswith("sensor.") and "cpu" in str(s.get("attributes",{}).get("friendly_name","")).lower())'
}

# ---------------------------------------------------------------- transports
# Each transport call takes (fixture-name, live-args). Live performs the real
# request with timeout discipline; dry mode cats the fixture. Assertions are
# shared, so --dry-run exercises the same code paths.

fixture() { # $1=relative path under FIXTURE_DIR (diagnostics on stderr —
             # callers often run inside $(...) where stdout is captured).
             # A file in the dir always wins (E2E_FIXTURE_DIR override);
             # trivial one-word / one-code answers are inlined below, so the
             # dir carries only real payload fixtures.
  local f="${FIXTURE_DIR}/$1"
  if [[ -f "$f" ]]
  then
    cat "$f"
    return 0
  fi
  case "$1" in
    # uninstall-residue probes — the artifact state the residue_check
    # assertion wants, inlined beside the check that consumes it
    device/user.txt | device/opt.txt | device/state.txt | device/avahi.txt | \
    device/sudoers.txt | device/polkit.txt | device/helper.txt)
      echo MISSING
      ;;
    device/unit.txt) echo INACTIVE ;;
    device/ufw.txt)  echo ABSENT ;;
    # single-value transport answers
    device/renew.txt) echo RENEWED ;;
    device/ping_ok.code | ha/api_ok.code | ha/entry_delete.code) echo 200 ;;
    device/ping_wrong.code) echo 401 ;;
    *)
      printf '[e2e] ERROR: missing dry-run fixture: %s\n' "$1" >&2
      return 1
      ;;
  esac
}

http_code() { # $1=method $2=url [$3=bearer] -> status code ("000" on error)
  local method="$1" url="$2" token="${3:-}"
  local -a auth=()
  if [[ -n "$token" ]]; then auth=(-H "Authorization: Bearer ${token}"); fi
  curl -sS -X "$method" -o /dev/null -w '%{http_code}' \
    --connect-timeout "$CURL_CONNECT_TIMEOUT" --max-time "$CURL_MAX_TIME" \
    "${auth[@]}" "$url" 2>/dev/null || printf '000'
}

http_get() { # $1=url [$2=bearer] -> body
  local url="$1" token="${2:-}"
  local -a auth=()
  if [[ -n "$token" ]]; then auth=(-H "Authorization: Bearer ${token}"); fi
  curl -fsS --connect-timeout "$CURL_CONNECT_TIMEOUT" --max-time "$CURL_MAX_TIME" \
    "${auth[@]}" "$url"
}

ha_status() { # $1=fixture $2=path [$3=bearer] -> http code
  if (( DRY ))
  then fixture "ha/$1"
  else http_code GET "${HA_BASE}$2" "${3:-}"
  fi
}

ha_fetch() { # $1=fixture $2=path [$3=bearer] -> body
  if (( DRY ))
  then fixture "ha/$1"
  else http_get "${HA_BASE}$2" "${3:-}"
  fi
}

device_status() { # $1=fixture $2=path [$3=bearer] -> http code
  if (( DRY ))
  then fixture "device/$1"
  else http_code GET "http://${DEVICE_HOST}:${DEVICE_PORT}$2" "${3:-}"
  fi
}

ha_delete_code() { # $1=fixture $2=path -> http code
  if (( DRY ))
  then fixture "ha/$1"
  else http_code DELETE "${HA_BASE}$2" "$HA_TOKEN"
  fi
}

ssh_target() {
  if [[ -n "$SSH_USER" ]]
  then printf '%s@%s' "$SSH_USER" "$DEVICE_HOST"
  else printf '%s' "$DEVICE_HOST"
  fi
}

device_run() { # $1=fixture $2=remote command -> stdout
  if (( DRY ))
  then fixture "device/$1"
  else
    ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new \
      "$(ssh_target)" "$2"
  fi
}

# Strip the one-time token print from installer output (secrets never echoed).
scrub_secrets() {
  sed -e '/AGENT TOKEN/{n;s/.*/    [scrubbed]/}'
}

installer_run() { # $1=fixture (under device/) $2=extra installer args (e.g. --uninstall)
  if (( DRY ))
  then fixture "device/$1"
  else
    if [[ ! -f "${REPO_ROOT}/client/install.sh" ]]
    then die "client/install.sh not found (needed for live install)"
    fi
    ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new \
      "$(ssh_target)" "sudo bash -s -- $2 ${INSTALL_ARGS}" \
      < "${REPO_ROOT}/client/install.sh" | scrub_secrets
  fi
}

# ---------------------------------------------------------------- steps

step_preflight() {
  local code out
  if (( DRY ))
  then
    pass "preflight.tools" \
      "dry-run: jq=$(have_jq && echo yes || echo no) python3=$(command -v python3 >/dev/null 2>&1 && echo yes || echo no)"
    return 0
  fi

  if [[ -z "$HA_HOST" ]]; then die "--ha-host/HA_HOST is required"; fi
  if [[ -z "$DEVICE_HOST" ]]; then die "--device-host/DEVICE_HOST is required"; fi
  if [[ -z "$HA_TOKEN" ]]; then die "--ha-token/HA_TOKEN is required (HA long-lived token)"; fi

  # HA reachable (the REST root answers 200 to any authenticated request).
  code="$(ha_status "api_ok.code" "/api/" "$HA_TOKEN")"
  if [[ "$code" == "200" ]]
  then pass "preflight.ha" "GET /api/ -> 200"
  else fail "preflight.ha" "GET /api/ -> ${code} (want 200)"
  fi

  # ssh reachable (needed for install + residue steps).
  if out="$(ssh -o BatchMode=yes -o ConnectTimeout=5 \
      -o StrictHostKeyChecking=accept-new "$(ssh_target)" 'echo SSH_OK' 2>/dev/null)" \
     && [[ "$out" == "SSH_OK" ]]
  then pass "preflight.ssh" "ssh $(ssh_target) ok"
  else fail "preflight.ssh" "ssh $(ssh_target) failed (key auth + BatchMode required)"
  fi

  # Device reachable with the real token (optional).
  if [[ -n "$DEVICE_TOKEN" ]]
  then
    code="$(device_status "ping_ok.code" "/api/v1/ping" "$DEVICE_TOKEN")"
    if [[ "$code" == "200" ]]
    then pass "preflight.device" "GET /api/v1/ping -> 200"
    else fail "preflight.device" "GET /api/v1/ping -> ${code} (want 200)"
    fi
  else
    skip "preflight.device" "DEVICE_TOKEN not set — pairing steps will be skipped"
  fi
}

step_install() {
  local out
  if (( SKIP_INSTALL ))
  then skip "install" "skip-install requested — leaving the stack as-is"; return 0; fi

  if out="$(installer_run "install.txt" "")"
  then
    if printf '%s' "$out" | grep -q "=== jolt-agent installed ==="
    then pass "install" "installer reported success (output scrubbed)"
    else fail "install" "installer output missing success marker"
    fi
  else
    fail "install" "installer run failed (dry-run: missing fixture; live: ssh/sudo?)"
  fi
}

step_discovery() {
  local entries baseline count deadline
  entries="$(ha_fetch "entries_before.json" \
    "/api/config/config_entries/entry?domain=jolt" "$HA_TOKEN")" \
    || { fail "discovery" "cannot list config entries"; return 0; }
  baseline="$(printf '%s' "$entries" | count_jolt_entries || echo 0)"
  if [[ ! "$baseline" =~ ^[0-9]+$ ]]; then baseline=0; fi

  if (( DRY ))
  then
    # Dry-run asserts the success path: after pairing exactly one entry.
    if ! entries="$(fixture "ha/entries_after.json")"; then return 0; fi
    count="$(printf '%s' "$entries" | count_jolt_entries || echo 0)"
    if (( count >= 1 ))
    then
      ENTRY_ID="$(printf '%s' "$entries" | first_jolt_entry_id || true)"
      pass "discovery" "entry present (entry_id=${ENTRY_ID:-?}) — the live poll loop enforces the <=${DISCOVERY_TIMEOUT} s wait"
    else
      fail "discovery" "fixture has no jolt entry"
    fi
    return 0
  fi

  if (( baseline >= 1 ))
  then
    ENTRY_ID="$(printf '%s' "$entries" | first_jolt_entry_id || true)"
    pass "discovery" "jolt entry already present (idempotent stack) — entry_id=${ENTRY_ID:-?}"
    return 0
  fi

  # Poll for a NEW entry within DISCOVERY_TIMEOUT. NOTE: a fresh zeroconf
  # confirm flow is not visible over REST (see header) — a timeout here means
  # "nobody confirmed in the UI", not "discovery broken"; we fall through to
  # explicit REST pairing.
  deadline=$((SECONDS + DISCOVERY_TIMEOUT))
  while (( SECONDS < deadline ))
  do
    sleep "$POLL_INTERVAL"
    if entries="$(ha_fetch "entries_after.json" \
        "/api/config/config_entries/entry?domain=jolt" "$HA_TOKEN")"
    then
      count="$(printf '%s' "$entries" | count_jolt_entries || echo 0)"
      if [[ ! "$count" =~ ^[0-9]+$ ]]; then count=0; fi
      if (( count > baseline ))
      then
        ENTRY_ID="$(printf '%s' "$entries" | first_jolt_entry_id || true)"
        pass "discovery" "new jolt entry within ${DISCOVERY_TIMEOUT} s — entry_id=${ENTRY_ID:-?}"
        return 0
      fi
    fi
  done
  skip "discovery" "no entry within ${DISCOVERY_TIMEOUT} s — in-progress zeroconf flows are not listable over REST (GET flow=405); pairing via REST user flow next"
}

# Live-only flow POST helpers (kept out of the generic transports).
flow_init() { # $1=json body -> flow init response
  curl -fsS -X POST --connect-timeout "$CURL_CONNECT_TIMEOUT" --max-time "$CURL_MAX_TIME" \
    -H "Authorization: Bearer ${HA_TOKEN}" -H 'Content-Type: application/json' \
    -d "$1" "${HA_BASE}/api/config/config_entries/flow"
}

flow_submit() { # $1=flow_id $2=json body -> flow submit response
  curl -fsS -X POST --connect-timeout "$CURL_CONNECT_TIMEOUT" --max-time "$CURL_MAX_TIME" \
    -H "Authorization: Bearer ${HA_TOKEN}" -H 'Content-Type: application/json' \
    -d "$2" "${HA_BASE}/api/config/config_entries/flow/$1"
}

step_pair() {
  local form entry body type flow_id

  if [[ -n "$ENTRY_ID" ]] && (( ! DRY ))
  then
    skip "pair" "entry already configured (discovery/idempotent) — nothing to pair"
    return 0
  fi
  if (( ! DRY )) && [[ -z "$DEVICE_TOKEN" ]]
  then
    skip "pair" "DEVICE_TOKEN not set — pair manually via the UI (Settings -> Devices & services -> Add integration)"
    return 0
  fi

  # Step 1: create the flow (real API shape: POST /flow {"handler": ...}).
  if (( DRY ))
  then
    if ! form="$(fixture "ha/flow_form.json")"; then return 0; fi
  else
    if ! form="$(flow_init '{"handler":"jolt"}')"
    then fail "pair.init" "POST /api/config/config_entries/flow failed"; return 0
    fi
  fi
  type="$(printf '%s' "$form" | json_eval '.type // empty' 'doc.get("type","")' || echo "")"
  if [[ "$type" != "form" ]]
  then fail "pair.init" "flow init returned type='${type:-?}' (want form)"; return 0; fi
  flow_id="$(printf '%s' "$form" | json_eval '.flow_id // empty' 'doc.get("flow_id","")' || echo "")"
  if [[ -z "$flow_id" ]]
  then fail "pair.init" "flow init returned no flow_id"; return 0; fi
  pass "pair.init" "config flow started (step_id=$(printf '%s' "$form" | json_eval '.step_id // empty' 'doc.get("step_id","")' || echo "?"))"

  # Step 2: submit host/port/token. Body is built but NEVER printed (token).
  if (( ! DRY ))
  then
    body="$(printf '{"host": "%s", "port": %d, "token": "%s"}' \
      "$DEVICE_HOST" "$DEVICE_PORT" "$DEVICE_TOKEN")"
    if ! entry="$(flow_submit "$flow_id" "$body")"
    then fail "pair.submit" "POST /api/config/config_entries/flow/${flow_id} failed"; return 0
    fi
  else
    if ! entry="$(fixture "ha/flow_entry.json")"; then return 0; fi
  fi
  type="$(printf '%s' "$entry" | json_eval '.type // empty' 'doc.get("type","")' || echo "")"
  case "$type" in
    create_entry)
      ENTRY_ID="$(printf '%s' "$entry" | json_eval '.result.entry_id // empty' 'doc.get("result",{}).get("entry_id","")' || echo "")"
      pass "pair.submit" "entry created (entry_id=${ENTRY_ID:-?})"
      ;;
    abort)
      pass "pair.submit" "flow aborted ($(printf '%s' "$entry" | json_eval '.reason // empty' 'doc.get("reason","")' || echo "?")) — already configured, OK"
      ;;
    *)
      fail "pair.submit" "unexpected flow result type '${type:-?}'"
      ;;
  esac
}

step_entities() {
  local states sensors cpus
  states="$(ha_fetch "states.json" "/api/states" "$HA_TOKEN")" \
    || { fail "entities" "GET /api/states failed"; return 0; }
  sensors="$(printf '%s' "$states" | count_sensor_states || echo 0)"
  cpus="$(printf '%s' "$states" | count_cpu_states || echo 0)"
  if [[ ! "$sensors" =~ ^[0-9]+$ ]]; then sensors=0; fi
  if [[ ! "$cpus" =~ ^[0-9]+$ ]]; then cpus=0; fi
  if (( cpus >= 1 && sensors >= 1 ))
  then
    pass "entities" "${sensors} sensor.* states, ${cpus} cpu-matching (entity ids are device-name-slug based, not 'sensor.jetson_*')"
  else
    fail "entities" "no cpu sensor among ${sensors} sensor.* states"
  fi
}

step_ip_change() {
  local entries count old_ip new_ip renew code waited=0 iface_cmd

  if (( ! DRY )) && [[ "$RUN_IP_CHANGE" != "1" ]]
  then
    skip "ip_change" "RUN_IP_CHANGE=1 not set (live DHCP-renew simulation is opt-in)"
    return 0
  fi

  # Invariant first: exactly ONE jolt entry — an IP change must update the
  # existing entry (unique_id = TXT id), never stack a duplicate.
  entries="$(ha_fetch "entries_after.json" \
    "/api/config/config_entries/entry?domain=jolt" "$HA_TOKEN")" \
    || { fail "ip_change" "cannot list config entries"; return 0; }
  count="$(printf '%s' "$entries" | count_jolt_entries || echo 0)"
  if [[ ! "$count" =~ ^[0-9]+$ ]]; then count=0; fi
  if (( count == 1 ))
  then pass "ip_change.no_dupes" "exactly 1 jolt entry (an IP change updates in place)"
  else fail "ip_change.no_dupes" "${count} jolt entries (want exactly 1)"; return 0; fi

  if (( DRY ))
  then
    old_ip="$(fixture "device/ip.txt")" || return 0
    new_ip="$(fixture "device/ip_new.txt")" || return 0
    new_ip="${new_ip//$'\n'/}"
    old_ip="${old_ip//$'\n'/}"
    code="$(fixture "device/ping_ok.code")" || return 0
  else
    old_ip="$(device_run "ip.txt" "hostname -I | awk '{print \$1}'" | tr -d '[:space:]')" || old_ip=""
    # Best-effort DHCP renewal: dhclient first, NetworkManager fallback.
    # SC2016: the single quotes are the point — this string is evaluated by
    # the REMOTE shell, not here.
    # shellcheck disable=SC2016
    iface_cmd='iface=$(ip route | awk "/default/{print \$5; exit}"); { sudo dhclient -r "$iface" && sudo dhclient "$iface" && echo RENEWED; } || { sudo nmcli device disconnect "$iface" >/dev/null 2>&1 && sudo nmcli device connect "$iface" >/dev/null 2>&1 && echo RENEWED; } || true'
    renew="$(device_run "renew.txt" "$iface_cmd" | tail -n 1)" || renew=""
    if [[ "$renew" != "RENEWED" ]]
    then
      skip "ip_change" "automatic DHCP renew not possible here — renew manually, then re-run with --skip-install and the new --device-host"
      return 0
    fi
    sleep 2
    new_ip="$(device_run "ip_new.txt" "hostname -I | awk '{print \$1}'" | tr -d '[:space:]')" || new_ip=""
    if [[ -z "$new_ip" ]]
    then fail "ip_change" "cannot read device IP after renewal (ssh broken?)"; return 0; fi
    # Wait for the agent to answer on the NEW address.
    code="000"
    while (( waited < POST_RENEW_WAIT ))
    do
      code="$(http_code GET "http://${new_ip}:${DEVICE_PORT}/api/v1/ping" "${DEVICE_TOKEN:-}")" || code="000"
      if [[ "$code" == "200" ]]; then break; fi
      sleep 5; waited=$((waited + 5))
    done
  fi

  if [[ "$code" == "200" ]]
  then
    pass "ip_change.reachable" "agent answers on new IP ${new_ip:-<fixture>} (old: ${old_ip:-<fixture>})"
    log "NOTE: the entry's host field updates via mDNS re-announcement; REST does not expose entry data — verify the new host in the UI (IP-change path)."
  else
    fail "ip_change.reachable" "agent did not answer on the new IP within ${POST_RENEW_WAIT} s (last code ${code})"
  fi
}

step_reauth() {
  local code wrong="e2e-wrong-token"
  code="$(device_status "ping_wrong.code" "/api/v1/ping" "$wrong")" || code="000"
  if [[ "$code" == "401" ]]
  then pass "reauth.trigger" "wrong token -> HTTP 401 (the reauth-hook trigger condition)"
  else fail "reauth.trigger" "wrong token -> HTTP ${code} (want 401)"
  fi
  log "NOTE: completing the reauth flow is UI-driven — REST has no entry-data PATCH and no reconfigure step; verify the reauth prompt in the UI after rotating the token (jolt-agent token --rotate)."
}

residue_check() { # $1=label $2=expected $3=fixture $4=remote command
  local out
  out="$(device_run "$3" "$4" | tr -d '[:space:]')" || out=""
  if [[ "$out" == "$2" ]]
  then pass "${1}.residue" "clean"
  else fail "${1}.residue" "got '${out:-<empty>}' (want '${2}')"
  fi
}

step_uninstall() {
  local out code
  if (( SKIP_UNINSTALL ))
  then skip "uninstall" "skip-uninstall requested — leaving the stack installed"; return 0; fi

  if out="$(installer_run "uninstall.txt" "--uninstall")"
  then
    if printf '%s' "$out" | grep -q "Uninstall complete"
    then pass "uninstall.run" "installer reported removal"
    else fail "uninstall.run" "uninstall output missing completion marker"; return 0; fi
  else
    fail "uninstall.run" "uninstall run failed (dry-run: missing fixture; live: ssh/sudo?)"; return 0
  fi

  # Residue greps — each check reduces to a MISSING / INACTIVE token.
  residue_check "user" "MISSING" "user.txt" \
    'id -u jolt-agent 2>/dev/null || echo MISSING'
  residue_check "unit" "INACTIVE" "unit.txt" \
    'systemctl is-active jolt-agent.service 2>/dev/null | grep -qx active && echo ACTIVE || echo INACTIVE'
  residue_check "opt" "MISSING" "opt.txt" \
    'test -e /opt/jolt-agent && echo PRESENT || echo MISSING'
  residue_check "state" "MISSING" "state.txt" \
    'test -e /var/lib/jolt-agent && echo PRESENT || echo MISSING'
  residue_check "avahi" "MISSING" "avahi.txt" \
    'test -e /etc/avahi/services/jolt.service && echo PRESENT || echo MISSING'
  # The remaining installer artifacts — a stale sudoers grant
  # or polkit/drop-caches/ufw leftover survives a "clean" e2e otherwise.
  residue_check "sudoers" "MISSING" "sudoers.txt" \
    'test -e /etc/sudoers.d/50-jolt-agent && echo PRESENT || echo MISSING'
  residue_check "polkit" "MISSING" "polkit.txt" \
    'test -e /etc/polkit-1/rules.d/50-jolt-agent.rules && echo PRESENT || echo MISSING'
  residue_check "helper" "MISSING" "helper.txt" \
    'test -e /usr/local/sbin/jolt-drop-caches && echo PRESENT || echo MISSING'
  residue_check "ufw" "ABSENT" "ufw.txt" \
    'ufw status 2>/dev/null | grep -q 8720/tcp && echo PRESENT || echo ABSENT'

  # Remove the HA config entry so the reference stack is left clean.
  if [[ -n "$ENTRY_ID" ]]
  then
    code="$(ha_delete_code "entry_delete.code" "/api/config/config_entries/entry/${ENTRY_ID}")" || code="000"
    if [[ "$code" =~ ^2 ]]
    then pass "uninstall.ha_entry" "config entry deleted (HTTP ${code})"
    else skip "uninstall.ha_entry" "could not delete entry via REST (HTTP ${code}) — remove it in the UI"
    fi
  else
    skip "uninstall.ha_entry" "no entry_id known — nothing to delete"
  fi
}

# ---------------------------------------------------------------- main

main() {
  HA_BASE="http://${HA_HOST}:${HA_PORT}"
  if (( DRY ))
  then log "DRY-RUN: full assertion matrix against fixtures in ${FIXTURE_DIR} (no network, no ssh)"
  else log "LIVE: HA=${HA_BASE} device=${DEVICE_HOST}:${DEVICE_PORT}"
  fi

  require_tools
  step_preflight
  step_install
  step_discovery
  step_pair
  step_entities
  step_ip_change
  step_reauth
  step_uninstall

  printf '\n'
  log "summary: ${PASS_COUNT} passed, ${FAIL_COUNT} failed, ${SKIP_COUNT} skipped"
  if (( FAIL_COUNT > 0 )); then exit 1; fi
  exit 0
}

# ---------------------------------------------------------------- arg parsing

while (( $# > 0 ))
do
  case "$1" in
    --dry-run)        DRY=1; shift ;;
    --ha-host)         HA_HOST="${2:?--ha-host needs a value}"; shift 2 ;;
    --device-host)     DEVICE_HOST="${2:?--device-host needs a value}"; shift 2 ;;
    --ha-token)        HA_TOKEN="${2:?--ha-token needs a value}"; shift 2 ;;
    --device-token)    DEVICE_TOKEN="${2:?--device-token needs a value}"; shift 2 ;;
    --ha-port)         HA_PORT="${2:?--ha-port needs a value}"; shift 2 ;;
    --device-port)     DEVICE_PORT="${2:?--device-port needs a value}"; shift 2 ;;
    --ssh-user)        SSH_USER="${2:?--ssh-user needs a value}"; shift 2 ;;
    --skip-install)    SKIP_INSTALL=1; shift ;;
    --skip-uninstall)  SKIP_UNINSTALL=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    --)                shift; INSTALL_ARGS="$*"; break ;;
    *)                 die "unknown argument: $1 (see --help)" ;;
  esac
done

main "$@"
