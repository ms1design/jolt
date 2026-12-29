/**
 * Minimal structural types for the Home Assistant frontend objects the card
 * consumes. Deliberately hand-rolled (no `homeassistant` frontend-types
 * dependency): the card must ship with no runtime deps beyond bundled lit,
 * and it only reads a small, stable slice of `hass`.
 */

import type {
  CardVariant,
  CHART_SECTION_KEYS,
  CLUSTER_PANEL_KEYS,
  DEVICE_PANEL_KEYS,
  HeroStatsStyle,
} from "./const";

/** Collapsible data-panel keys of the device card. */
export type DevicePanelKey = (typeof DEVICE_PANEL_KEYS)[number];
/** Collapsible data-panel keys of the cluster card. */
export type ClusterPanelKey = (typeof CLUSTER_PANEL_KEYS)[number];
export type { CardVariant };

/** One entry of `hass.states`, keyed by entity_id. */
export interface HaState {
  entity_id: string;
  state: string;
  attributes: Record<string, unknown>;
  last_changed?: string;
  last_updated?: string;
}

/** One entry of `hass.devices` (device registry, subset). */
export interface HaDevice {
  id: string;
  name?: string | null;
  name_by_user?: string | null;
  manufacturer?: string | null;
  model?: string | null;
  /**
   * Hub device this device is routed through. The cluster membership link:
   * every member device points at the cluster device via `via_device`,
   * so member chips resolve as `via_device_id === clusterDeviceId`.
   */
  via_device_id?: string | null;
}

/**
 * One entity-registry entry. The live frontend exposes two shapes:
 * `hass.entities` holds display entries (frontend
 * `EntityRegistryDisplayEntry` — no `unique_id`), while the FULL entry —
 * `unique_id` included, the role anchor — comes from
 * `config/entity_registry/list` via `callWS` (`loadEntityRegistry`). Both
 * carry `entity_id` / `device_id` / `platform`.
 */
export interface HaEntityRegistryEntry {
  entity_id: string;
  platform?: string;
  device_id?: string | null;
  unique_id?: string;
  name?: string | null;
}

/** The `hass` object surface the card + editor use (mockable in tests). */
export interface HassLike {
  states: Record<string, HaState>;
  devices?: Record<string, HaDevice> | HaDevice[];
  entities?: Record<string, HaEntityRegistryEntry> | HaEntityRegistryEntry[];
  /**
   * Frontend `hass.config` — the display currency lives here; the
   * economics chips bind it instead of hardcoding a symbol.
   */
  config?: { currency?: string };
  /**
   * The frontend connection object — identity-stable across state pushes
   * (the `hass` object itself is rebuilt on each), so it keys the one-shot
   * entity-registry fetch.
   */
  connection?: object;
  /**
   * Frontend `HomeAssistant.callWS` — the only hass surface carrying the
   * full entity registry: `hass.entities` holds display entries WITHOUT
   * `unique_id` (frontend `EntityRegistryDisplayEntry`), so role binding
   * fetches `config/entity_registry/list` through it. Optional: hosts
   * without it resolve from `entities` alone.
   */
  callWS?(message: { type: string }): Promise<unknown>;
  /**
   * The frontend REST helper (`hass.callApi(method, path)`) — the history
   * API surface (`/history/period/…`). Optional: hosts without it render
   * the honest-empty chart state.
   */
  callApi?<T = unknown>(method: "GET" | "POST", path: string): Promise<T>;
  callService(
    domain: string,
    service: string,
    data?: Record<string, unknown>,
  ): Promise<unknown>;
}

/**
 * Payload of the editors' `config-changed` event. Home Assistant's shell
 * reads `event.detail.config` (`_handleUIConfigChanged` /
 * `_handleCardChanged`) — a bare-config detail makes `Object.keys(undefined)`
 * throw on every GUI edit, so the wrap is the contract, not a convention.
 */
export interface ConfigChangedDetail<T> {
  config: T;
}

/**
 * Structural subset of the frontend's ha-form schema type
 * (`src/components/ha-form/types.ts`) — the entries the editors build.
 * Hand-rolled like the rest of types.ts: frontend types are not a runtime
 * dependency, and `ha-form` is referenced as a lazy-loaded global tag only
 * (never imported — the HA frontend provides it at runtime).
 */
export interface HaFormSchemaEntry {
  /** Absent on nameless expandable wrappers (leaf reads the top level). */
  name?: string;
  /** Group kinds rendered by ha-form's own loaders (grid / expandable). */
  type?: "grid" | "expandable";
  /** Group values go into the main config when true (or name is empty). */
  flatten?: boolean;
  title?: string;
  required?: boolean;
  /** Value applied when the field is left empty (ha-form `default`). */
  default?: unknown;
  /** Selector spec — entity / select / boolean / text, per the
   * card-editor docs ("Selectors are the same ones that blueprints and
   * the automation editor use"). */
  selector?: Record<string, Record<string, unknown>>;
  schema?: readonly HaFormSchemaEntry[];
}

