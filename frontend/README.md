# jolt-ha-card (frontend)

Lovelace dashboard cards for **Jolt** — per-host NVIDIA Jetson / DGX Spark
monitoring —
one bundle, two cards:

- `jetson-device-card` — per-host dashboard: header (board art, name,
  availability, uptime), hero stats, collapsed data sections, kebab-menu
  controls
- `jetson-cluster-card` — DGX Spark cluster summary: aggregate
  hero stats, `N/TOTAL active` header, degraded banner with click-through to
  the offline member, collapsed member / interconnect sections

Both render purely from Home Assistant entities (`hass.devices` →
`hass.entities`), no custom websocket API. Missing entities collapse their
section — the cards never error. Every displayed value comes from entity
states/attributes at runtime; nothing is hardcoded.

## Layout variants (`variant`) — LEGACY

Density now rides the hero `stats` key (see below); `variant` loads for
back-compat and maps detailed→bars / chip→chips / compact→none, but the
editors no longer emit it.

| variant            | renders                                                                                                  |
| ------------------ | -------------------------------------------------------------------------------------------------------- |
| `chip` *(default)* | compact header — board art, name + status + uptime, mini-stat grid (memory as the reported **percentage**) |
| `detailed`         | header plus metric rows with fill bars (memory keeps the GiB pair; the bar fraction derives from the percent attribute) |
| `compact`          | header only — no hero stats; data sections still render                                                   |

Migration: the legacy names read through — `variant: "tile"` ⇒ `compact`,
`variant: "feature"` ⇒ `detailed`, and the legacy `compact: true` boolean ⇒
`compact` (only while `variant` is unset). Unknown values fall back to `chip`.

## Header

The status row is `● online/offline · uptime <human>` in every variant; the
uptime sensor serves **seconds** (`device_class: duration`) and the card
renders the two largest units (`6d 22h`). The cluster header shows
`N/TOTAL active` from member availability (the `members_online` sensor, with
a member-count fallback).

## Header layout (`header`)

`header: "left" | "center"` — the hero arrangement; **default `left`**
(byte-identical to every config without the key; anything not exactly `center`
normalizes to left). `center` stacks the hero column, centered:

1. device media (the matched render large; line-art fallback) — `data-hero-media`
2. device name — `data-hero-name`
3. the status line (dot · online/offline · uptime) — `data-hero-meta`
4. **chip strip — only when `variant: chip`**: the mini-stat grid renders
   here (centered). `detailed` keeps its bars in the body and adds NOTHING
   here; `compact` has no stats; `circles` drops the strip exactly as in
   left (the ring row renders below, unchanged).

Sections/kebab/circles follow below, unchanged; the kebab stays absolute
top-right. The cluster card centers identically — stacked-unit hero, name,
and its own N/TOTAL line in slot 3 (chip aggregates strip per the same
rule). Hook: `data-header="left|center"` on the root.

## Kebab menu (device card)

The ⋮ button right of the title is the only control surface — the former
bottom button row (and the fan slider) are gone. Entries, in order, grouped
by separators:

1. **Device Page** — navigates to the HA device registry page
2. **Clear Cache** — `button.press` on `drop_cache`
3. **Shutdown / Suspend / Restart** — `button.press` per control entity
4. **About** — the trademarks/licensing popover

Existence-gated: groups without their entities vanish (separators follow).

## Data sections (`sections`)

Collapsed `<details>` sections; the header row carries an icon, the title and
a live **summary**; row labels are the entities' `friendly_name` minus the
device-name prefix (derived — never a hardcoded list). Rendered only while
their entities exist.

**Canonical visibility: `sections: ["temperature", "clocks", …]`**
— the list enumerates the rendered sections; absent ⇒ all visible. The
LEGACY map form `panels: { <key>: false }` still hides keys and loads in the
editor; when both are present `sections` wins. The editor writes the list
only (the map is dropped on any edit). Empty list ⇒ nothing renders — legal.

