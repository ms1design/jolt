# Device configuration

Jolt uses one Home Assistant config entry per Jetson or DGX Spark host. Connection details live in the entry data; tuning lives in each entry's **Configure** → **Options** dialog. The defaults are already the recommended operating setup, so most installations never need to open Options.

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <img src="assets/screens/ui-flow-config-dark@2x.png" alt="Jolt" width="100%">
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <img src="assets/screens/ui-device-page-dark@2x.png" alt="Jolt" width="100%">
      </p>
    </td>
  </tr>
</table>

## Connection settings

| Setting | Notes |
| --- | --- |
| Host / Port | Device address and agent port (default **8720**). Set by manual setup, discovery, reconfigure, or automatic mDNS address updates. |
| Token | Agent bearer token from the installer. Set by setup, re-authentication, or passed to discovery. |
| Device ID | Stable device identity and entry `unique_id`. The entry title is `<device name> <ID8>`. |

- **Add / discover** — mDNS discovery (`_jolt._tcp`) shows a confirmation modal with the discovered device, host, and port prefilled; when the announcement carries a token it is prefilled too, otherwise paste the agent token. An entry is created only after you confirm. Manual add asks for all three fields.
- **Reconfigure** — changes host, port, and optionally token in place. The agent at the new address must be the same device; a different device must be added separately.
- **mDNS move** — if a configured device announces a new address and answers with the stored token and same device ID, its host and port update automatically.
- **Token rotation** — `jolt-agent token --rotate` keeps the old token valid for 10 minutes, giving Home Assistant time to re-authenticate. After that, a rejected token opens a token-only re-authentication dialog.

## Options

**Telemetry, Controls, Inference services, Agent updates, and Cluster** open expanded; **Advanced** starts collapsed. Out-of-range values are rejected by the form and stored values are clamped to the same bounds.

### Telemetry

| Option | Default | Purpose |
| --- | --- | --- |
| `telemetry_sections` | All except `engines` | Limit which agent sections feed sensors. Choices: `stats`, `cpu`, `gpu`, `memory`, `temperature`, `power`, `fan`, `health`, `engines`, `disk`, `board`. An empty selection falls back to the default set. Entries that never saved this option keep requesting the full canonical set (including `engines`) until the options form is saved. |

High-cardinality detail entities — per-core CPU utilization (`cpu_core_*`), power rails (`power_*` except `power_total`), codec blocks (`codec_*`), and engine loads (`engine_*_load`) — are disabled by default to keep recorder writes light. Onboard total power (`power_total`, module/GPU rails — not wall power), CPU/GPU utilization and frequencies, temperatures, fan, memory, and token economics stay enabled. Enable any detail entity from the device page (**Settings → Devices & services → Jolt → Entities**, filter *disabled*) when you want per-core, per-rail, codec, or engine rows; the dashboard cards degrade cleanly when they are absent.

**Upgrading from an entry created before the opt-in change:** the one-time entry v2 migration disables previously enabled detail rows (`cpu_core_*`, power rails, `codec_*`, `engine_*_load`) so recorder writes stop immediately; `power_total` and the aggregates stay enabled, and a row you disabled yourself keeps its user-disabled flag. Re-enable any row you want from the Entities list above. A stored `stream_interval` below the 1 s floor (for example an old `0.5 s` opt-in) is clamped to `1 s`; the default is `2 s`.

### Controls

| Option | Default | Purpose |
| --- | --- | --- |
| `controls_enable` | `true` | Master switch for control entities (device controls and cluster power actions). The agent still gates each control by board capabilities. |

Per-control overrides live under **Disabled controls** in Advanced.

### Inference services

| Option | Default | Purpose |
| --- | --- | --- |
| `services_scan_enabled` | `true` | Scan the device for local inference servers. Turning this off also disables the pricing poll and service entities. |
| `services_scan_interval` | `60` s (30–600) | How often inference servers are scanned. |
| `metrics_interval` | `5` s (1–60) | Token-counter scrape cadence. Drives live tokens/s, J/token, and real-time cost rates. Lower to 1 s for faster live rates. |
| `services_extra_ports` | empty | Extra loopback ports to probe, comma-separated (for example `6001, 9000`). |
| `litellm_source` | Global | Use one shared LiteLLM proxy setting for all devices, or this device's own settings. |
| `litellm_host` | shared value; empty = this device | Proxy host in Global mode. Form-only setting that updates the shared value. |
| `litellm_port` | empty; detected automatically | Proxy port when it is not found on a default scan port. |
| `litellm_admin_key` | empty | LiteLLM admin/master key for `/v1/model/info`. Without it, cloud and savings sensors stay unavailable. |
| `cost_tracking_enabled` | `true` | Master switch for cost, savings, and spend sensors. Energy, J/token, and tokens/s keep working when off. |
| `fx_entity` | empty | Optional sensor whose state is the USD → display-currency rate. Takes priority over the ECB feed and manual rate. |
| `fx_rate` | empty | Manual USD → display-currency rate used when no FX entity answers and the ECB feed is unreachable. |
| `external_energy_entity` | empty | Optional external energy meter (sensor with device class `energy`, e.g. a smart socket) reporting the device's total wall usage. When set, the device exposes `external_energy` (meter total kWh) and `total_energy_cost` (full cost including idle at the tariff, using the meter). Token-marginal `token_spend_total` / `token_cost_local` stay based on the onboard `power_total` integral. |