/**
 * Form-data shape ha-form carries between the editor and the schema: the
 * device card's field value is the DEVICE ID (native `ha-selector-device`,
 * value = registry device id); the cluster card's field is the picked
 * aggregate ENTITY, which the editor projects onto the cluster device id.
 */
export interface EditorFormData {
  /** Hero rendering style. */
  stats?: string;
  /** Flat per-section chart fields: `chart_<key>` + `chart_<key>_entity`. */
  charts?: Record<string, unknown>;
  name?: string;
  variant?: string;
  /** Hero layout (editor emits center only; absent=left). */
  header?: string;
  /** Multi-select selection (subset of `GAUGE_KEYS`). */
  gauges?: string[];
  /** Multi-select selection (subset of `DEVICE_PANEL_KEYS`). */
  sections?: string[];
  /** Hero media plate — absent/false renders bare (card: `=== true`). */
  image_plate?: boolean;
  accent?: string;
}

/**
 * Form data of the CLUSTER editor — parity with the device editor: the
 * same multi-select arms (`gauges` / `sections` string arrays, order =
 * hero render order). The picker field is `cluster` (schema name; value =
 * the device registry id, native device picker). Only the charts/variant
 * machinery is device-side.
 */
export type ClusterEditorFormData = Omit<
  EditorFormData,
  "charts" | "variant"
> & { cluster?: string };

/**
 * Structural subset of the frontend's `ha-form` element — enough of the
 * surface the editors bind (schema / data / hass / computeLabel /
 * computeHelper / `value-changed`).
 */
export interface HaFormElementLike extends HTMLElement {
  schema?: readonly HaFormSchemaEntry[];
  data?: EditorFormData;
  hass?: HassLike;
  computeLabel?: (schema: { name?: string }) => string;
  computeHelper?: (schema: { name?: string }) => string | undefined;
}

declare global {
  interface HTMLElementEventMap {
    /**
     * HA components report changes as CustomEvents carrying a `value`
     * detail (ha-form, ha-entity-picker, …) — same declaration pattern as
     * the frontend's own HASSDomEvents.
     */
    "value-changed": CustomEvent;
  }
  interface HTMLElementTagNameMap {
    /**
     * The frontend's form element — a lazy-loaded global provided by HA at
     * runtime (referenced by tag only, never imported). Structural subset
     * only; the frontend owns the real type.
     */
    "ha-form": HaFormElementLike;
  }
}

/**
 * The LEGACY arm of `gauges` — visibility-only, canonical order, all on
 * by default. A type alias (not an interface) so it carries an implicit
 * index signature into the `Record`-shaped resolver. The primary arm is
 * the order-bearing `string[]`. The temperature display is NOT
 * hero-gated — it is a panel, gated by `panels.temperature`.
 */
export type GaugeToggles = {
  cpu?: boolean;
  gpu?: boolean;
  memory?: boolean;
  power?: boolean;
  fan?: boolean;
  gpu_temp?: boolean;
  cpu_temp?: boolean;
  prefill?: boolean;
  decode?: boolean;
};

/** Cluster gauge toggles (aggregates only) — legacy arm. */
export type ClusterGaugeToggles = {
  cpu?: boolean;
  gpu?: boolean;
  memory?: boolean;
  power?: boolean;
  fan?: boolean;
  gpu_temp?: boolean;
  cpu_temp?: boolean;
  prefill?: boolean;
  decode?: boolean;
};

/** Hero layout: the classic left row or the stacked centered column. */
export type HeaderLayout = "left" | "center";