| card    | keys                                                                                                                                                                                                                       |
| ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| device  | `temperature` (row per `temperature_*` sensor; summary = median) · `clocks` — **"CPU & GPU clocks"**: CPU/GPU frequency sensors + the `jetson_clocks` switch (summary = the CPU clock) · `power` — everything watt-ish: power total, per-rail power, the power-mode dropdown (summary = the mode; no chart slot yet) · `inference` (per-server tok/s + economics chips; hidden until the device exposes inference entities)
 · `costs` — device-level token economics: local/cloud rates, saved
 rate + total, spent, energy kWh; the per-model savings ledger when
 `token_savings_total` carries `per_model` (saved-desc, 12-row cap).
 Charts sparkline the TOTALS; opt-in like every section. Cluster devices
 carry no cost entities — the section is absent there. · `network` (hostname, IP, `ConnectX-7` cluster-membership row) · `diagnostics` (system / Jetpack / L4T) |
| cluster | `members` (per-member state rows) · `interconnect`                                                                                                                                                                          |

Controls render disabled while the device is offline (stats stay, controls
lose — the availability rule).

### Inference

Rendered only when at least one `…_llm_<kind>_<port>_tokens_per_second`
sensor resolves for the device — the server list comes from the agent's
services scan, never a hardcoded enum.

**Rows** — one per server (`<kind>·<port>`, glyph by kind). The primary
value is the DECODE rate — the sensor's `completion_tps` attribute when
it is a finite number **greater than zero** — otherwise it falls back to
the total-throughput state (display-only; py's state stays the total).
The per-model split and lifetime counters live in the entity attributes;
the card never renders a second tok/s. A live row leads with the top
model by `tok_s` when model rates ride the attributes
(`<top model> · <rate> tok/s`), else the bare rate (`<rate> tok/s`). The
secondary line is model identity only: live rows with more than one
served model render the count alone (`<count> models` — no `top:`
suffix). The state dot is REACHABILITY (the `llm_<kind>_<port>`
binary), not the throughput reading.

The row set is entity-driven: a server with no tps sensor (post-sweep,
litellm is metadata-only — its retired `llm_litellm_<port>_tokens_per_second`
and legacy port-less `llm_litellm_tokens_per_second` are swept) has no
row, and the section renders from the remaining engines; the
reachability binary and model count keep the status line honest.
Reachability binaries and model-count sensors prefer the ported suffix
and fall back to legacy port-less ids (`llm_<kind>`, `llm_<kind>_models`)
by kind; when no count sensor exists, the count is read from the
`models` attribute map. Lifetime counters (`prompt`/`completion`/`cached`,
`total = prompt + completion`, `cached <= prompt`) ride the entity
attributes only — the card renders no lifetime tail and no
`data-lifetime` hook.
Per-model savings (`token_savings_total` `per_model` attrs) render in the
Costs section's model ledger (saved-desc, 12-row cap).

**Without throughput** the row carries one honest status — the served
model count when known (`17 models`), `auth required` when the probe
reports auth and the count is unknown, else `no data` — plus a muted
`· priced` mark when pricing data rides the attributes. Never a doubled
placeholder.

**Economics footer** — compact chips (icon · label · value) in a wrapping
row; each carries `data-chip="<joules|local|cloud|saved>"`:

| chip    | sensor                 | value precision |
| ------- | ---------------------- | --------------- |
| `J/t`   | `_joules_per_token`    | 3 dp            |
| `local` | `_token_cost_local`    | 3 dp            |
| `cloud` | `_token_cost_cloud`    | 3 dp            |
| `saved` | `_token_savings_total` | 2 dp            |

The legacy suffix (`_token_cost_owned`) resolves too — local preferred,
legacy fallback; the chip label and
`data-chip` are `local`.

Values arrive py-converted; the currency symbol binds dynamically —
`hass.config.currency` first, the sensor's `unit_of_measurement` as
fallback — never a literal. `_energy`, `_token_savings_rate` and
`_token_spend_total` resolve too (contract complete) but render nothing.

Collapse state rides the shared `jetson-card:<device_id>:inference`
persistence key; the section is absent entirely —
not empty — while no entities exist, which is the normal case until the
integration creates them.

## Hero style (`stats`) — the density source

`stats: "none" | "bars" | "circles" | "chips"` — ONE knob for the hero AND
the density (the former Header Details/`variant` field is gone from the
editors):

| `stats`   | hero                                                          | density (class/`data-variant`) |
| --------- | ------------------------------------------------------------- | ------------------------------ |
| `none`    | no stats anywhere                                             | `compact`                      |
| `bars`    | detailed metric rows in the body                              | `detailed`                     |
| `circles` | ring row below the hero                                    | `detailed`                     |
| `chips`   | 2×2 mini-strip in the head — ONE ROW when `header: center`      | `chip`                         |

**Legacy:** `variant`/`compact` still LOAD (detailed→bars, chip→chips,
compact→none) and `data-variant` renders the derived density — but the
editors never write `variant`; `stats` + `header` are the canonical pair.
`bars`+`left` is the byte-identical default rendering; the
circles→detailed auto-switch is retired with the field.

## Hero keys (`gauges`)

`cpu` · `gpu` · `memory` · `power` — visibility of the header mini-stats
(`chip`) and the detailed metric rows; all on by default. The map remains
the stored shape (`{ cpu: true, gpu: false, … }`); the editor edits
it through ONE multi-select (selection ⇒ keys true, unselected ⇒ false);
unknown extra keys survive the round-trip. An all-false map hides the hero
stats entirely — legal. The cluster card feeds the keys from the
cluster aggregate entities.

## Hero style history

`stats: "bars" | "circles"` — the hero-stat rendering. `bars` (default;
legacy configs) keeps the metric bars / mini-stat grid; `circles` renders
one unwrapping row of ring gauges (64-unit viewBox, 12-o'clock start,
rounded-cap `stroke-dasharray` arc over a 12 % track, value centered, label
below — the ha-homelab-server-card idiom, token-bridged). Circles replace
the bars in `detailed` and the mini-grid in `chip` (memory stays the
reported percentage); the fill animation only runs when
`prefers-reduced-motion` allows. Hook: `data-stats-style` on the root.

## Section charts (`charts`)

Optional sparkline at the top of a section's expanded content (edge-to-edge,
~56 px, gradient fill, hand-rolled SVG — no chart lib).

