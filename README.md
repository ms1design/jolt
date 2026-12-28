<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./frontend/src/assets/logo/jolt_logo_white.svg">
    <img src="./frontend/src/assets/logo/jolt_logo.svg" alt="Jolt" width="264">
  </picture>
</p>

<p align="center">
  <b><em>Every joule your edge AI fleet burns — measured, priced and compared, live in Home Assistant.</em></b>
</p>

<p align="center">
  <a href="https://github.com/ms1design/jolt/releases"><img src="https://img.shields.io/github/v/release/ms1design/jolt?include_prereleases&label=release&color=2ea043" alt="Release"></a>
  <a href="https://github.com/ms1design/jolt/actions/workflows/ci.yml"><img src="https://github.com/ms1design/jolt/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/ms1design/jolt/actions/workflows/validate.yml"><img src="https://github.com/ms1design/jolt/actions/workflows/validate.yml/badge.svg?branch=main" alt="Validate"></a>
  <a href="https://pypi.org/project/jolt-agent/"><img src="https://img.shields.io/pypi/v/jolt-agent" alt="PyPI"></a>
  <img src="https://img.shields.io/badge/license-MIT%20%C2%B7%20AGPL--3.0-blue" alt="License: MIT · AGPL-3.0">
  <img src="https://img.shields.io/badge/platform-Jetson%20%C2%B7%20DGX%20Spark-76b900" alt="Platforms: Jetson and DGX Spark">
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.12-41bdf5" alt="Home Assistant 2026.12">
</p>

<p align="center">
  <a href="#-key-features">Features</a> •
  <a href="#quickstart">Quickstart</a> •
  <a href="#supported-devices--features">Devices</a> •
  <a href="#costs-local-vs-cloud">Costs</a> •
  <a href="#automation-blueprints">Automations</a> •
  <a href="#custom-device-cards">Cards</a> •
  <a href="#security">Security</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero/left-center-circles-bars-dark.png">
    <img src="docs/assets/hero/left-center-circles-bars-light.png" alt="Jolt" width="100%">
  </picture>
</p>

## What is ⚡ Jolt?

**Jolt makes the appetite of your edge hardware visible.** An NVIDIA Jetson or DGX Spark that serves you all day — models, inference, fans spinning — disappears into "the server is warm" unless someone measures it. Jolt was created for that purpose:

