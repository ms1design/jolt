/**
 * Shared mock-hass factories for the card tests:
 *
 * - `makeHass` — one Jetson device with the full entity set the integration
 *   produces (suffixes per custom_components/jetson sensor.py/switch.py —
 *   the round-3 card surface: zones, rails, board fields, governor, switch).
 * - `makeTwinHass` — two hosts sharing one Module name (the canonical
 *   two-Orin-NX fleet): the second host's entity_ids carry HA's `_2` dedup
 *   suffix while every unique_id stays per-device.
 * - `makeClusterHass` — a confirmed cluster: the cluster device
 *   with its `cluster-<uuid>-<suffix>` aggregate entities + member devices
 *   linked via `via_device_id`, mirroring cluster.py exactly.
 *
 * Shapes mirror the live frontend (b11): `entities` holds
 * `EntityRegistryDisplayEntry` records — NO `unique_id`, exactly what
 * `hass.entities` carries — while the full registry entries (WITH
 * `unique_id`, the role anchor) are served through `callWS
 * {type: "config/entity_registry/list"}` and exposed as `.registry` for the
 * resolver tests.
 */

import type {
  HaDevice,
  HaEntityRegistryEntry,
  HaState,
  HassLike,
} from "../types";

export const DEVICE_ID = "dev-1";
export const DEVICE_NAME = "Jetson Orin NX 16GB";

/** Mock hass plus the call recorder and the fetchable registry. */
export type MockHass = HassLike &
  CallsRecorder & { registry: HaEntityRegistryEntry[] };

/**
 * Uptime as the integration serves it: SECONDS (device_class duration,
 * unit s) — 6d 22h 30m; `fmtDuration` renders "6d 22h" (2 units max).
 */
const UPTIME_SECONDS = (6 * 24 + 22) * 3600 + 30 * 60;

export interface MockOptions {
  /** States to omit entirely (missing / disabled entities). */
  omit?: string[];
  /**
   * Recorder fixture for `callApi` history: per entity, `[hoursAgo, value]`
   * pairs (⇒ ISO stamps). Entities without entries yield an empty series.
   */
  history?: Record<string, Array<[number, number]>>;
  /** agent_connected state override: "on" | "off" | "unavailable". */
  connectivity?: string;
  /** Include the fan control + speed/profile entities. */
  fan?: boolean;
  /** Include the DGX Spark read-only native fan entities (no fan_speed). */
  sparkFans?: boolean;
  /** Include the GPU clock-limit select (`gpu_clock`, JetsonControlEntity):
   * state 1372 MHz, rungs 672/1372 MHz + default. */
  gpuClock?: boolean;
  /** Include the health fixture (OC counters, codec, throttle binary). */
  health?: boolean;
  /** The inference fixture:
   * - `true` = the shipped post-sweep runtime shape (engine tps sensors only
   *   + litellm's binary/model-count metadata; the retired litellm tps row
   *   is absent);
   * - `"pre-sweep"` = the transition shape where the retired litellm tps
   *   sensor still exists (row renders from it);
   * - `"legacy"` = port-less binaries, no count sensors, attr-carried
   *   counts (legacy/degrade coverage). */
  inference?: boolean | "legacy" | "pre-sweep";
  /** Hub display currency for `hass.config` — `null` renders config-less
   * (the currency uom-fallback path); default "EUR". */
  currency?: string | null;
}

/** The mutable hass pieces the builders fill. */
interface HassStore {
  states: Record<string, HaState>;
  /** Display-entry shape — what the live frontend puts in `hass.entities`. */
  entities: Record<string, HaEntityRegistryEntry>;
  devices: Record<string, HaDevice>;
  /** Full registry entries (with `unique_id`) — served via `callWS`. */
  registry: HaEntityRegistryEntry[];
}

function state(
  entityId: string,
  value: string,
  attributes: Record<string, unknown> = {},
): HaState {
  return {
    entity_id: entityId,
    state: value,
    attributes,
    last_changed: "",
    last_updated: "",
  };
}