**Canonical value: an object**

```yaml
charts:
  temperature:
    enabled: true
    # entity: sensor.<device>_temperature_cpu   # optional override
    hours: 24   # 1 | 6 | 24 | 72 (=3d) | 168 (=7d)
```

- `enabled: false`/absent key ⇒ no chart — today's look is the default.
- `entity` omitted ⇒ the section default (**temperature → the
  `temperature_tj` zone, else the first zone; clocks → `power_total`;
  fan → `fan_speed`** — resolved through the role suffixes at runtime); a
  string override must belong to the configured device, else default +
  a once-only console warn.
- `hours` windows the history fetch (any positive number passes; the editor
  offers the five stops).

**Accepted legacy shapes (normalized on read, never written):** `true`
(default sensor, 24 h) and `"sensor.<id>"` (override, 24 h) — the
legacy boolean/string forms.

Editor layout: per section the switch, the device- AND section-filtered
entity picker (candidates derived from state `device_class`/units —
temperature ⇒ `device_class: temperature` or °C/°F; clocks ⇒ power /
voltage / frequency classes or W/kW/mW·Hz/V families; fan ⇒ `fan` domain or
RPM/% sensors), and the range dropdown, each a FULL-WIDTH row stacked
vertically. Data comes from `hass.callApi("GET", history/period/
<now-hours>?filter_entity_id=…&minimal_response&no_attributes)`, fetched on
render and throttled to one request per entity+window per 5 minutes
(cache keyed `entity|hours` — a range edit refetches); recorder hiccups and
<2-point series render an honest "no history". Hook:
`data-section-chart="<section>"`.

## Device images

`frontend/src/assets/devices/` carries user-supplied isometric renders
(`agx_thor` · `agx_orin` · `orin_nano` · `dgx_spark`). The build serves them
from `assets/devices/optimized/` — ≤256px on the long edge, 64-color
palleted PNGs (~6–10 KB each, ~31 KB total), inlined as data URIs
(vite `?inline`) so the bundle stays single-file. The device hero matches
the registry name/model/user title against the asset keys by slug
contains-match (more-specific families first — `agx_thor` before the
generic AGX rule); unmatched models (e.g. Orin NX) keep the line-art
silhouette. The cluster hero stacks the Spark render once per member
(capped at four layers, down-right offset + opacity cascade); with no
members it falls back to the cluster line-art. Images are transparent —
no background is painted, so dark and light themes work unchanged.

## Shared options

`name` — display-name override · `accent` — value for the `--jetson-accent`
theme variable (colors otherwise bridge Home Assistant theme vars, dark and
light).

## Entity click-through (`hass-more-info`)

