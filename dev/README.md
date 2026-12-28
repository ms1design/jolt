# Disposable HA dev stack + Playwright e2e

A throwaway `docker compose` stack that IS the test fixture: Home Assistant
with the Jolt integration pre-mounted, the **real** `jolt-agent` running in
dev mode (jtop provider when importable, otherwise the Spark `/proc` provider; stubs only if neither loads),
onboarding automated to zero clicks, and a Playwright UI suite driving the
dashboard.

**Production-HA deploys are retired as a test path.** The deploy scripts in
`ci/` (`ha-deploy.sh` / `ha-rollback.sh` / …) remain only as manual ⛔
production escape hatches; all integration/UI testing happens here.

```
dev/docker-compose.yml   ha (pinned image) + agent (python:3.13-slim, editable client/)
dev/prepare.py            zero-click onboarding + entry + dashboard (stdlib-only)
e2e/                      Playwright suite (storageState-seeded auth)
```

## Local runbook

Prereqs: Docker Engine ≥ 23 with the compose plugin, Python 3.10+, Node 20+,
and the card bundle built **before** first boot (`npm run build` syncs
`frontend/dist/jolt-ha-card.js` into `custom_components/jolt/www/`, which the
integration serves itself):

```sh
npm --prefix frontend ci && npm --prefix frontend run build

# Token: export it now or put JOLT_AGENT_TOKEN=... in dev/.env
# (compose auto-reads dev/.env). The agent refuses to start without it.
export JOLT_AGENT_TOKEN=...

# 1. seed the config dir (stack must be DOWN; --fresh wipes everything)
python3 dev/prepare.py --fresh

# 2. boot
docker compose -f dev/docker-compose.yml up -d

# 3. orchestrate: onboarding → LLAT → config entry → entities → dashboard
#    (writes e2e/playwright/.auth/hass.json + stack.json)
python3 dev/prepare.py

# 4. UI suite
cd e2e && npm ci && npx playwright install chromium
npm test              # default suite (stack left untouched)
npm run test:slow     # agent-down scenario (STOPS/STARTS the agent service)

# 5. cleanup
docker compose -f dev/docker-compose.yml down -v
```

Cold-boot budget: image pull (first time) + ~30–90 s boot + ~15 s
orchestration. `prepare.py` waits up to 300 s for boot and 180 s for the
first entities (`--boot-timeout` / `--entity-timeout`).

### Dev energy fixture

The stack seeds a **dev-only virtual house meter** (`sensor.jolt_house_energy_dev`,
`packages/jolt_dev.yaml` — never shipped): the live sum of every energy sensor the
integration exposes, plus a grid Energy source tariffing it at 1.0 PLN/kWh
(`prepare.py` wires `energy/save_prefs` idempotently). Purpose: exercise the
energy-price resolution, cost/savings sensors and cards with zero hardware.
The sensor appears on the HA start AFTER the first seed — restart once and re-run
`prepare.py` (it no-ops with a hint until the entity is live). Neither the package
nor the energy-prefs write touch production paths.

### Warm re-runs

`python3 dev/prepare.py` without `--fresh` is idempotent: it skips
onboarding (reusing the stored long-lived token), skips the config entry if
one exists, updates the Lovelace resource URL in place when the bundle
version changed (cache busting — never duplicates the entry), and
regenerates the dashboard views over the same url_path. If the stored
token went stale (config wiped underneath you), re-run with `--fresh`
(stack DOWN first — `docker compose down` before wiping a live config dir).

### Iterating on integration code

Custom-integration code changes always need a **full container restart**
(quick reload is YAML-only):

```sh
docker compose -f dev/docker-compose.yml restart ha
python3 dev/prepare.py    # re-orchestrates; idempotent
```

### Dev identity == host identity

The agent reports `platform.node()` (hostname) and the primary LAN-route IP
(UDP-connect trick) — i.e. **what its host sees**. In production the agent
runs ON the device, so that is the Jetson's own identity (its hostname and
LAN address). In the dev stack the agent used to run bridge-networked, so
it honestly reported the container id and docker-bridge address — correct
code, container-level vantage.

The compose file now gives the agent `network_mode: host` plus an explicit
`hostname` (default `jolt-dev-host`; per-machine override via `dev/.env`:
`JOLT_DEV_HOSTNAME=...`), so the container's vantage equals the host's
and the hostname/IP sensors show the real host identity.

Consequences (dev stack only — never ship this):

- The agent's `8720` listens on the host's interfaces; token auth is still
  enforced, but the port is no longer loopback-only.
- The HA config entry's `host: "agent"` resolves through the HA service's
  `extra_hosts: agent:host-gateway` alias (docker bridge gateway = the
  host) — no entry surgery and no `prepare.py` changes needed.

