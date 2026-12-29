/**
 * Registration names + the entity-suffix map of the Jetson integration.
 *
 * The suffixes mirror `custom_components/jetson` exactly: every entity's
 * `unique_id` is `<device_id>-<suffix>` (entity.py). The card resolves each
 * role from that unique_id suffix — immutable and never deduped (HA appends
 * `_{n}` to entity_ids only), so same-name hosts and renames cannot unbind
 * a role. Entities-only data, no custom websocket API.
 */

/** Custom-element tag of the card. */
export const CARD_TAG = "jolt-device-card";
/** Custom-element tag of the visual editor. */
export const EDITOR_TAG = "jolt-device-card-editor";
/**
 * Lovelace card type of the device card (lovelace config + `setConfig`).
 * The `window.customCards` descriptor registers the BARE tag (`CARD_TAG`)
 * instead — the picker prepends `custom:` itself (see types.ts).
 */
export const CARD_TYPE = "custom:jolt-device-card";

/** Custom-element tag of the cluster card. */
export const CLUSTER_CARD_TAG = "jolt-cluster-card";
/** Custom-element tag of the cluster card's visual editor. */
export const CLUSTER_EDITOR_TAG = "jolt-cluster-card-editor";
/**
 * Lovelace card type of the cluster card (config + `setConfig`); the
 * `window.customCards` descriptor registers the bare `CLUSTER_CARD_TAG`.
 */
export const CLUSTER_CARD_TYPE = "custom:jolt-cluster-card";

/** Gauge keys of the cluster card (aggregates) — full option set; the
 * default hero displays `DEFAULT_GAUGE_KEYS` only. */
export const CLUSTER_GAUGE_KEYS = [
  "cpu",
  "gpu",
  "memory",
  "power",
  "fan",
  "gpu_temp",
  "cpu_temp",
  "prefill",
  "decode",
] as const;

/**
 * Card density variants — the HA-PC-control-card ladder (`compact` = hero
 * only, `chip` = hero + stat chips, `detailed` = hero + metric bars).
 * `chip` is the default; legacy `tile`/`feature` values and the
 * `compact: true` boolean read as `compact` (see `resolveVariant`).
 */
export const VARIANT_KEYS = ["compact", "chip", "detailed"] as const;
export type CardVariant = (typeof VARIANT_KEYS)[number];
export const DEFAULT_VARIANT: CardVariant = "chip";

/** Collapsible data sections of the device card (rendered when data exists). */
export const DEVICE_PANEL_KEYS = [
  "temperature",
  "clocks",
  // The watt-ish half of the former clocks&power panel — `clocks` keeps
  // the clock semantics; old explicit section lists keep
  // working, power simply stays hidden until added (no migration).
  "power",
  // Engine load + codec blocks (media silicon) — exists only where the
  // entry serves the `engines` section / health codec; old explicit
  // `sections` lists keep working, engines stays hidden until added.
  "engines",
  "fan",
  "inference",
  // Device-level token economics (frontend-only — every entity exists)
  "costs",
  "network",
  "diagnostics",
] as const;

/** Collapsible data panels of the cluster card. */
// The cluster mirrors the device chrome — aggregate power W renders
// under `power`, per-member GPU clock limits under `clocks`, aggregate
// temperatures under `temperature` and fan aggregates under `fan`,
// existence-gated like every panel. Members & interconnect merged (CR3):
// ONE `members` panel — the roster with per-member link detail as the row
// sub-line. The legacy `interconnect` key keeps working through the
// panel's visibility check (old sections/panels configs), it is just no
// longer a distinct surface nor an editor option.
export const CLUSTER_PANEL_KEYS = [
  "members",
  "power",
  "clocks",
  "temperature",
  "fan",
  "inference",
  "diagnostics",
] as const;

/**
 * Unique-id prefix of the cluster-device entities (cluster.py `ClusterEntity`:
 * `cluster-<uuid>-<suffix>`). The uuid is a canonical 36-char uuid4, so the
 * suffix is at a fixed offset — resolution never depends on names (stable
 * across cluster-device renames, unlike entity_id tails).
 */