Every **direct entity-backed** value rendered in both cards — hero gauges,
header status/uptime, data rows, entity-backed panel summaries, and section
charts — is clickable and opens the native Home Assistant more-info view.
Activating one dispatches a `hass-more-info` `CustomEvent` on the card
element with `detail: { entityId }`, `bubbles: true`, and `composed: true`.
The shared handler lives on the card base; entity-less rows and synthetic
aggregate/count summaries stay inert and never dispatch an undefined entity
id.

- **Device card:** hero gauges open their backing CPU / GPU / memory / power
  / fan entities (fan reads `fan_speed` when present, else the native `fan`
  entity); header status opens `agent_connected` and uptime opens `uptime`;
  temperature rows open each zone; clocks rows open the CPU governor / GPU
  frequency / `jetson_clocks` switch / `gpu_clock` limit select; power rows
  open total, each rail, and the power-mode select; fan rows open the entity
  that supplied the percentage / RPM, native Spark fan rows open their own
  fan entity, and the preset row opens the primary fan entity; inference
  server rows open their tokens-per-second sensor and footer chips open
  `joules_per_token` / `token_cost_local` / `token_cost_cloud` /
  `token_savings_total` only while those entities exist; cost rows open their
  respective economics entities and per-model ledger rows open
  `token_savings_total` (they are attribute-backed by its `per_model`
  attribute, disclosed in the row tooltip/accessible name); network
  hostname/IP rows open `board_hostname` / `board_ip` (the synthetic
  `ConnectX-7` row is not entity-backed); diagnostics rows open system /
  Jetpack / L4T / throttle, each `oc events` segment opens its own OC
  counter entity, and engine/codec rows open each engine/codec entity.
- **Device panel summaries:** entity-backed summaries use `data-entity-id`
  and open their backing entity without toggling the panel: Costs →
  `token_savings_total`, Clocks → `cpu_governor` (or `gpu_frequency` when
  that is the displayed fallback), Power → `power_mode`, Fan → the preset
  `fan` entity or the entity that supplied the duty percentage, Network →
  `board_hostname`, Diagnostics → `board_jetpack`, Engines → the encoder
  utilization entity when its percentage is shown. Synthetic summaries have
  no single backing entity and remain inert: the **temperature median**, the
  **inference server count**, the **Engines `N engines` fallback** (no
  encoder percentage), and any summary showing `—` without the backing
  entity. The CPU-frequency row is labelled `CPU freq (governor)` with a
  tooltip/accessible name stating that its underlying entity is the CPU
  governor sensor.
- **Cluster card:** hero aggregate gauges open their cluster entity (power
  follows the displayed `power` or `gpu_power` fallback); header status opens
  `members_online`; the degraded banner and member rows keep their existing
  offline/member click-through anchors (member rows open the member's
  details anchor; the fabric link sub-line is separate read-only context);
  power rows open the displayed total, `gpu_power`, and `cpu_power`; clocks
  member rows open that member's `gpu_clock` select entity via the row label;
  inference rows open each member server's tokens-per-second sensor;
  diagnostics data-rate rows open `members_data_rate` (aggregate-backed by
  its per-member attributes, disclosed in each row's tooltip/accessible
  name).
- **Cluster panel summaries:** Power opens the displayed aggregate
  (`total_power` or the `gpu_power` fallback) and Diagnostics opens
  `members_data_rate`, without toggling the panel. Synthetic summaries stay
  inert: the **members count** (`N devices`), the **clocks capped count**
  (`N capped` / `—`), and the **inference server count**. If no aggregate
  power entity exists the Power panel collapses rather than rendering an
  inert `Total power —` row.
- **Section charts:** when a chart is enabled and `resolveChart` resolves an
  entity, the sparkline is a `type="button"` activation with `data-entity-id`
  that opens that entity's more-info; the honest-empty `no history` state
  shares the same target. No chart renders when resolution returns no
  entity.
- **Controls:** rows containing `<select>` or a switch/checkbox are not
  wrapped in a button — the label is its own activation button while the
  control keeps its click/change service behavior and keyboard access, and
  operating the control never also opens more-info. Activation buttons carry
  distinct accessible names from their adjacent controls
  (`aria-label="Open details for <label>"`, `Open GPU clock limit details`,
  `Open fan details`, etc.). Rows without controls (and hero stat cells) use
  native `<button type="button">` activations with button-reset styling;
  focus rings are preserved, and activation controls opt out of text
  selection. Status/banner live regions (`role="status"`) contain only
  non-focusable text, with activation buttons as adjacent siblings so live
  announcements are not polluted by controls.