/** HA's slugify approximation — must match the card's ha-data.slugify. */
function slugify(name: string): string {
  return name
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

interface HostOptions {
  omit?: Set<string>;
  connectivity?: string;
  fan?: boolean;
  /** DGX Spark read-only native fans fixture (see `MockOptions.sparkFans`). */
  sparkFans?: boolean;
  /** The GPU clock-limit select fixture (see `MockOptions.gpuClock`). */
  gpuClock?: boolean;
  /** Health fixture: OC counters + codec blocks + throttle binary. */
  health?: boolean;
  /** The inference fixture — engine tps servers (one rate-less `unknown`)
   * + the device rollups; `"pre-sweep"` adds the retired litellm tps row;
   * pair with `omit` for partial-footer tests. */
  inference?: boolean | "legacy" | "pre-sweep";
  /**
   * HA registry dedup suffix for the entity_ids (e.g. "_2" for a second
   * host sharing the device name). The unique_id stays clean — dedup only
   * ever touches entity_ids.
   */
  dedup?: string;
  /** Per-host `board_hostname` override — cluster fixtures give members
   * distinct names (the join-key contract under test); default shared. */
  hostname?: string;
}

/**
 * Add one Jetson host device + its canonical entity set to the store.
 * `deviceName` drives the entity_id prefix exactly like the integration's
 * `slug(device_name)` + `has_entity_name` naming; every unique_id is the
 * integration's `<device_id>-<suffix>` (entity.py).
 */
function buildHost(
  store: HassStore,
  deviceId: string,
  deviceName: string,
  device: Omit<HaDevice, "id" | "name">,
  options: HostOptions = {},
): void {
  const omit = options.omit ?? new Set<string>();
  const prefix = `${slugify(deviceName)}_`;
  const dedup = options.dedup ?? "";

  const add = (
    domain: string,
    role: string,
    value: string,
    attributes: Record<string, unknown> = {},
  ): void => {
    const entityId = `${domain}.${prefix}${role}${dedup}`;
    if (omit.has(entityId)) return;
    // has_entity_name (entity.py): friendly = `<device name> <entity name>`.
    // The entity name mirrors the integration's per-role names, derived
    // here from the role tail (board_ is a unique-id prefix, not name).
    const nameTail = role
      .replace(/^board_/, "")
      .replace(/_/g, " ");
    attributes = {
      friendly_name: `${deviceName}${dedup ? ` ${dedup.slice(1)}` : ""} ${nameTail}`,
      ...attributes,
    };
    store.states[entityId] = state(entityId, value, attributes);
    // Live-shape display entry — NO unique_id (frontend
    // EntityRegistryDisplayEntry); the registry entry under it carries it.
    store.entities[entityId] = {
      entity_id: entityId,
      platform: "jolt",
      device_id: deviceId,
    };
    store.registry.push({
      entity_id: entityId,
      platform: "jolt",
      device_id: deviceId,
      unique_id: `${deviceId}-${role}`,
    });
  };

  // Fixture realism: sensors carry the device_class/unit metadata the
  // round-7 chart filters derive from (chartCandidates reads states attrs).
  add("sensor", "cpu_utilization", "12", { unit_of_measurement: "%" });
  add("sensor", "cpu_frequency", "2601", {
    device_class: "frequency",
    unit_of_measurement: "MHz",
  });
  add("sensor", "cpu_governor", "schedutil");
  add("sensor", "gpu_utilization", "87",
    { history: [10, 40, 87, 60, 87], unit_of_measurement: "%" });
  add("sensor", "gpu_frequency", "1575",
    { min_mhz: 0, max_mhz: 1575, unit_of_measurement: "MHz" });
  add("sensor", "memory_used", "21.3",
    { percent: 66.6, total_gib: 32, unit_of_measurement: "GiB" });
  add("sensor", "power_total", "38", { device_class: "power", unit_of_measurement: "W" });
  add("sensor", "power_vdd_cpu_soc_mss", "8.3",
    { device_class: "power", unit_of_measurement: "W" });
  add("sensor", "power_vdd_gpu", "4.7",
    { device_class: "power", unit_of_measurement: "W" });
  add("sensor", "power_vin_sys_5v0", "6.6",
    { device_class: "voltage", unit_of_measurement: "V" });
  add("sensor", "temperature_composite", "39.9",
    { device_class: "temperature", unit_of_measurement: "°C" });
  add("sensor", "temperature_cpu", "52",
    { device_class: "temperature", unit_of_measurement: "°C" });
  add("sensor", "temperature_gpu", "42.5",
    { device_class: "temperature", unit_of_measurement: "°C" });
  add("sensor", "temperature_tj", "43.1",
    { device_class: "temperature", unit_of_measurement: "°C" });
  add("sensor", "uptime", String(UPTIME_SECONDS), { unit_of_measurement: "s" });
  add(
    "sensor",
    "board_hostname",
    options.hostname ?? "jetsonnx",
  );
  add("sensor", "board_ip", "192.168.0.11");
  add("sensor", "board_system", "Linux");
  add("sensor", "board_jetpack", "6.2");
  add("sensor", "board_l4t", "36.4.3");
  // post-dedupe contract: mode name = the select STATE, id in attrs; the
  // nvpmodel/jetson_clocks sensors are gone
  add("select", "power_mode", "MAXN", {
    options: ["0W 5W", "10W 10W", "MAXN"],
    mode_id: 2,
    reboot_required: false,
  });
  add("switch", "jetson_clocks_switch", "on");
  if (options.gpuClock) {
    // JetsonControlEntity `gpu_clock`: state = the applied rung label,
    // options the ascending MHz presets with "default" last (select.py).
    add("select", "gpu_clock", "1372 MHz", {
      options: ["672 MHz", "1372 MHz", "default"],
    });
  }
  if (options.inference === "legacy") {
    // Legacy shape: port-less reachability binaries ONLY, no
    // count sensors — counts degrade to the tps attrs' key count. The
    // ladder in one fixture: ollama live (count via attrs), vllm
    // authed+countless, litellm not-live but priced, sglang bare.
    const entity = (domain: string, suffix: string) =>
      `${domain}.${prefix}${suffix}`;
    const put = (
      id: string,
      value: string,
      attrs: Record<string, unknown> = {},
    ): void => {
      if (omit.has(id)) return;
      store.states[id] = state(id, value, {
        friendly_name: `${deviceName} ${id.split(".")[1].slice(prefix.length).replace(/_/g, " ")}`,
        ...attrs,
      });
      store.entities[id] = { entity_id: id, device_id: deviceId };
      store.registry.push({
        entity_id: id,
        device_id: deviceId,
        unique_id: `${deviceId}-${id.split(".")[1].slice(prefix.length)}`,
      });
    };
    put(entity("sensor", "llm_ollama_11434_tokens_per_second"), "12.4", {
      unit_of_measurement: "tok/s",
      models: {
        "qwen2.5-coder:7b": { tok_s: 12.4, prompt: 9.1, completion: 3.3 },
        "llama3.1:8b": { tok_s: 6.5, prompt: 4.2, completion: 2.3 },
      },
    });
    put(entity("binary_sensor", "llm_ollama"), "on", { auth_required: false });
    put(entity("sensor", "llm_vllm_8000_tokens_per_second"), "unknown", {
      unit_of_measurement: "tok/s",
    });
    put(entity("binary_sensor", "llm_vllm"), "on", { auth_required: true });
    put(
      entity("sensor", "llm_litellm_8000_tokens_per_second"),
      "unknown",
      {
        unit_of_measurement: "tok/s",
        models: { "qwen2.5-coder:7b": { usd_per_mtok: 0.3 } },
      },
    );
    put(entity("binary_sensor", "llm_litellm"), "on", {
      auth_required: false,
    });
    put(entity("sensor", "llm_sglang_30000_tokens_per_second"), "unknown", {
      unit_of_measurement: "tok/s",
    });
  } else if (options.inference) {
    // Runtime contact shape: engine tps + reachability binary + model
    // count. ollama = live with 2 priced models; vllm = reachable+authed
    // without throughput (the auth-required status); litellm = metadata
    // only, reachable + counted, no tps sensor (post-sweep shipped
    // runtime). token_cost_cloud OMITTED — partial-footer.
    const entity = (domain: string, suffix: string) =>
      `${domain}.${prefix}${suffix}`;
    const put = (
      id: string,
      value: string,
      attrs: Record<string, unknown> = {},
    ): void => {
      if (omit.has(id)) return;
      store.states[id] = state(id, value, {
        friendly_name: `${deviceName} ${id.split(".")[1].slice(prefix.length).replace(/_/g, " ")}`,
        ...attrs,
      });
      store.entities[id] = { entity_id: id, device_id: deviceId };
      store.registry.push({
        entity_id: id,
        device_id: deviceId,
        unique_id: `${deviceId}-${id.split(".")[1].slice(prefix.length)}`,
      });
    };
    put(entity("sensor", "llm_ollama_11434_tokens_per_second"), "12.4", {
      unit_of_measurement: "tok/s",
      prompt_tps: 9.1,
      completion_tps: 3.3,
      models: {
        "qwen2.5-coder:7b": {
          tok_s: 12.4,
          prompt: 9.1,
          completion: 3.3,
          usd_per_mtok: 0.12,
          lifetime: { prompt: 900000, completion: 120000, cached: 720000, total: 1020000 },
        },
        "llama3.1:8b": {
          tok_s: 6.5,
          prompt: 4.2,
          completion: 2.3,
          lifetime: { prompt: 200000, completion: 100000, cached: 80000, total: 300000 },
        },
      },
    });
    put(entity("sensor", "llm_ollama_11434_models"), "2");
    put(entity("binary_sensor", "llm_ollama_11434"), "on", {
      port: 11434,
      auth_required: false,
    });
    put(entity("sensor", "llm_vllm_8000_tokens_per_second"), "unknown", {
      unit_of_measurement: "tok/s",
    });
    put(entity("sensor", "llm_vllm_8000_models"), "unknown");
    put(entity("binary_sensor", "llm_vllm_8000"), "on", {
      port: 8000,
      auth_required: true,
    });
    // The litellm tps sensor is retired pre-sweep — the integration demotes
    // litellm to a pure metadata source; binary + count remain, no row.
    if (options.inference === "pre-sweep") {
      put(entity("sensor", "llm_litellm_8000_tokens_per_second"), "unknown", {
        unit_of_measurement: "tok/s",
      });
    }
    put(entity("sensor", "llm_litellm_8000_models"), "17");
    put(entity("binary_sensor", "llm_litellm_8000"), "on", {
      port: 8000,
      auth_required: false,
    });
    put(entity("sensor", "energy"), "1.234", {
      unit_of_measurement: "kWh",
      inference_kwh: 0.8,
      idle_kwh: 0.434,
    });
    put(entity("sensor", "total_energy_cost"), "4.44", {
      unit_of_measurement: "EUR",
      cost_basis: "onboard_power",
    });
    put(entity("sensor", "joules_per_token"), "0.0021", {
      unit_of_measurement: "J/token",
    });
    put(entity("sensor", "token_cost_local"), "0.05", {
      unit_of_measurement: "USD/1M tokens",
    });
    // Legacy suffix — the resolver falls back to
    // it when the sweep has not run; both present ⇒ local preferred
    put(entity("sensor", "token_cost_owned"), "0.05", {
      unit_of_measurement: "USD/1M tokens",
    });
    put(entity("sensor", "token_savings_total"), "0.25", {
      // Ledger seed — deliberately NOT saved-sorted
      per_model: {
        "phi:3.1": { saved_total: 0.01, tokens: 50000 },
        "qwen2.5-coder:7b": { saved_total: 0.18, tokens: 2100000 },
        "llama3.1:8b": { saved_total: 0.05, tokens: 300000 },
      },
    });
    put(entity("sensor", "token_cost_cloud"), "0.07", {
      unit_of_measurement: "USD/1M tokens",
    });
    put(entity("sensor", "token_savings_rate"), "0.02", {
      unit_of_measurement: "USD/1M tokens",
    });
    put(entity("sensor", "token_spend_total"), "1.10");
  }
  add("binary_sensor", "agent_connected", options.connectivity ?? "on");
  add("button", "drop_cache", "unknown");
  add("button", "restart", "unknown");
  add("button", "shutdown", "unknown");
  add("button", "suspend", "unknown");

  if (options.health) {
    // The health fixture: two OC counters, two codec blocks, the throttle
    // flag — the Thor shape; the name tails mirror sensor.py exactly.
    add("sensor", "oc_oc1_events", "0");
    add("sensor", "oc_oc3_events", "5693534", {
      throttle_enabled: true,
    });
    add("sensor", "codec_encoder_utilization", "12.5", {
      unit_of_measurement: "%",
      sample_period_us: 1000,
    });
    add("sensor", "codec_decoder_utilization", "3", {
      unit_of_measurement: "%",
    });
    add("binary_sensor", "throttle_active", "off");
    // Engines: one with a load, one unavailable (7.2.2 serves no loads —
    // the card renders served-and-measured only; the device page keeps
    // the unavailable row).
    add("sensor", "engine_vic_load", "4", { unit_of_measurement: "%" });
    add("sensor", "engine_ape_load", "unavailable", {
      unit_of_measurement: "%",
    });
  }

  if (options.fan) {
    add("fan", "fan", "on", {
      percentage: 45,
      preset_modes: ["quiet", "balanced"],
      preset_mode: "quiet",
    });
    add("sensor", "fan_speed", "4200",
    { pwm_percent: 45, unit_of_measurement: "RPM" });
  }
  if (options.sparkFans) {
    // DGX Spark read-only native fan entities: duty + RPM attrs, no
    // fan_speed sensor and no presets/control features.
    add("fan", "fan_1", "on", { percentage: 54, rpm: 2784 });
    add("fan", "fan_2", "on", { percentage: 55, rpm: 2830 });
  }

  store.devices[deviceId] = { id: deviceId, name: deviceName, ...device };
}

export type CallsRecorder = {
  calls: Array<{
    domain: string;
    service: string;
    data?: Record<string, unknown>;
  }>;
  /** `callWS` log — pins the once-per-connection registry fetch (b11). */
  ws: Array<{ type: string }>;
};

function makeCalls(): CallsRecorder["calls"] {
  const calls: CallsRecorder["calls"] = [];
  return calls;
}

function makeWsCalls(): CallsRecorder["ws"] {
  return [];
}

function buildHass(
  store: HassStore,
  calls: CallsRecorder["calls"],
  ws: CallsRecorder["ws"],
  history: MockOptions["history"],
  currency: MockOptions["currency"],
): MockHass {
  const hass: Omit<MockHass, "calls" | "ws" | "registry"> = {
    states: store.states,
    // the hub display currency — the inference chips bind it;
    // `null` renders config-less (the uom-fallback path)
    ...(currency === null
      ? ({} as Record<string, never>)
      : { config: { currency: currency ?? "EUR" } }),
    devices: store.devices,
    entities: store.entities,
    async callWS(message: { type: string }): Promise<unknown> {
      ws.push({ type: message.type });
      if (message.type !== "config/entity_registry/list") {
        throw new Error(`unsupported ws message: ${message.type}`);
      }
      return store.registry.map((entry) => ({ ...entry }));
    },
    async callApi<T = unknown>(method: string, path: string): Promise<T> {
      if (method !== "GET" || !path.replace(/^\//, "").startsWith("history/period/")) {
        throw new Error(`unsupported callApi: ${method} ${path}`);
      }
      const match = /filter_entity_id=([^&]+)/.exec(path);
      const entityId = match?.[1]
        ? decodeURIComponent(match[1])
        : undefined;
      const fixture = history?.[entityId ?? ""] ?? [];
      const series = fixture.map(([hoursAgo, value]) => ({
        state: String(value),
        last_updated: new Date(
          Date.now() - hoursAgo * 3600 * 1000,
        ).toISOString(),
      }));
      return [series] as T;
    },
    async callService(domain, service, data) {
      calls.push({ domain, service, data });
      return undefined;
    },
  };
  return Object.assign(hass, { calls, ws, registry: store.registry });
}

export function makeHass(options: MockOptions = {}): MockHass {
  const store: HassStore = {
    states: {},
    entities: {},
    devices: {},
    registry: [],
  };
  buildHost(
    store,
    DEVICE_ID,
    DEVICE_NAME,
    {
      manufacturer: "NVIDIA",
      model: "P3768 Jetson Orin NX 16GB",
    },
    {
      omit: new Set(options.omit ?? []),
      connectivity: options.connectivity,
      fan: options.fan,
      sparkFans: options.sparkFans,
      gpuClock: options.gpuClock,
      health: options.health,
      inference: options.inference,
    },
  );
  const calls = makeCalls();
  const ws = makeWsCalls();
  const hass = buildHass(store, calls, ws, options.history, options.currency);
  return Object.assign(hass, { calls, ws, registry: store.registry });
}

// -------------------------------------------------------------- twin hosts --

export const TWIN_DEVICE_IDS = ["twin-1", "twin-2"] as const;

/**
 * Two hosts sharing one Module name — the canonical fleet (two Orin NX).
 * HA's registry dedup appends `_2` to the
 * SECOND host's entity_ids (`sensor.<slug>_cpu_utilization_2`); the
 * unique_ids stay `<device_id>-<suffix>` per host — collision-free.
 */
export function makeTwinHass(): MockHass {
  const store: HassStore = {
    states: {},
    entities: {},
    devices: {},
    registry: [],
  };
  const hardware = {
    manufacturer: "NVIDIA",
    model: "P3768 Jetson Orin NX 16GB",
  };
  buildHost(store, TWIN_DEVICE_IDS[0], DEVICE_NAME, hardware);
  buildHost(store, TWIN_DEVICE_IDS[1], DEVICE_NAME, hardware, {
    dedup: "_2",
  });
  const calls = makeCalls();
  const ws = makeWsCalls();
  const hass = buildHass(store, calls, ws, undefined, "EUR");
  return Object.assign(hass, { calls, ws, registry: store.registry });
}

// ------------------------------------------------------------------ cluster --

export const CLUSTER_DEVICE_ID = "clu-1";
export const CLUSTER_DEVICE_NAME = "DGX Spark Cluster (3 members)";
const CLUSTER_PREFIX = "dgx_spark_cluster_3_members_";
/** Canonical uuid4 shape (8-4-4-4-12) — the unique-id scheme's fixed part. */
export const CLUSTER_UUID = "123e4567-e89b-42d3-a456-426614174000";

export const MEMBER_DEVICE_IDS = ["mem-1", "mem-2", "mem-3"] as const;
export const MEMBER_TITLES = [
  "DGX Spark Alpha",
  "DGX Spark Beta",
  "DGX Spark Gamma",
] as const;

export interface ClusterMockOptions {
  /** Members to build (1..3; default the full trio). */
  members?: number;
  /** Number of title-sorted (last) members to take offline. */
  offline?: number;
  /** Offline members report `unavailable` instead of `off`. */
  unavailableMembers?: boolean;
  /** degraded binary override (default: on iff any member offline). */
  degraded?: "on" | "off" | "unavailable";
  /** Include the Ⓓ interconnect entity (disabled by default upstream). */
  interconnect?: boolean;
  /** The members_data_rate fixture (CR4 Diagnostics panel): per-member
   * GiB/s with one honest null — the join's no-data path. */
  dataRate?: boolean;
  /** Drop the cpu/gpu/memory/power aggregates (partial cluster). */
  omitAggregates?: boolean;
  /** Drop the members_online sensor. */
  omitMembersOnline?: boolean;
  /** Drop the degraded binary. */
  omitDegraded?: boolean;
  /** Give every member the GPU clock-limit select (`gpu_clock`). */
  gpuClock?: boolean;
  /** Member inference fixture: `"first"` puts the full server fixture on
   * the rank-0 member only (the DGX Spark TP=2 cluster shape); `"all"`
   * puts it on every member. */
  inference?: "first" | "all";
}

function addClusterEntity(
  store: HassStore,
  entityId: string,
  entity: HaState,
  suffix: string,
): void {
  store.states[entityId] = entity;
  // Live-shape display entry (no unique_id) + full registry entry, mirroring
  // buildHost — the cluster unique id `cluster-<uuid>-<suffix>` is the
  // clusterSuffix anchor.
  store.entities[entityId] = {
    entity_id: entityId,
    // The integration's registry platform id — the domain (sensor /
    // binary_sensor) lives in the entity_id prefix, which is what the
    // resolver parses; `clusterDevices()` filters on this platform id.
    platform: "jolt",
    device_id: CLUSTER_DEVICE_ID,
  };
  store.registry.push({
    entity_id: entityId,
    platform: "jolt",
    device_id: CLUSTER_DEVICE_ID,
    unique_id: `cluster-${CLUSTER_UUID}-${suffix}`,
  });
}

export function makeClusterHass(
  options: ClusterMockOptions = {},
): MockHass {
  const store: HassStore = {
    states: {},
    entities: {},
    devices: {},
    registry: [],
  };

  // The cluster device itself (no via_device — it IS the hub).
  store.devices[CLUSTER_DEVICE_ID] = {
    id: CLUSTER_DEVICE_ID,
    name: CLUSTER_DEVICE_NAME,
    manufacturer: "NVIDIA",
    model: "DGX Spark",
  };

  // Member devices: full host entity sets, linked via the cluster device.
  const memberCount = Math.min(Math.max(options.members ?? 3, 0), 3);
  const memberIds = MEMBER_DEVICE_IDS.slice(0, memberCount);
  const memberTitles = MEMBER_TITLES.slice(0, memberCount);
  memberIds.forEach((memberId, index) => {
    const offline = index >= memberCount - (options.offline ?? 0);
    buildHost(
      store,
      memberId,
      MEMBER_TITLES[index]!,
      {
        manufacturer: "NVIDIA",
        model: "DGX Spark",
        via_device_id: CLUSTER_DEVICE_ID,
      },
      {
        // Distinct per-member hostnames: the join-key contract under
        // test (shared names would prove nothing about disambiguation).
        hostname: `jetson-${["alpha", "beta", "gamma"][index]!}`,
        connectivity: offline
          ? options.unavailableMembers
            ? "unavailable"
            : "off"
          : "on",
        gpuClock: options.gpuClock,
        inference:
          options.inference === "all"
            ? true
            : options.inference === "first" && index === 0
              ? true
              : undefined,
      },
    );
  });

  const offlineCount = Math.min(options.offline ?? 0, memberCount);
  // slice(-0) would return the FULL array — guard the zero case.
  const offlineTitles: string[] =
    offlineCount > 0 ? memberTitles.slice(-offlineCount) : [];
  const degradedState =
    options.degraded ?? (offlineCount > 0 ? "on" : "off");

  if (!options.omitAggregates) {
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}cpu_utilization`,
      state(`sensor.${CLUSTER_PREFIX}cpu_utilization`, "34.2", {
        max: 51,
        per_member: { "DGX Spark Alpha": 40, "DGX Spark Beta": 28.3 },
      }),
      "cpu_utilization",
    );
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}gpu_utilization`,
      state(`sensor.${CLUSTER_PREFIX}gpu_utilization`, "55", { max: 70 }),
      "gpu_utilization",
    );
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}memory_used`,
      state(`sensor.${CLUSTER_PREFIX}memory_used`, "64", {
        total_gib: 128,
        percent: 50,
      }),
      "memory_used",
    );
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}total_power`,
      state(`sensor.${CLUSTER_PREFIX}total_power`, "120"),
      "total_power",
    );
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}gpu_power`,
      state(`sensor.${CLUSTER_PREFIX}gpu_power`, "110"),
      "gpu_power",
    );
  }

  if (!options.omitMembersOnline) {
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}members_online`,
      state(
        `sensor.${CLUSTER_PREFIX}members_online`,
        `${memberCount - offlineCount}/${memberCount}`,
        { total: memberCount, offline: offlineTitles },
      ),
      "members_online",
    );
  }

  if (options.interconnect) {
    const up = memberCount - offlineCount;
    // Entry-title-shaped keys (`<model> <id>` — config_flow.py) with the
    // hostname + per-member link truth inside: the PRIMARY join path's
    // fixture shape (review CR3 — the old fixture keyed by device name
    // and omitted hostname, covering neither).
    const link = (fw: string) => [
      { interface: "enp1s0f0np0", operstate: "up", speed_mbps: 200000, ib_device: "rocep1s0f0", fw_ver: fw },
    ];
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}interconnect`,
      state(
        `sensor.${CLUSTER_PREFIX}interconnect`,
        `${up}/${memberCount} QSFP up`,
        {
          "DGX Spark Alpha F1B2C001": {
            hostname: "jetson-alpha",
            state: "up",
            speed_mbps: 200000,
            links: link("28.45.4028"),
          },
          "DGX Spark Beta F1B2C002": {
            hostname: "jetson-beta",
            state: "up",
            speed_mbps: 200000,
            links: link("28.45.4033"),
          },
          "DGX Spark Gamma F1B2C003": {
            hostname: "jetson-gamma",
            state: "up",
            speed_mbps: 200000,
            links: link("28.45.4041"),
          },
        },
      ),
      "interconnect",
    );
  }

  if (options.dataRate) {
    // same entry-title keys/hostnames as interconnect: the join contract
    // under test, with Gamma carrying no rate (honest em-dash row)
    const rate = (gib: number | null) => ({
      hostname: undefined as string | undefined,
      speed_mbps: 200000,
      gib_s: gib,
    });
    const rateAttrs = {
      "DGX Spark Alpha F1B2C001": { ...rate(23.28), hostname: "jetson-alpha" },
      "DGX Spark Beta F1B2C002": { ...rate(23.28), hostname: "jetson-beta" },
      "DGX Spark Gamma F1B2C003": { ...rate(null), hostname: "jetson-gamma" },
    };
    addClusterEntity(
      store,
      `sensor.${CLUSTER_PREFIX}members_data_rate`,
      state(
        `sensor.${CLUSTER_PREFIX}members_data_rate`,
        "23.28",
        rateAttrs as Record<string, unknown>,
      ),
      "members_data_rate",
    );
  }

  if (!options.omitDegraded) {
    addClusterEntity(
      store,
      `binary_sensor.${CLUSTER_PREFIX}degraded`,
      state(`binary_sensor.${CLUSTER_PREFIX}degraded`, degradedState),
      "degraded",
    );
  }

  // Cluster-wide control buttons (cluster.py JetsonControlEntity trio) —
  // the kebab power group's data.
  for (const button of ["restart", "shutdown", "suspend"]) {
    addClusterEntity(
      store,
      `button.${CLUSTER_PREFIX}${button}`,
      state(`button.${CLUSTER_PREFIX}${button}`, "unknown"),
      button,
    );
  }

  const calls = makeCalls();
  const ws = makeWsCalls();
  const hass = buildHass(store, calls, ws, undefined, "EUR");
  return Object.assign(hass, { calls, ws, registry: store.registry });
}