### Update-entity manifest requirement

`update.<device>_agent` reads `latest_version` from the channel manifest at
`update_manifest_url` (default `DEFAULT_MANIFEST_URL`:
`https://github.com/ms1design/jolt/releases/latest/download/agent-manifest.json`).
The HA container can reach GitHub (DNS, TCP, TLS all work), but while
`ms1design/jolt` is not published with a release asset named
`agent-manifest.json` the URL answers **HTTP 404**. Every update entity then
keeps `latest_version = null`, which HA renders as `unknown` — expected on this
dev stack, not an integration defect (see `docs/release-setup.md` Phase A /
release runbook for publication).

Reproduce read-only from the running container:

```sh
docker exec jolt-dev-ha-1 python -c "import urllib.request as u; u.urlopen('https://github.com/ms1design/jolt/releases/latest/download/agent-manifest.json', timeout=15)"
# urllib.error.HTTPError: HTTP Error 404: Not Found
```

The dev `configuration.yaml` sets `logger: default: error`, so the
integration's `manifest fetch: HTTP 404` / `release manifest unreachable`
WARNING lines are not shown in the container log; lower `default` (or add
`custom_components.jolt: warning`) to see them. To exercise the update entity
on a fresh stack, point the entry option `update_manifest_url` at a reachable
manifest (e.g. a local fixture served over HTTP).

## Tokens & env

Dev-only defaults: the HA port is published loopback-only. The agent runs
with `network_mode: host`, so its port listens on the host's interfaces
with token auth enforced — `JOLT_AGENT_TOKEN` is required (no default),
and nothing secret ships in the repo.

| Variable | Default | Meaning |
|---|---|---|
| `HA_TAG` | `2026.12.2` | HA image tag (pinned; 2026.12 = local `brand/` support + the brands local API; the 2026.4.1 check_config regression is long fixed). Bump deliberately. |
| `HA_PORT` | `8123` | Loopback-published HA port. |
| `JOLT_AGENT_TOKEN` | **required (no default)** | Agent bearer token; the same value is fed into the HA config entry by `prepare.py` (`--agent-token`). Set it via `export JOLT_AGENT_TOKEN=...` or in `dev/.env`. |
| `JOLT_DEV_HOSTNAME` | `jolt-dev-host` | Hostname the dev agent container reports; set per machine in `dev/.env`. |
| `E2E_HA_BASE` | `http://localhost:8123` | Base URL for `prepare.py` and the Playwright suite (`E2E_HA_BASE`). |

`prepare.py` flags: `--base-url --config-dir --auth-dir --username
--password --agent-host --agent-port --agent-token --boot-timeout
--entity-timeout --fresh`. The onboarding username MUST stay lowercase
(HA normalizes and rejects mixed case).

The dashboard lands on the storage-mode dashboard `jetson-e2e` carrying one
native-card view per jetson device (every registry entity exactly once) plus
a dedicated `Custom cards` view rendering `custom:jolt-device-card` (one
per device) and — when a cluster device exists in the registry —
`custom:jolt-cluster-card`. The card module is served by the integration at
`/jolt/jolt-ha-card.js?v=<version>-<digest>` (the version+digest query
cache-busts the browser). The exact URLs and resolved entity ids are
recorded in `e2e/playwright/.auth/stack.json` by `prepare.py` — tests read
them from there, never hardcode.

## Test layout

| File | What it proves |
|---|---|
| `e2e/tests/ui.spec.ts` | entry loaded; jetson sensors + update entity present; device card renders (shadow-DOM piercing) with gauge values; cluster card absent-or-graceful |
| `e2e/tests/login.spec.ts` | the login leg: fresh context → authorize page → dashboard (exercises the real OAuth path) |
| `e2e/tests/agent-down.spec.ts` (`@slow`) | `docker compose stop agent` ⇒ `agent_connected` flips off (the availability signal; entities go unavailable after 3×interval) ⇒ `start agent` ⇒ recovery |

The agent-down test toggles the stack via `docker compose` (child_process) —
it is **excluded from the default run** (`npm test` greps `@slow` out) so the
fast suite never mutates the stack. Run it explicitly (`npm run test:slow`).

## CI

The Playwright e2e suite is a **manual/local** run on a machine with Docker +
compose, python3, and node 20+ (see the runbook above); `ci.yml` currently
runs the Python/agent/frontend gates only (no docker-in-CI e2e job). Keep the
runbook green before any release. See `docs/CI.md` for the workflow table.

## Cleanup

```sh
docker compose -f dev/docker-compose.yml down -v --remove-orphans
rm -rf dev/ha-config e2e/playwright/.auth   # optional full reset
```

`dev/ha-config/` and `e2e/playwright/` artifacts are gitignored.