/** YAML/UI config of `jolt-device-card`. */
export interface JoltDeviceCardConfig {
  type: string;
  /** Device-registry id of the Jetson host to render. */
  device?: string;
  /** Display-name override. */
  name?: string;
  /** Legacy header-only switch — reads as `variant: "tile"` when set. */
  compact?: boolean;
  /** Layout density (reference ladder); default `chip`. */
  variant?: CardVariant;
  /**
   * Hero layout: `"left"` (default, the classic row) or
   * `"center"` (stacked column: media / name / status [/chip stats]).
   * Any other value normalizes to `left` — see `resolveHeader`.
   */
  header?: HeaderLayout;
  /**
   * Section visibility, CANONICAL form: the list enumerates the
   * sections that render; absent ⇒ all visible. LEGACY `panels` maps
   * (`{key:false}` hides) normalize into it on read — see
   * `sectionVisible`; when both are present `sections` wins.
   */
  sections?: DevicePanelKey[];
  /** Legacy per-key visibility map — normalized, never written by the
   * editor. The temperature panel is gated here — NOT via `gauges`. */
    panels?: Partial<Record<DevicePanelKey, boolean>>;
  /** Hero stats — ORDER-bearing: an ordered `string[]` is canonical
   * (the `sections` arm — membership AND render order); the legacy
   * map is visibility-only (default five GPU/CPU/MEMORY/PWR/FAN; extra
   * gauges need `true`). */
  gauges?: string[] | GaugeToggles;
  /** Hero style (`none | bars | circles | chips`); resolution in
   * `resolveHero`. */
  stats?: HeroStatsStyle;
  /**
   * Per-section history sparklines. `true` ⇒ the section's default
   * sensor (temperature→tj zone, clocks/power→power_total, engines→first
   * engine load else first codec, fan→fan_speed, inference→first server
   * combined tok/s, costs→token_savings_total — resolved via the role
   * suffixes at runtime); a string ⇒ an explicit entity id override
   * (must belong to the device; falls back to the default);
   * absent/`false` ⇒ no chart.
   */
  charts?: Partial<Record<ChartSectionKey, ChartConfigValue>>;
  /**
   * Section-sparkline point budget — `low | balanced | high | full`
   * (see `CHART_DENSITY_POINTS`). The recorder stores the default 2 s stream
   * push (1 s opt-in); the density decimates to a peak-preserving time-bucket budget
   * before the path renders. Default `balanced`; the editor offers the
   * ladder with `full` as the raw escape hatch.
   */
  chart_density?: string;
  /**
   * Hero media plate: the rounded accent tile behind the device image
   * (and the line-art fallback). Default OFF — the hero renders bare
   * (`.icon-box.bare`); `true` plates it.
   */
  image_plate?: boolean;
  /** Theme var value for `--jolt-accent`. */
  accent?: string;
}

/** Canonical per-chart config (the editor writes this shape). */
export interface ChartSpec {
  enabled?: boolean;
  /** Explicit entity override (device-scoped; falls back to the default). */
  entity?: string;
  /** History window in hours (1/6/24/72/168; default 24). */
  hours?: number;
}

/** The chart config union editors/cards accept on the way IN. */
export type ChartConfigValue = boolean | null | string | ChartSpec;
/** The section keys the charts config addresses. */
export type ChartSectionKey = (typeof CHART_SECTION_KEYS)[number];

/** YAML/UI config of `jolt-cluster-card`. */
export interface JoltClusterCardConfig {
  type: string;
  /** Device-registry id of the cluster device to render. */
  cluster?: string;
  /** Display-name override. */
  name?: string;
  /** Legacy header-only switch — reads as `variant: "tile"` when set. */
  compact?: boolean;
  /** Layout density (reference legacy — loads, never written by the
   * editors; the hero `stats` key carries density now). */
  variant?: CardVariant;
  /** Hero style: none/bars/circles/chips — circles render as rings on
   * the cluster too (shared renderer). */
  stats?: HeroStatsStyle;
  /** Hero layout — see the device config. */
  header?: HeaderLayout;
  /**
   * Panel visibility, CANONICAL form (mirrors the device card): the list
   * enumerates the panels that render; absent ⇒ all visible. LEGACY
   * `panels` maps normalize on read — when both are present `sections`
   * wins (shared `sectionVisible`).
   */
  sections?: ClusterPanelKey[];
  /** Legacy per-key visibility map — normalized, never written by the
   * the editor. `interconnect` is the pre-CR3 merged-panel key: accepted
   * on read (card visibility + editor load), never emitted. */
  panels?: Partial<Record<ClusterPanelKey, boolean>> & {
    interconnect?: boolean;
  };
  /** Hero aggregates — ORDER-bearing (see the device config; absent ⇒
   * default five GPU/CPU/MEMORY/PWR/FAN, extras opt-in). */
  gauges?: string[] | ClusterGaugeToggles;
  /**
   * Hero media plate — see `JoltDeviceCardConfig.image_plate`. Default
   * OFF; `true` plates the tower as well.
   */
  image_plate?: boolean;
  /** Theme var value for `--jolt-accent`. */
  accent?: string;
}

/**
 * Descriptor pushed into `window.customCards` for the picker UI.
 *
 * `type` is the BARE element tag — the HA card picker prepends the
 * `custom:` prefix itself (`hui-card-picker._renderCardElement` does
 * `type = CUSTOM_TYPE_PREFIX + type`, frontend 20240101.0 →
 * dev). A pre-prefixed descriptor gets double-prefixed
 * ("custom:custom:…"), its stub-config lookup waits on
 * `customElements.whenDefined` for a tag that can never exist, and the
 * picker tile sticks on its spinner until the 2 s
 * "Custom element not found" reject (create-element-base.ts:342).
 */
export interface CustomCardDescriptor {
  type: string;
  name: string;
  description: string;
  /** Mount a live preview element in the picker from the stub config. */
  preview?: boolean;
}