## Stable DOM hooks

Every render exposes stable selectors for tests and tooling:

- `data-variant="<compact|chip|detailed>"` — on the `ha-card` root
- `data-stat="<key>"` — each hero stat (mini-stat / metric row)
- `data-panel="<key>"` — each collapsible panel
- `data-entity-id="<entity_id>"` — every clickable entity-backed surface
- `data-server="<kind>:<port>"` — each inference row; `data-inference-footer` — the rollup strip

## Editors & the `config-changed` contract

Both cards register visual editors (`jetson-device-card-editor`,
`jetson-cluster-card-editor`). The device editor's device field is the
native **device selector** (`ha-selector-device`, frontend 20250109.2)
filtered to the integration — one option per Jetson device/cluster hub, and
the picked value IS the device id the card binds. The cluster editor keeps
the entity picker projected onto the cluster device. The variant field is a
**dropdown** (`mode: "dropdown"`) in both.

Device editor: the name override owns a fullwidth row; Header
Details (ex-"Variant") + Hero Style share a 2-col row; Header Variant
(`header`) has its own row; selecting **Circles** writes `variant:
detailed` once (later manual edits win); labels — "Bars" not "Bars
(legacy)".

Device editor: hero stats and sections are native **multi-selects**
(`ha-selector-select` `multiple` — probed on 20250109.2: checkbox-list
render, array `value`); chart rows stack vertically (switch / filtered
entity picker / range dropdown, full-width). The editor always EMITS the
canonical shapes (`sections` list, chart objects) and normalizes legacy
shapes on load; see the sections above.

Editors dispatch `config-changed` with `detail: { config }` — the payload
shape Home Assistant's shell consumes (`event.detail.config`); the cards'
own listeners read the same field.

## Dev

```sh
npm install
npm run build      # → dist/jolt-ha-card.js (single ES-module bundle, lit included)
npm run gzip       # gzip size of the bundle (budget: ≤ 300 KB — actual ~19 KB)
npm test           # vitest + happy-dom render snapshots + action dispatch
npm run typecheck  # tsc --noEmit (strict)
npm run lint       # eslint (flat config, typescript-eslint recommended)
```

## Install & packaging

The built bundle is a single ES module — it registers both cards (and both
editors) in one file. The repository is listed on the Home Assistant
Marketplace as **one integration** (`hacs.json` at the repo root).

`npm run build` writes `dist/jolt-ha-card.js` and syncs the same file into
`custom_components/jolt/www/jolt-ha-card.js` (the committed copy that ships
inside the integration folder). The integration serves it at
`/jolt/jolt-ha-card.js` and loads it for every configured entry via
`add_extra_js_url` (bring-your-own-frontend), so users do **not** add a
Lovelace resource or install a separate plugin.

- **Version lockstep**: the card bundle ships with the integration release
  (same version tag), served with the manifest version in its URL query;
  the Marketplace install replaces the whole integration folder on update.
- The cluster card needs integration ≥ 0.1.0 (cluster entities:
  `cluster-<uuid>-<suffix>` aggregates + `via_device` member links).

## Screenshots

Placeholder — real dashboard screenshots land from dev-hardware runs
(two Jetson devices + one confirmed Spark cluster). No mocked renders ship
with the bundle.

## Notes

- Board artwork: own MIT line-art silhouettes (no NVIDIA assets); NVIDIA®
  Jetson™ / DGX™ marks appear as text with their trademark symbols (about
  popover + this README carry the boilerplate).
- Cluster resolution keys on the stable `cluster-<uuid>-<suffix>` unique ids
  (survives cluster-device renames); member rows come from the members'
  `via_device_id` links.
- Tests cover the state matrix (online/offline/partial/missing-entities/
  degraded/variant-migration), the kebab contract, the section controls
  (`switch.turn_on|off`, `select.select_option`, `fan.set_preset_mode`,
  `button.press`) and the full entity click-through `hass-more-info` contract
  across both cards, including entity-backed panel summaries (without panel
  toggling), clickable section charts, controls that must not double-fire
  more-info, distinct activation/control accessible names, live-region
  structure, and entity-less/synthetic inert no-ops.