export const CLUSTER_UNIQUE_PREFIX = "cluster-";
export const CLUSTER_UUID_LENGTH = 36;

/**
 * Cluster-entity suffix map (cluster.py §4 aggregate table): sensors
 * cpu/gpu/mem/power/members_online/interconnect + the degraded binary.
 */
export const CLUSTER_SUFFIX = {
  cpu: "cpu_utilization",
  gpu: "gpu_utilization",
  memoryUsed: "memory_used",
  /** Hero-grade number: the members' summed onboard module/GPU draw. */
  powerTotal: "total_power",
  /** GPU-rail sum — jetson-only (spark serves no rails). */
  power: "gpu_power",
  powerCpu: "cpu_power",
  /** Cluster member temperature aggregates. */
  gpuTemperature: "gpu_temperature",
  cpuTemperature: "cpu_temperature",
  maxTemperature: "max_temperature",
  /** Cluster fan aggregates (median RPM / duty %). */
  fanRpm: "fan_rpm",
  fanPercent: "fan_percent",
  membersOnline: "members_online",
  interconnect: "interconnect",
  /** Fabric-speed aggregate (agent >= link detail). */
  interconnectSpeed: "interconnect_speed",
  /** Per-member fabric rate, GiB/s -- the Diagnostics panel (data-gated). */
  membersDataRate: "members_data_rate",
  degraded: "degraded",
} as const;

/**
 * Hero style (absorbs the variant density) — `none` (no stats
 * anywhere), `bars` (detailed body rows), `circles` (ring gauges), `chips`
 * (the compact-style strip). The legacy `variant` maps onto it: detailed→
 * bars, chip→chips, compact→none.
 */
export const HERO_STATS_KEYS = [
  "none",
  "bars",
  "circles",
  "chips",
] as const;
export type HeroStatsStyle = (typeof HERO_STATS_KEYS)[number];
export const DEFAULT_HERO_STATS: HeroStatsStyle = "chips";

/**
 * Legacy power-bar ceilings — the fraction denominator when the board's
 * `max_power_w` envelope attr (per-power-mode budget or module TDP;
 * emitted by the integration on `power_total`) is absent/invalid. The
 * envelope replaces these per render; the bar pins at full beyond it
 * either way. One place, never guessed.
 */
export const DEVICE_POWER_BAR_W = 60;
export const CLUSTER_POWER_BAR_W = 240;

/**
 * Temperature-bar ceiling fallback when no thermal limit attribute is
 * reported (`max_temp_c` / `crit_temp_c` on the temperature entities or
 * cluster aggregate). Per-device limits replace it; the bar pins at full.
 */
export const DEVICE_TEMP_BAR_C = 100;

/** Display-only EMA weight for the CPU % readout — 0.35 settles
 * <2 s behind the default 2 s stream (1 s floor) while flattening the jtop
 * sawtooth. Not a config: the card is a monitor, the smooth must not drift
 * per user. */
export const CPU_EMA_ALPHA = 0.35;

/** Sections eligible for a history sparkline; the costs chart sparks the
 * TOTALS (savings/spend) — never the per-token rates. Opt-in like every
 * section (documented in the README). */
export const CHART_SECTION_KEYS = [
  "temperature",
  "clocks",
  "power",
  "engines",
  "fan",
  "inference",
  "costs",
] as const;
export type ChartSectionKey = (typeof CHART_SECTION_KEYS)[number];

/** Per-section chart config value: on (default sensor) / entity override. */
export interface ChartsConfig {
  temperature: boolean | string;
  clocks: boolean | string;
  power: boolean | string;
  engines: boolean | string;
  fan: boolean | string;
  inference: boolean | string;
  costs: boolean | string;
}

/** Hero-stat keys (full option set; editor toggles them). The default
 * hero shows `DEFAULT_GAUGE_KEYS` only — the remaining four are opt-in.
 * The temperature display is panel-gated (`panels.temperature`), not a
 * hero stat — see `DEVICE_PANEL_KEYS`. `fan` reads the fan_speed sensor's
 * duty when present, else the native fan entity's `percentage` attr (the
 * read-only DGX Spark fan entities carry `percentage` + `rpm`). */