**Pricing and currency** come from Home Assistant's **Energy panel** (Settings → Energy). With cost tracking on and no energy price configured, a repair issue asks you to add one. LiteLLM prices are in USD and convert to the display currency in this order: `fx_entity` → ECB daily rate → manual `fx_rate`.

**Energy scope.** `power_total` and the `energy` sensor integrate the onboard module/GPU power reading — not wall power. The `energy` sensor carries raw `inference_kwh` / `idle_kwh` live attributes (unrecorded — not kept in recorder history — and independent of cost tracking); `total_energy_cost` is the optional full-cost-including-idle view. On upgrade from a pre-split restore, the historical backlog has no split keys and is classified as idle while the split accrues forward. To record total wall usage, point `external_energy_entity` at an external energy meter.

The integration pushes scan, metrics, and LiteLLM connection settings to the agent automatically and re-sends them after reconnects or agent restarts. The agent stores them locally and falls back to its own defaults if it does not support the options route.

### Agent updates

| Option | Default | Purpose |
| --- | --- | --- |
| `update_channel` | `stable` | `stable` follows final releases; `beta` also accepts prereleases. |
| `update_check_interval` | `21600` s (6 h; 300–604800) | How often to check the release manifest. |
| `update_manifest_url` | built-in GitHub manifest | Put your own http(s) manifest URL here for a private deployment. |
| `auto_update` | `false` | Install newer agent releases automatically. |
| `maintenance_window` | empty (anytime) | `HH:MM-HH:MM` window for auto-updates; may wrap past midnight. An invalid window pauses auto-update. |

The update entity is always available and reports the installed and latest versions for the selected channel.

### Cluster

| Option | Default | Purpose |
| --- | --- | --- |
| `cluster_group` | empty | UUID of the confirmed cluster this device belongs to. Clear it to leave the cluster. |
| `cluster_confirm` | action | Confirm grouping with an eligible peer. This action writes the same UUID to both entries and is never stored. |

A device can join a cluster only when an eligible peer exists in both directions or shares a fabric subnet. Once grouped, the members create a cluster device with aggregate sensors. Clearing the group or using **Force solo** removes the members from the group without deleting any entries.

### Advanced (collapsed)

| Option | Default | Purpose |
| --- | --- | --- |
| `mode` | `sse` | Live telemetry stream. `poll` reads status snapshots instead. |
| `interval` | `5` s (2–3600) | Poll cadence in `poll` mode. |
| `stream_interval` | `2` s (1–60) | Stream cadence in `sse` mode. |
| `timeout_connect` / `timeout_response` | `5` s / `10` s (1–60) | Agent HTTP connection timeout and full-response timeout. Applied to agent requests, LiteLLM pricing requests, and the SSE connect timeout after reload. |
| `log_level` | `info` | Verbosity of the `custom_components.jolt` logger (`debug`, `info`, `warning`, `error`, `critical`). With multiple loaded entries the most verbose configured level wins; when no entry configures it, Home Assistant's own logger configuration is left untouched. |
| `controls_disabled` | empty | Hide selected control families: `power`, `drop_caches`, `nvpmodel`, `jetson_clocks`, `fan`, `suspend`, `gpu_clock`, `gpu_scaling_3d`. Applies to device controls and cluster power actions. |
| `cluster_force_solo` | action | Leave the current cluster on every member. |

## Applying changes

Saving Options reloads the entry. Transport, scan, pricing, update, cluster, and telemetry-section changes take effect immediately. Existing cluster entries and registry history survive reloads.

## Defaults work out of the box

Once host, port, and token are set, every option can remain untouched: live SSE telemetry at 2 s, all sections except `engines`, capability-gated controls, inference scanning every 60 s, metrics every 5 s, energy-panel pricing with cost tracking on, stable manual updates, and solo-device mode until you confirm a cluster peer.