- **[Device agent](#the-jolt-on-device-agent)** — a tiny systemd service on the Jetson/Spark that reads `jtop` at full fidelity and speaks a clean, authenticated JSON API over the LAN;
- **Home Assistant integration** — real-time sensors (SSE push), the energy panel hookup, and a full control surface, one config entry per device;
- **[Two custom cards](#custom-device-cards)** — a Device Card and a Cluster Card with a visual editor – ready for your Dashboard, no YAML required;
- **[Real-time cost lens](#costs-local-vs-cloud)** — token-level economics that prices your inference in your currency and compares it to the cloud, honestly;
- Set of **[Automation Blueprints](#automation-blueprints)** — alerting, cooling and power guardrails, one click each.

## ⚡ Key Features

<table width="100%">
  <tr>
    <td width="33%" valign="top">
      <h3>📈&nbsp;Real-time everything</h3>
      <p><b>Server-sent events, 1s cadence.</b> Per-core CPU + governor, GPU & engine loads, clocks, RAM/swap, thermals, disk.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🔌&nbsp;Power & energy</h3>
      <p><b>Every rail, separately.</b> Per-rail power in watts, total draw, and a real energy sensor that plugs into the HA Energy dashboard.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🛎️&nbsp;Full control room</h3>
      <p><b>Fan, power mode, clocks — from the UI.</b> Fan PWM/presets, <code>nvpmodel</code>, <code>jetson_clocks</code>, reboot & power actions, GPU clock caps, even <code>drop_caches</code>.</p><br />
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>🧠&nbsp;Inference observability</h3>
      <p><b>Your LLM servers, auto-discovered.</b> Engines are tracked per model — tokens/s live, prompt/completion/cached sensors — while the LiteLLM layer adds actual pricing.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>💰&nbsp;Costs: local vs cloud</h3>
      <p><b>Your-currency per 1M token, truthfully.</b> Live tokens/s, J/token and real-time local cost, with totals accrued — metered energy paired to the exact tokens it served, against the cloud price of the same token mix.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🎛️&nbsp;Cards with an editor</h3>
      <p><b>Zero-YAML dashboards.</b> Gauge rows you can reorder, sparklines, device renders, cluster aggregates — all configured visually.</p><br />
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>🧩&nbsp;DGX Spark clustering</h3>
      <p><b>Multiple Sparks, one cluster device.</b> QSFP-cabled DGX Spark units are detected automatically and grouped into a cluster device with aggregate sensors and a dedicated HA dashboard card.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🤖&nbsp;Automations &amp; scripts</h3>
      <p><b>Every control is a standard action.</b> Buttons, switches, selects and numbers register as ordinary entity actions, so HA automations, scripts and voice can drive the device.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🔄&nbsp;Self-updating agent</h3>
      <p><b>Upgrades without SSH.</b> An HA update entity stages each release, verifies its sha256, health-checks it and rolls back on failure — stable/beta channels.</p><br />
    </td>
  </tr>
</table>

## Quickstart

### Jetson & DGX Spark: Install the Jolt Agent

```bash
curl -fsSL https://raw.githubusercontent.com/ms1design/jolt/main/client/install.sh | sudo bash
```

<!-- ha-marketplace:exclude-start -->

### Home Assistant: Install Jolt Integration

Restart HA, the devices are automatically detected. The dashboard cards ship with the integration and load automatically.
<p><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=ms1design&repository=jolt&category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Add the jolt integration via the Home Assistant Marketplace"></a></p>

<!-- ha-marketplace:exclude-end -->

> [!TIP]  
> **Optional HA Automations**
>
> Scroll to [Automation Blueprints](#automation-blueprints), hit **Import blueprint**, pick your entities. No YAML, all ready for rapid configuration.

## Supported Devices & Features

| Capability | <img src="frontend/src/assets/devices/optimized/orin_nano.png" height="84" alt="Orin Nano"><br><b>Jetson Orin Nano&nbsp;/&nbsp;NX</b> | <img src="frontend/src/assets/devices/optimized/agx_orin.png" height="84" alt="AGX Orin"><br><b>Jetson AGX Orin</b> | <img src="frontend/src/assets/devices/optimized/agx_thor.png" height="84" alt="AGX Thor"><br><b>Jetson AGX Thor</b> | <img src="frontend/src/assets/devices/optimized/dgx_spark.png" height="84" alt="DGX Spark"><br><b>DGX Spark(s)</b> |
| :--- | :---: | :---: | :---: | :---: |
| <strong>Real-time telemetry</strong>: utilization, clocks, memory, temperatures | ✅ | ✅ | ✅ | ✅¹ |
| <strong>Energy usage</strong>: rails & thermal zones (trip points, throttle flags) | ✅ | ✅ | ✅ | ✅ |
| <strong>Fan</strong> telemetry (RPM) & control — duty % + profiles (Jetson) | ✅ | ✅ | ✅ | ✅² |
| <strong>GPU</strong> clock ceiling control | ✅¹ | ✅¹ | ✅¹ | ✅¹ |
| <strong><code>jetson_clocks</code></strong> toggle + boot persist | ✅ | ✅ | ✅ | — |
| <strong>Power control buttons</strong> — reboot / poweroff | ✅ | ✅ | ✅ | ✅ |
| <strong>Drop caches</strong> — free the device memory | ✅ | ✅ | ✅ | ✅ |
| <strong>Token economics</strong> — local vs cloud, per model | ✅ | ✅ | ✅ | ✅ |
| <strong>Agent lifecycle</strong> — update entity, channels, maintenance window | ✅ | ✅ | ✅ | ✅ |
| <strong>Cluster member</strong> — QSFP fabric, aggregate cluster device | — | — | — | ✅ |

> [!NOTE]  
> ¹ Offered once the on-device probe confirms it for your unit — the capability matrix is resolved at runtime, and what the board can't do, the integration doesn't offer.<br>
> ² DGX Spark fans are EC-owned and read-only: RPM and PWM duty percentage telemetry only, no presets or duty control.

| <img src="docs/assets/cluster-buildup.gif" width="140" alt="DGX Spark Cluster"> | <h3>Cluster Support</h3><p>DGX Spark boxes cabled via QSFP are detected automatically (peer signals, ARP, link state) and grouped, with your confirmation, into a <strong>cluster device</strong> with aggregate sensors, a dedicated card, and a degraded-member banner. Disbanding is one click and never touches the members. Unknown P-numbers degrade gracefully: sections the board lacks are absent, never zero.</p> |
| :---: | :--- |

### Host requirements

- **Single mDNS stack per host** — run either `avahi-daemon` or the agent's own zeroconf publisher, never both (RFC 6762 §15). The announcement TXT fits the 200 B budget and carries `auth=token` (the token rides only when it fits) — credentials are never required in TXT.
- Open **5353/udp** (mDNS) and **8720/tcp** (agent API) in the host firewall (e.g. ufw). A Docker bridge NATs multicast — use **host networking** or take the **Manual-add fallback** (host + token).
- **Same subnet required** — there is no VLAN reflector in v1.
- Renaming the Home Assistant instance is cosmetic; identity comes from the id TXT → `unique_id`.
- HAOS developer SSH uses port 22222 (Dropbear); the dev stack uses the container door.

### Adding new device

If you already installed the [Jolt Integration in Home Assistant and the Jolt Agent](#quickstart) on the device, it should be automatically detected in your Home Assistant at <b>Settings</b> → <b>Devices & services</b> page — pairing is zero-touch: the token rides the LAN-local announcement, so the entry is created without any input. 

If you want to add a device to your fleet manually (or re-pair after a token rotation), open <b>Settings</b> → <b>Devices &amp; services</b> → <b>Add integration</b> → <b>Jolt</b> and paste the token from <code>jolt-agent token --show</code>:

<!-- ha-marketplace:exclude-start -->

<a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=jolt"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open the jolt integration config flow"></a>

<!-- ha-marketplace:exclude-end -->

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/ui-flow-config-dark@2x.png">
          <img src="docs/assets/screens/ui-flow-config-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/ui-device-page-dark@2x.png">
          <img src="docs/assets/screens/ui-device-page-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

## Use cases

<table width="100%">
  <tr>
    <td width="33%" valign="top">
      <h3>🤫&nbsp;The quiet GPU tax</h3>
      <p>a Jetson serving Home Assistant, Frigate or an LLM around the clock: see the watts, the joules-per-token and the money, live.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>☁️&nbsp;Local-vs-cloud verdicts</h3>
      <p>the economics engine prices the same token mix on your meter and at cloud list prices, per model; the savings sensor is the ongoing answer.</p><br />
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>🌡️&nbsp;Thermal and power hygiene</h3>
      <p>envelope control (power mode, jetson_clocks, fan curve) with confirmations, plus the history to prove the box never throttled during the long job.</p><br />
    </td>
    <td width="33%" valign="top">
      <h3>🖥️&nbsp;Fleet view & management</h3>
      <p>the cluster card aggregates members; one glance for the whole bank of devices.</p><br />
    </td>
  </tr>
</table>

### Costs: Local vs Cloud

The flagship question — *should this token have gone to the cloud?* — answered per model, continuously. Cloud parity is priced from a **LiteLLM proxy with per-token costs configured for each model** (`input_cost_per_token` and friends) — set that up once per [docs/litellm.md](docs/litellm.md); without it the cloud/savings sensors stay unknown while telemetry, energy and local accounting keep working.

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/device-spark-costs-dark@2x.png">
          <img src="docs/assets/screens/device-spark-costs-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/ui-options-inference-services-dark@2x.png">
          <img src="docs/assets/screens/ui-options-inference-services-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

> [!TIP]  
> The energy price is **the HA Energy panel's**: price the device's grid entry once and every cost sensor follows. Cache-friendly by design — the parity basis is the same three-class model cloud vendors invoice with, so the comparison is apples-to-apples. The full derivation lives in [docs/token-economics.md](docs/token-economics.md).

| Sensor | Question it answers |
| --- | --- |
| `token_cost_local` | what did this window of tokens cost in energy (per Mtoken, your tariff) |
| `token_cost_cloud` | what would the same token mix cost at blended cloud prices |
| `token_savings_rate` | the live verdict — local minus cloud, per Mtoken |
| `token_savings_total` / `token_spend_total` | the running tallies, per model in attributes |
| `joules_per_token` | raw physics, no economics — the engineer's view |

### Automation Blueprints

Eight battle-tested automations, no YAML required: click **Import blueprint**, pick your entities in the dialog, done. They work through
[My Home Assistant](https://my.home-assistant.io/) — the button opens the import dialog on YOUR instance with the blueprint pre-filled. Prefer manual?
Settings → Automations & scenes → Blueprints → **Import blueprint**, and paste the blueprint's raw URL:
```
https://raw.githubusercontent.com/ms1design/jolt/main/blueprints/automation/<name>.yaml
```

| Blueprint | What it does | One-click install |
| --- | --- | --- |
| 🌡️&nbsp;[Thermal Guardian](https://github.com/ms1design/jolt/blob/main/blueprints/automation/thermal-guardian.yaml) | Sustained-heat warning, critical escalation with forced fan, all-clear on recovery | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fthermal-guardian.yaml) |
| 🛡️&nbsp;[Throttle Watch](https://github.com/ms1design/jolt/blob/main/blueprints/automation/throttle-watch.yaml) | OC-counter tick / throttle flag → thermal-clocking alert | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fthrottle-watch.yaml) |
| 🌬️&nbsp;[Ambient Fan Coach](https://github.com/ms1design/jolt/blob/main/blueprints/automation/ambient-fan-coach.yaml) | Fan duty tracks device temp, boosted by outdoor heat — quiet when cool | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fambient-fan-coach.yaml) |
| ⚡&nbsp;[Power Guardian](https://github.com/ms1design/jolt/blob/main/blueprints/automation/power-guardian.yaml) | Sustained draw over budget → alert + automatic power-mode downshift | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fpower-guardian.yaml) |
| 🪫&nbsp;[UPS Safe Shutdown](https://github.com/ms1design/jolt/blob/main/blueprints/automation/ups-safe-shutdown.yaml) | Mains loss / low battery → graceful shutdown via the jolt power button | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fups-safe-shutdown.yaml) |
| ✅&nbsp;[Availability Watch](https://github.com/ms1design/jolt/blob/main/blueprints/automation/availability-watch.yaml) | Device/agent gone silent → page; recovery notice when back | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Favailability-watch.yaml) |
| 🔗&nbsp;[Cluster Link Watch](https://github.com/ms1design/jolt/blob/main/blueprints/automation/cluster-link-watch.yaml) | Cluster QSFP link under rate → cable/negotiation warning | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fcluster-link-watch.yaml) |
| 🚄&nbsp;[Green Hours Performance](https://github.com/ms1design/jolt/blob/main/blueprints/automation/green-hours-performance.yaml) | Energy price / solar surplus drives power mode: performance ↔ quiet | [![Import blueprint to My Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fms1design%2Fjolt%2Fmain%2Fblueprints%2Fautomation%2Fgreen-hours-performance.yaml) |

## Custom Device Cards

Two cards, one bundle, a real editor, **served and loaded by the Jolt integration** once configured (`/jolt/jolt-ha-card.js`) — no separate card install or dashboard resource:

<table width="100%">
  <tr>
    <td width="33%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/device-orin-power-dark@2x.png">
          <img src="docs/assets/screens/device-orin-power-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="33%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/cluster-panels-circles-dark@2x.png">
          <img src="docs/assets/screens/cluster-panels-circles-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="33%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/editor-device-dark@2x.png">
          <img src="docs/assets/screens/editor-device-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

- **Device card** — hero gauges (order them), utilization chart with transient-aware smoothing, power rails, inference strip (tokens/s, models, cost row), device render matched from the registry model string.
- **Cluster card** — aggregate bars per member, degraded banner with click-through, cluster-level token/cost totals.
- **Both** — `getConfigElement()` visual editors: pick entities from menus, toggle gauge keys, set smoothing; `getStubConfig()` sensible the moment you drop the card on the dashboard. Every option, editor-exposed or YAML-only: [docs/cards-configuration.md](docs/cards-configuration.md).

## Troubleshooting

- **No entities / all unavailable** — `jolt-agent doctor` on the device; then the entity diagnostics in HA. The coordinator logs one line on connection loss and one on recovery.
- **Discovery silent** — single mDNS stack per host (below); or add manually with host + token.
- **Cost sensors unknown** — the LiteLLM proxy needs per-token prices ([docs/litellm.md](docs/litellm.md)); without them everything else keeps working.
- **Update stuck in progress** — the agent restarts during upgrade; the watch window is `UPGRADE_WATCH_SECONDS`-bounded and surfaces a repair issue on failure.

### Jolt Agent Doctor

```bash
jolt-agent doctor   # verify: service, token, mDNS, jtop socket
```

## Uninstalling

### The Jolt integration in Home Assistant

***Settings** → **Devices & services** → **Jolt** → **⋮** → **Delete*** — entities and the registry entries go with it; the Lovelace cards remain until you remove them from the dashboard.

### The Jolt Agent on each Jetson / Spark device

The installer's `--uninstall` is the full, residue-free teardown — service, polkit, sudoers,
helper, avahi announcement, `/opt/jolt-agent`, the state dir (token + device id) and the
`jolt-agent` user:

```bash
curl -fsSL https://raw.githubusercontent.com/ms1design/jolt/main/client/install.sh | sudo bash -s -- --uninstall
```

## Documentation

| Document | Contents |
| --- | --- |
| [Device configuration](docs/device-configuration.md) | per-device options: intervals, scan, cost & update knobs, cluster entry options |
| [Cards Configuration](docs/cards-configuration.md) | visual editor walk-through; every YAML key, type, default for both cards |
| [Architecture](docs/architecture.md) | how the pieces fit: agent, transports, control path, cost pipeline, trust model |
| [LiteLLM setup](docs/litellm.md) | price your models per token for the local-vs-cloud parity |
| [Token economics](docs/token-economics.md) | the cost model: windowed marginal, parity basis, honest unknowns |
| [CI](docs/CI.md) | the test towers and what gates a release |
| [Release setup](docs/release-setup.md) | GitHub · PyPI · Marketplace bootstrap, trusted publishing, and the release-day runbook |

### Known limitations

- One config entry per device — the integration never fans out subentries.
- Cluster groups are same-LAN constructs; no cross-subnet member discovery.
- The agent must run on the device itself — no containerized jtop (the socket is root-owned).
- Cloud pricing requires the LiteLLM proxy metadata; guesswork is never invented.
- The update entity's release-notes view shows the manifest release summary (the release commit subject); the full changelog lives at the linked release page (`release_url`).

## Security

- Bearer-token auth on every route; tokens live `0600` on device, rotate with zero downtime, and pair zero-touch via the LAN-local announcement (manual entry remains a fallback). LAN-only by design: no cloud round-trips, no analytics, no external dependencies at runtime beyond the agent's own host.
- The integration is a consumer of one LAN API; least-surprise HTTP with timeouts and retry-with-backoff, failures surfaced as entity states and log entries — never silent zeros.
- Vulnerabilities: [SECURITY.md](SECURITY.md) — private disclosure via GitHub, supported versions, and what to include in a report.

## Contributing

- **Run it on your board** — the device matrix above is only as true as its newest owner; report divergences.
- **The test towers gate everything** — `pytest` (integration), `pytest` (agent), `vitest` + `tsc` + `eslint` (cards), Playwright (browser). Green or it doesn't land.
- **Cost math changes** — the windowed-pairing suite is the contract; hand-computed expected values in comments are the spec.

> [!TIP]  
> See [CONTRIBUTING.md](CONTRIBUTING.md) for the one-command environment (`scripts/dev-env.sh` — a single `.venv` on Home Assistant 2026.12) and the developer stack (`scripts/dev-up.sh`); day-to-day detail in [docs/development.md](docs/development.md).

## License

The Home Assistant integration (`custom_components/jolt/`) is **MIT** — see [LICENSE](LICENSE). The on-device agent (`client/`, `jolt_agent`) is **AGPL-3.0-or-later** — the split is documented in [NOTICE](NOTICE).

### Third-party

| Project | License | Role |
| --- | --- | --- |
| [jetson_stats / jtop](https://github.com/rbonghi/jetson_stats) | AGPL-3.0 | device telemetry source (agent-side) |
| [jetson-ai-lab](https://github.com/NVIDIA-AI-IOT/jetson-ai-lab) | MIT | source of the Orin Nano / AGX Orin / AGX Thor device renders (see [NOTICE](NOTICE)) |
| [heat-governor](https://github.com/agentculture/heat-governor) | Apache-2.0 | the GPU-clock-ceiling approach the agent's `gpu_clock` adapts (see [NOTICE](NOTICE)) |
| [lit](https://github.com/lit/lit) | BSD-3-Clause | web-component runtime bundled into the dashboard card (full notice in the bundle banner + [NOTICE](NOTICE)) |
| [Home Assistant](https://www.home-assistant.io/) | Apache-2.0 | the platform this integrates with |
| NVIDIA Jetson / DGX Spark | — | hardware; names are trademarks of NVIDIA Corporation |

---

<p align="center"><sub>⚡ Jolt — know what a token costs ❤️</sub></p>