export const GAUGE_KEYS = [
  "cpu",
  "gpu",
  "memory",
  "power",
  "fan",
  "gpu_temp",
  "cpu_temp",
  "prefill",
  "decode",
] as const;
export type GaugeKey = (typeof GAUGE_KEYS)[number];

/** Default hero stats in render order for both cards: GPU, CPU, MEMORY,
 * PWR, FAN. The extra temperature/phase gauges stay opt-in. */
export const DEFAULT_GAUGE_KEYS = [
  "gpu",
  "cpu",
  "memory",
  "power",
  "fan",
] as const;

/**
 * Entity-suffix map mirroring the integration's unique_id suffixes.
 *
 * Exact keys are matched against the entity's unique_id suffix
 * (`<device_id>-cpu_utilization`); the remaining keys are family prefixes
 * (`temperature_…`, `fan_…`, `llm_…`) matched at the suffix start.
 */
export const ENTITY_SUFFIX = {
  // sensors (sensor.py)
  cpu: "cpu_utilization",
  cpuFrequency: "cpu_frequency",
  cpuGovernor: "cpu_governor",
  gpu: "gpu_utilization",
  gpuFrequency: "gpu_frequency",
  memoryUsed: "memory_used",
  powerTotal: "power_total",
  powerRailFamily: "power_",
  temperatureFamily: "temperature_",
  temperatureTj: "temperature_tj",
  /** Per-device temperature role suffixes (Spark/jtop zone names). */
  temperatureGpu: "temperature_gpu",
  temperatureGpuFallback: "temperature_tgpu",
  temperatureCpu: "temperature_cpu",
  temperatureCpuFallback: "temperature_tsoc",
  uptime: "uptime",
  fanSpeedFamily: "fan_speed",
  // inference: per-server tps family `llm_<kind>_<port>_tokens_per_second`
  // + the device-level rollups
  llmFamily: "llm_",
  energy: "energy",
  externalEnergy: "external_energy",
  totalEnergyCost: "total_energy_cost",
  joulesPerToken: "joules_per_token",
  tokenCostLocal: "token_cost_local",
  // Legacy cost-entity name — the resolver prefers `token_cost_local`
  // and falls back to this suffix.
  tokenCostOwnedLegacy: "token_cost_owned",
  tokenCostCloud: "token_cost_cloud",
  tokenSavingsRate: "token_savings_rate",
  tokenSavingsTotal: "token_savings_total",
  tokenSpendTotal: "token_spend_total",
  // board diagnostics (sensor.py `board_<field>` — the jtop board section)
  boardHostname: "board_hostname",
  boardIp: "board_ip",
  boardSystem: "board_system",
  boardJetpack: "board_jetpack",
  boardL4t: "board_l4t",
  // fan control (fan.py): `fan` or `fan_<controller>`
  fanFamily: "fan_",
  fanSingle: "fan",
  // health (sensor.py/binary_sensor.py `health` section — hwmon probes):
  // oc_<counter>_events, codec_<block>_utilization, throttle flag
  ocCounterFamily: "oc_",
  ocCounterTail: "_events",
  codecFamily: "codec_",
  codecTail: "_utilization",
  throttleActive: "throttle_active",
  // engines (sensor.py `engines` section): engine_<name>_load
  engineFamily: "engine_",
  engineTail: "_load",
  // select (select.py)
  powerMode: "power_mode",
  gpuClock: "gpu_clock",
  // switch (switch.py)
  jetsonClocksSwitch: "jetson_clocks_switch",
  // buttons (button.py)
  dropCache: "drop_cache",
  restart: "restart",
  shutdown: "shutdown",
  suspend: "suspend",
  // binary sensors (binary_sensor.py)
  agentConnected: "agent_connected",
} as const;

/** The integration's entity-registry platform id. */
export const PLATFORM = "jolt";

/** Long model lists / titles truncate here (graceful degradation). */
export const MAX_VISIBLE_MODELS = 3;
export const MAX_TITLE_CHARS = 48;
