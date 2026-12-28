# Cards configuration

Jolt ships two Lovelace cards: `custom:jolt-device-card` for one board and `custom:jolt-cluster-card` for a DGX Spark cluster. Both are editor-first; the YAML keys below are the same settings as the visual editor.

<table width="100%">
  <tr>
    <td width="33%" valign="top">
      <h4>Minimal Card</h4>
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/cluster-hero-only-none-dark@2x.png">
          <img src="assets/screens/cluster-hero-only-none-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="33%" valign="top">
      <h4>Card with Bar stats</h4>
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/cluster-hero-only-bars-dark@2x.png">
          <img src="assets/screens/cluster-hero-only-bars-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="33%" valign="top">
      <h4>Card with Gauge stats and centered header</h4>
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/cluster-header-center-dark@2x.png">
          <img src="assets/screens/cluster-header-center-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

> [!TIP]
> Integration options such as intervals, scanning, cost, and updates live in [device-configuration.md](device-configuration.md).

## Visual card editor

Both cards open in the standard Home Assistant card dialog. The dialog's YAML toggle edits the same config object the visual form writes. Add a card from the card picker or press the pencil on an existing card; all stored values round-trip, including fields the form does not edit.

### Device card editor

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/editor-device-dark@2x.png">
          <img src="assets/screens/editor-device-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/editor-device-picker-dark@2x.png">
          <img src="assets/screens/editor-device-picker-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

| Editor field | Config key | Behavior |
| --- | --- | --- |
| Jetson device | `device` | Pick a non-cluster integration device. Stores the device-registry id. |
| Name override | `name` | Replaces the resolved device name. |
| Hero style | `stats` | None, Bars, Circles, or Chips. |
| Header variant | `header` | Left or Center. |
| Hero stats shown | `gauges` | Multi-select; chip order is render order. Default: GPU, CPU, Memory, Power, Fan. Optional: GPU temperature, CPU temperature, Prefill tok/s, Decode tok/s. |
| Sections shown | `sections` | Only listed sections render. Choices: Temperature, CPU & GPU clocks, Power, Engines, Fan & Cooling, Inference, Costs, Network, Diagnostics. |
| Section charts | `charts` | Per-section sparkline switch, optional entity override, and range (1 h–7 d). Hidden sub-fields keep their values. |
| Chart density | `chart_density` | Sparkline point budget: Low, Balanced (default), High, or Full. |
| Device image plate | `image_plate` | Rounded accent tile behind the device image. Off by default. |
| Accent color | `accent` | Any CSS color; empty uses the theme accent. |

### Cluster card editor

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/editor-cluster-dark@2x.png">
          <img src="assets/screens/editor-cluster-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/editor-cluster-picker-dark@2x.png">
          <img src="assets/screens/editor-cluster-picker-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
  </tr>
</table>

| Editor field | Config key | Behavior |
| --- | --- | --- |
| Cluster device | `cluster` | Pick a confirmed cluster device. |
| Name override | `name` | Replaces the resolved cluster name. |
| Hero style | `stats` | None, Bars, Circles, or Chips. |
| Header variant | `header` | Left or Center. |
| Hero stats shown | `gauges` | Same gauge keys and default order as the device card, over cluster aggregates. |
| Sections shown | `sections` | Choices: Members, Power, CPU & GPU clocks, Temperature, Fan & Cooling, Inference, Diagnostics. |
| Device image plate | `image_plate` | Same as the device card. |
| Accent color | `accent` | Same as the device card. |

## Manual YAML

Both cards ignore unknown keys: editors preserve them, cards never read them.

### `custom:jolt-device-card`

| Key | Default | Description |
| --- | --- | --- |
| `device` | — | Device-registry id. Empty or unknown shows the configure placeholder. |
| `name` | resolved device name | Display-name override. |
| `accent` | theme accent | Card accent color. |
| `header` | `left` | `left` or `center`. |
| `stats` | `circles` | Hero style: `none`, `bars`, `circles`, or `chips`. |
| `gauges` | `gpu`, `cpu`, `memory`, `power`, `fan` | Hero stats, in render order. Optional keys: `gpu_temp`, `cpu_temp`, `prefill`, `decode`. A listed stat without data stays hidden. |
| `sections` | all sections | Allowlist of sections to render: `temperature`, `clocks`, `power`, `engines`, `fan`, `inference`, `costs`, `network`, `diagnostics`. |
| `charts` | none | Per-section sparkline: `true` for the default sensor at 24 h, an entity id string for an override at 24 h, or `{enabled, entity?, hours?}`. Sections: `temperature`, `clocks`, `power`, `engines`, `fan`, `inference`, `costs`. |
| `chart_density` | `balanced` | Point budget: `low`, `balanced`, `high`, or `full`. `full` keeps every stored point. |
| `image_plate` | `false` | Show the rounded accent plate behind the device image. |

`gauges` also accepts a legacy map of keys to booleans: the default five are visible unless `false`, and the optional four are visible only when `true`. The array form is canonical.

Legacy `variant` (`detailed`→bars, `chip`→chips, `compact`→none), `compact`, and `panels` are still read when `stats`/`sections` are absent. The editor writes the canonical keys.

> [!TIP]  
> With a chart focused, ArrowLeft/ArrowRight step points, Home/End jump to the ends, and Escape clears the readout. Clicking a chart opens the entity's more-info dialog. Charts with fewer than two history points show `no history`.

Minimal:

```yaml
type: custom:jolt-device-card
device: 01J9Q4T7AV3RB8W2 # device-registry id; easiest to pick in the editor
```

Full:

```yaml
type: custom:jolt-device-card
device: 01J9Q4T7AV3RB8W2
name: Lab Thor
accent: "#00b4d8"
header: center
stats: circles
gauges:
  - power
  - gpu
  - cpu
  - memory
  - fan
sections:
  - power
  - clocks
  - temperature
  - inference
  - costs
charts:
  temperature: true
  clocks: { enabled: true, hours: 168 }
  power: true
  engines: true
  fan: sensor.chassis_fan
  inference: true
  costs:
    enabled: true
    hours: 168
image_plate: true
```

### `custom:jolt-cluster-card`

| Key | Default | Description |
| --- | --- | --- |
| `cluster` | — | Device-registry id of the cluster device. |
| `name` | resolved cluster name | Display-name override. |
| `accent` | theme accent | Card accent color. |
| `header` | `left` | `left` or `center`. |
| `stats` | `circles` | Hero style: `none`, `bars`, `circles`, or `chips`. |
| `gauges` | `gpu`, `cpu`, `memory`, `power`, `fan` | Same gauge contract as the device card, over cluster aggregates. Fan shows duty median when available, otherwise RPM median. |
| `sections` | all sections | Allowlist: `members`, `power`, `clocks`, `temperature`, `fan`, `inference`, `diagnostics`. |
| `image_plate` | `false` | Show the rounded accent plate behind the cluster image. |

Legacy `variant`, `compact`, and `panels` maps are still read; `interconnect` maps onto `members`. When both exist, `sections` wins.

The clocks panel shows one GPU clock-limit select per capable member. The temperature and fan panels show cluster medians and member min–max ranges, and stay hidden when no aggregate reports a value. Every row opens its backing entity.

Minimal:

```yaml
type: custom:jolt-cluster-card
cluster: 01JABCDEF0123456
```

Full:

```yaml
type: custom:jolt-cluster-card
cluster: 01JABCDEF0123456
name: Lab cluster
accent: "#19c37d"
header: center
stats: bars
gauges:
  - power
  - memory
sections:
  - members
  - power
  - clocks
  - inference
image_plate: true
```
