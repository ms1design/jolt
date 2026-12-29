/**
 * Entity resolver: device → the card's entity set (the data rule).
 *
 * Roles bind on the registry `unique_id` suffix (`<device_id>-<suffix>`,
 * entity.py) — immutable and never deduped, so renames and same-name hosts
 * cannot unbind a role. The live frontend keeps only
 * display entries (no `unique_id`) in `hass.entities`, so the full registry
 * arrives via `loadEntityRegistry()` (`callWS`) and is threaded through the
 * resolvers; `hass.entities` stays the fallback for callWS-less hosts.
 * States pair live from `hass.states`. A missing/disabled entity simply
 * stays `undefined` — every consumer collapses its section, never errors.
 */

import {
  CLUSTER_SUFFIX,
  CLUSTER_UNIQUE_PREFIX,
  CLUSTER_UUID_LENGTH,
  ENTITY_SUFFIX,
  PLATFORM,
  type ChartSectionKey,
} from "./const";
import { parseFiniteNumber } from "./format";
import type {
  HaDevice,
  HaEntityRegistryEntry,
  HaState,
  HassLike,
} from "./types";

/** The resolved per-device view the card renders. */
export interface ResolvedDevice {
  deviceId: string;
  device?: HaDevice;
  /** name_by_user → device name → device id. */
  title: string;
  /** `agent_connected` mapping: true/false; null when unknown. */
  online: boolean | null;
  cpu?: HaState;
  /** CPU frequency (MHz, fastest core). */
  cpuFrequency?: HaState;
  /** CPU governor. */
  cpuGovernor?: HaState;
  gpu?: HaState;
  gpuFrequency?: HaState;
  memory?: HaState;
  power?: HaState;
  /** Per-rail power sensors (`power_<rail>`), `power_total` excluded. */
  powerRails: HaState[];
  /** Per-zone temperature sensors (`temperature_<zone>`), entity-id order. */
  temperatures: HaState[];
  /** GPU temperature role (`temperature_gpu`, else `temperature_tgpu`). */
  gpuTemperature?: HaState;
  /** CPU temperature role (`temperature_cpu`, else `temperature_tsoc`). */
  cpuTemperature?: HaState;
  /** Source: `soc` when resolved through the SoC fallback zone, else `cpu`. */
  cpuTemperatureSource?: "cpu" | "soc";
  /** Per-device temperature bar ceiling: max finite positive
   * `max_temp_c`/`crit_temp_c` across all temperature entities, else null. */
  temperatureScaleC: number | null;
  /** Inference servers: one `<kind>:<port>` per tps sensor, sorted. */
  inferenceServers: InferenceServer[];
  /** Device-level inference rollups — any may be absent. */
  energy?: HaState;
  /** External energy meter total usage (configured meter, kWh). */
  externalEnergy?: HaState;
  /** Full energy cost at the tariff including idle energy. */
  totalEnergyCost?: HaState;
  joulesPerToken?: HaState;
  tokenCostLocal?: HaState;
  tokenCostCloud?: HaState;
  tokenSavingsRate?: HaState;
  tokenSavingsTotal?: HaState;
  tokenSpendTotal?: HaState;
  /** The junction zone (`temperature_tj`) when the board serves it. */
  temperatureTj?: HaState;
  powerMode?: HaState;
  /** GPU clock-limit select (`gpu_clock`): state is a MHz preset or
   * "default"; `options` attr carries the ascending rungs, default last. */
  gpuClockSelect?: HaState;
  uptime?: HaState;
  /** First fan-domain entity (single winner); `fans` holds every channel. */
  fan?: HaState;
  /** All native fan entities (`fan` or `fan_<channel>`), registry order. */
  fans: HaState[];
  /** Separate fan_speed sensor — only legacy/jtop boards have one now. */
  fanSpeed?: HaState;
  jetsonClocksSwitch?: HaState;
  dropCache?: HaState;
  restart?: HaState;
  shutdown?: HaState;
  suspend?: HaState;
  agentConnected?: HaState;
  hostname?: HaState;
  ip?: HaState;
  /** Board diagnostics (jtop board section): OS name / Jetpack / L4T. */
  system?: HaState;
  jetpack?: HaState;
  l4t?: HaState;
  /** Health (hwmon) — the throttle flag and the OC/codec families. */
  throttleActive?: HaState;
  /** OC counters (`oc_<n>_events`), registry order. */
  ocCounters: HaState[];
  /** Codec blocks (`codec_<block>_utilization`), registry order. */
  codecUtilization: HaState[];
  /** Engine load sensors (`engine_<name>_load`), registry order. */
  engines: HaState[];
}

/**
 * One cluster member (a device routed via the cluster device). `online`
 * mirrors the member's own `agent_connected` mapping; `moreInfoEntity` is
 * the click-through anchor for chips + the degraded banner.
 */
export interface ResolvedMember {
  deviceId: string;
  title: string;
  /** `agent_connected` mapping: true/false; null when unknown. */
  online: boolean | null;
  /** more-info anchor: agent_connected, else the first registered entity. */
  moreInfoEntity?: string;
  /** The member's own power entity (power_total et al) — carries the
   * `max_power_w` envelope attr for the cluster bar denominator. The same
   * per-member `resolveDevice` pass, NOT a second resolution. */
  power?: HaState;
  /** The member's GPU clock-limit select (`gpu_clock`) — the clocks
   * panel's per-row control; absent ⇒ the member has no row. */
  gpuClock?: HaState;
  /** The member's board hostname (`board_hostname` state) — the clocks
   * row's `name · host` disambiguator; absent ⇒ label stays name-only. */
  hostname?: string;
  /** The member's drop-cache button — the cluster kebab's Clear Cache
   * fans the press out over every member that serves one. */
  dropCache?: HaState;
  /** The member's inferred LLM servers (same resolution as the device
   * card) — the cluster Inference panel aggregates them across members. */
  inferenceServers?: InferenceServer[];
}

/** The resolved cluster view the cluster card renders. */
export interface ResolvedCluster {
  clusterDeviceId: string;
  device?: HaDevice;
  /** name_by_user → device name → device id. */
  title: string;
  /** binary_sensor `degraded` — any member unreachable. */
  degraded?: HaState;
  /** sensor `members_online` — "N/M" state + `offline` titles attr. */
  membersOnline?: HaState;
  /** sensor `interconnect` — QSFP summary (disabled by default). */
  interconnect?: HaState;
  cpu?: HaState;
  gpu?: HaState;
  memory?: HaState;
  /** Onboard module/GPU power sum (`total_power`) — the hero-grade number. */
  power?: HaState;
  /** GPU-rail sum (`gpu_power`) — jetson-only; the card falls back to it. */
  gpuPower?: HaState;
  /** CPU-rail sum (`cpu_power`) — present only when members serve rails. */
  cpuPower?: HaState;
  /** Cluster GPU temperature aggregate (`gpu_temperature`, T39). */
  gpuTemperature?: HaState;
  /** Cluster CPU temperature aggregate (`cpu_temperature`, T39). */
  cpuTemperature?: HaState;
  /** Cluster max-temperature aggregate (`max_temperature`, T39). */
  maxTemperature?: HaState;
  /** Cluster fan RPM aggregate (`fan_rpm`, T39). */
  fanRpm?: HaState;
  /** Cluster fan duty aggregate (`fan_percent`, T39). */
  fanPercent?: HaState;
  /** Fabric speed aggregate (`interconnect_speed`) — agent link detail. */
  interconnectSpeed?: HaState;
  /** Per-member fabric rate, GiB/s (`members_data_rate`) -- the
   * Diagnostics panel's rows; data-gated server-side. */
  membersDataRate?: HaState;
  /** Whole-cluster control buttons (cluster-device entities). */
  restart?: HaState;
  shutdown?: HaState;
  suspend?: HaState;
  /** Member devices via `via_device_id`, sorted by title. */
  members: ResolvedMember[];
}

/** HA frontend maps both registry objects; tests may pass arrays. */
export function toArray<T>(
  value: Record<string, T> | readonly T[] | undefined,
): T[] {
  if (value === undefined) return [];
  return Array.isArray(value) ? [...value] : Object.values(value);
}

/**
 * Entity-registry entries the resolvers bind roles on. `undefined` (not yet
 * loaded / no `callWS`) makes every resolver fall back to `hass.entities`.
 */
export type EntityRegistry = readonly HaEntityRegistryEntry[];

/**
 * Fetch the full entity registry over the frontend websocket — the only
 * hass surface whose entries carry `unique_id` (`hass.entities` holds
 * display entries without it, frontend `EntityRegistryDisplayEntry`).
 * Returns `null` when the hass surface has no `callWS` or the call fails;
 * callers then keep `undefined` and the resolvers fall back to
 * `hass.entities`.
 */
export async function loadEntityRegistry(
  hass: HassLike,
): Promise<EntityRegistry | null> {
  if (hass.callWS === undefined) return null;
  try {
    return (await hass.callWS({
      type: "config/entity_registry/list",
    })) as HaEntityRegistryEntry[];
  } catch {
    return null; // WS hiccup ⇒ fallback shape; the next connection retries
  }
}

/**
 * Role pattern starts: every exact role name + family prefix of the device
 * entity set (the power-rail family head `power_` is a prefix like the rest).
 */
const ROLE_STARTS: readonly string[] = Object.values(ENTITY_SUFFIX);

/**
 * The role suffix of one device entity's unique_id (`<device_id>-<suffix>`,
 * entity.py) — everything after the first hyphen that opens a known role
 * pattern; `null` when the id carries no role (foreign / malformed).
 *
 * unique_id is immutable: HA's registry dedup appends `_{n}` to the
 * entity_id on same-name collisions, never to the unique_id, and device
 * renames never touch it either — the collision-free anchor.
 * The agent device_id prefix is unknown to the card (a serial /
 * uuid4 / hex digest — client/jolt_agent/device_id.py); none of those can
 * spell a role word after a hyphen, so the anchor is unambiguous.
 */
/** One inference server row: parsed from
 * `llm_<kind>_<port>_tokens_per_second`. */
export interface InferenceServer {
  kind: string;
  port: number;
  state: HaState;
  /** Reachability binary (`llm_<kind>_<port>`) when the integration
   * serves it — the state dot's truth, not the tps reading. */
  reachability?: HaState;
  /** Served-model count sensor (`llm_<kind>_<port>_models`); its state is
   * the count, or `unknown` while authed-and-uncounted. */
  modelsCount?: HaState;
  /** Per-engine phase rate sensors (T37) keyed into this server row. */
  prefillTps?: HaState;
  decodeTps?: HaState;
}

/** The per-server tps suffix pattern → kind + port (null when not tps). */
export function parseInferenceSuffix(suffix: string): {
  kind: string;
  port: number;
} | null {
  const match = /^llm_(.+)_(\d+)_tokens_per_second$/.exec(suffix);
  return match ? { kind: match[1], port: Number(match[2]) } : null;
}

export type InferencePhase = "prefill" | "decode";

/** The per-engine phase rate/total suffix pattern → kind, port, phase, metric. */
export function parseInferencePhaseSuffix(suffix: string): {
  kind: string;
  port: number;
  phase: InferencePhase;
  metric: "tps" | "total";
} | null {
  const match = /^llm_(.+)_(\d+)_(prefill|decode)_tokens_(per_second|total)$/.exec(
    suffix,
  );
  if (match === null) return null;
  return {
    kind: match[1]!,
    port: Number(match[2]!),
    phase: match[3] as InferencePhase,
    metric: match[4] === "per_second" ? "tps" : "total",
  };
}

/**
 * Summed phase throughput across servers. Uses each server's phase entity
 * when present; the legacy combined-state `prompt_tps`/`completion_tps`
 * attribute is the fallback only when the phase entity is absent and the
 * combined entity is available. Unknown / unavailable and negative readings
 * are skipped; no finite value (or a non-finite sum) ⇒ null.
 */
export function inferencePhaseTotal(
  servers: readonly InferenceServer[],
  phase: InferencePhase,
): number | null {
  let total = 0;
  let sawFinite = false;
  for (const server of servers) {
    const entity = phase === "prefill" ? server.prefillTps : server.decodeTps;
    let value: number | null;
    if (entity !== undefined) {
      value = parseFiniteNumber(entity.state);
    } else {
      const combinedState = server.state.state;
      if (combinedState === "unavailable" || combinedState === "unknown") {
        continue;
      }
      value = parseFiniteNumber(
        server.state.attributes[
          phase === "prefill" ? "prompt_tps" : "completion_tps"
        ],
      );
    }
    if (value === null || value < 0) continue;
    total += value;
    sawFinite = true;
  }
  return sawFinite && Number.isFinite(total) ? total : null;
}

/** The per-server reachability binary suffix → kind + port; the legacy
 * port-less form degrades to kind-only (null when not a server binary). */
export function parseInferenceReachabilitySuffix(suffix: string): {
  kind: string;
  port?: number;
} | null {
  const ported = /^llm_(.+?)_(\d+)$/.exec(suffix);
  if (ported) return { kind: ported[1], port: Number(ported[2]) };
  const bare = /^llm_(.+)$/.exec(suffix);
  return bare ? { kind: bare[1] } : null;
}

/** The served-model-count sensor suffix → kind + port (legacy port-less
 * form included); null when not a count sensor. */
export function parseInferenceModelsSuffix(suffix: string): {
  kind: string;
  port?: number;
} | null {
  const ported = /^llm_(.+?)_(\d+)_models$/.exec(suffix);
  if (ported) return { kind: ported[1], port: Number(ported[2]) };
  const bare = /^llm_(.+)_models$/.exec(suffix);
  return bare ? { kind: bare[1] } : null;
}

export function roleSuffix(uniqueId: string | undefined): string | null {
  if (uniqueId === undefined) return null;
  for (
    let hyphen = uniqueId.indexOf("-");
    hyphen >= 0;
    hyphen = uniqueId.indexOf("-", hyphen + 1)
  ) {
    const rest = uniqueId.slice(hyphen + 1);
    if (ROLE_STARTS.some((start) => rest.startsWith(start))) return rest;
  }
  return null;
}

/** Registry entries belonging to one device (deterministic order). */
export function deviceEntities(
  hass: HassLike,
  deviceId: string,
  registry?: EntityRegistry,
): HaEntityRegistryEntry[] {
  return toArray(registry ?? hass.entities)
    .filter((entry) => entry.device_id === deviceId)
    .sort((a, b) => a.entity_id.localeCompare(b.entity_id));
}

/**
 * Entity ids of the cluster aggregates (`cluster-<uuid>-<suffix>` unique
 * ids), sorted — the cluster picker's filter. Needs the registry (display
 * entries carry no `unique_id`); falls back to `hass.entities` like every
 * other resolver (empty until the fetch lands).
 */
export function clusterEntityIds(
  hass: HassLike | undefined,
  registry?: EntityRegistry,
): string[] {
  if (hass === undefined) return [];
  return toArray(registry ?? hass.entities)
    .filter(
      (entry) =>
        entry.platform === PLATFORM && clusterSuffix(entry.unique_id) !== null,
    )
    .map((entry) => entry.entity_id)
    .sort((a, b) => a.localeCompare(b));
}

/**
 * Device-registry id of one entity — the entity→device bridge of the
 * entity pickers (the picker yields an entity; the card config binds the
 * device). Display entries carry `device_id` (frontend
 * `EntityRegistryDisplayEntry`); unknown entities map to `undefined`.
 */
export function deviceOfEntity(
  hass: HassLike | undefined,
  entityId: string | undefined,
): string | undefined {
  if (hass === undefined || entityId === undefined) return undefined;
  const entities = hass.entities;
  if (Array.isArray(entities)) {
    return (
      entities.find((entry) => entry.entity_id === entityId)?.device_id ??
      undefined
    );
  }
  return entities?.[entityId]?.device_id ?? undefined;
}

/**
 * First entity of one device (deterministic order) — the picker's display
 * seed for an already-configured device.
 */
export function firstDeviceEntity(
  hass: HassLike | undefined,
  deviceId: string | undefined,
  registry?: EntityRegistry,
): string | undefined {
  if (hass === undefined || deviceId === undefined || deviceId === "")
    return undefined;
  return deviceEntities(hass, deviceId, registry)[0]?.entity_id;
}

/**
 * Chart-override candidates for one section of one device, derived from
 * the STATE attributes (device_class / unit) — never hardcoded entity
 * names:
 *
 * - `temperature`: sensors with `device_class: temperature` or a °C/°F
 *   unit.
 * - `clocks`: power/frequency/voltage — `device_class` power, voltage or
 *   frequency, or a W/kW/mW, Hz-family or V/mV unit (the rails' and
 *   clocks' unit families).
 * - `power`: sensors with `device_class: power` or a W/kW/mW unit.
 * - `engines`: `engine_*_load` / `codec_*_utilization` sensors with a %
 *   unit (role/entity-id filtered — never plain percent sensors).
 * - `fan`: `fan`-domain entities plus sensors in RPM or percent (the
 *   pwm-percent convention) — percent deliberately includes load sensors,
   per the section's own percent row.
 * - `inference`: `llm_*_tokens_per_second` rate entities (phase rates
 *   included) with a tok/s unit.
 * - `costs`: the two totals only (`token_savings_total`,
 *   `token_spend_total`).
 *
 * Sorted; empty when the device has nothing fitting (the editor then
 * renders an empty picker; the card keeps the section default).
 */
export function chartCandidates(
  hass: HassLike,
  deviceId: string,
  section: ChartSectionKey,
  registry?: EntityRegistry,
): string[] {
  const POWER_UNITS = /^(w|kw|mw)$/i;
  const FREQ_UNITS = /^(hz|khz|mhz|ghz|thz)$/i;
  const VOLT_UNITS = /^(v|mv|kv)$/i;
  const ENGINES_ENTITY =
    /(?:^|_)(?:engine_[a-z0-9_]+_load|codec_[a-z0-9_]+_utilization)$/i;
  const INFERENCE_ENTITY = /(?:^|_)llm_.+_tokens_per_second$/i;
  // Display entries (hass.entities) update live with entity add/remove;
  // the full registry fills in when the display map has not landed yet.
  // Either arrival/change feeds the picker candidates and invalidates the
  // editor schema cache.
  const entities =
    toArray(hass.entities).length > 0
      ? deviceEntities(hass, deviceId)
      : registry !== undefined
        ? deviceEntities(hass, deviceId, registry)
        : [];
  return entities
    .filter((entry) => {
      const domain = entry.entity_id.split(".")[0];
      const state = hass.states[entry.entity_id];
      const attrs = state?.attributes ?? {};
      const deviceClass = typeof attrs.device_class === "string" ? attrs.device_class : "";
      const unit = typeof attrs.unit_of_measurement === "string" ? attrs.unit_of_measurement : "";
      switch (section) {
        case "temperature":
          return domain === "sensor" && (deviceClass === "temperature" || unit === "°C" || unit === "°F");
        case "clocks":
          return (
            domain === "sensor" &&
            (deviceClass === "power" ||
              deviceClass === "voltage" ||
              deviceClass === "frequency" ||
              POWER_UNITS.test(unit) ||
              FREQ_UNITS.test(unit) ||
              VOLT_UNITS.test(unit))
          );
        case "power":
          return (
            domain === "sensor" &&
            (deviceClass === "power" || POWER_UNITS.test(unit))
          );
        case "engines":
          return (
            domain === "sensor" &&
            unit === "%" &&
            ENGINES_ENTITY.test(entry.entity_id)
          );
        case "fan":
          return domain === "fan" || (domain === "sensor" && (unit === "RPM" || unit === "%"));
        case "inference":
          return (
            domain === "sensor" &&
            unit === "tok/s" &&
            INFERENCE_ENTITY.test(entry.entity_id)
          );
        case "costs":
          // The totals only — the per-token rates sparkline badly
          return (
            domain === "sensor" &&
            /_(token_savings_total|token_spend_total)$/.test(entry.entity_id)
          );
      }
    })
    .map((entry) => entry.entity_id)
    .sort((a, b) => a.localeCompare(b));
}

/**
 * One device by registry id — union-safe over the display shapes
 * (`Record` live map or array), `undefined` when unknown.
 */
export function deviceById(hass: HassLike, deviceId: string): HaDevice | undefined {
  return toArray(hass.devices).find((device) => device.id === deviceId);
}

/** Devices that plausibly host the integration (picker + stub config). */
export function jetsonDevices(hass: HassLike): HaDevice[] {
  const byPlatform = new Set<string>();
  for (const entry of toArray(hass.entities)) {
    if (entry.platform === "jolt" && entry.device_id) {
      byPlatform.add(entry.device_id);
    }
  }
  const namePattern = /jetson|dgx|orin|nano|\bnx\b|agx|thor|spark|nvidia/i;
  return toArray(hass.devices).filter(
    (device) =>
      byPlatform.has(device.id) ||
      namePattern.test(device.name ?? "") ||
      namePattern.test(device.model ?? ""),
  );
}

/**
 * Devices hosting at least one `jolt` entity — the STRICT integration
 * bound (the exact set the native device selector's `filter: {integration}`
 * produced), for the device editor's picker pool. Display entries carry
 * `platform` (frontend `EntityRegistryDisplayEntry`), so this is
 * sync-safe; the registry path only sharpens it.
 */
export function joltDevices(
  hass: HassLike,
  registry?: EntityRegistry,
): HaDevice[] {
  const ids = new Set<string>();
  for (const entry of toArray(registry ?? hass.entities)) {
    if (entry.platform === PLATFORM && entry.device_id) {
      ids.add(entry.device_id);
    }
  }
  return toArray(hass.devices).filter((device) => ids.has(device.id));
}

/**
 * Resolve the card's entity set for one device. Returns `null` only when the
 * device id is unknown to `hass.devices` AND has no entities at all — the
 * card then renders its "device not configured" placeholder.
 */
export function resolveDevice(
  hass: HassLike,
  deviceId: string,
  registry?: EntityRegistry,
): ResolvedDevice | null {
  const devices = toArray(hass.devices);
  const device = devices.find((entry) => entry.id === deviceId);
  const entities = deviceEntities(hass, deviceId, registry);
  if (device === undefined && entities.length === 0) return null;

  const resolved: ResolvedDevice = {
    deviceId,
    device,
    title:
      device?.name_by_user || device?.name || deviceId,
    online: null,
    powerRails: [],
    temperatures: [],
    temperatureScaleC: null,
    fans: [],
    inferenceServers: [],
    ocCounters: [],
    codecUtilization: [],
    engines: [],
  };

  // Side-channels: reachability binaries + model-count sensors + phase
  // rate/total entities, keyed `<kind>:<port>` (legacy port-less entries
  // under bare kind).
  const reachability = new Map<string, HaState>();
  const modelCounts = new Map<string, HaState>();
  const prefillTps = new Map<string, HaState>();
  const decodeTps = new Map<string, HaState>();
  let gpuTemperatureFallback: HaState | undefined;
  let cpuTemperatureFallback: HaState | undefined;
  // Legacy-name cost entity — held aside, `tokenCostLocal` wins
  let legacyTokenCost: HaState | undefined;
  const channelKey = (parsed: { kind: string; port?: number }): string =>
    parsed.port === undefined ? parsed.kind : `${parsed.kind}:${parsed.port}`;

  for (const entry of entities) {
    const state = hass.states[entry.entity_id];
    if (state === undefined) continue; // disabled/removed ⇒ section collapses
    const suffix = roleSuffix(entry.unique_id);
    if (suffix === null) continue; // no role pattern in the unique id
    const domain = entry.entity_id.split(".")[0];
    const S = ENTITY_SUFFIX;

    if (domain === "sensor") {
      if (suffix === S.cpu && !resolved.cpu) resolved.cpu = state;
      else if (suffix === S.cpuFrequency && !resolved.cpuFrequency)
        resolved.cpuFrequency = state;
      else if (suffix === S.cpuGovernor && !resolved.cpuGovernor)
        resolved.cpuGovernor = state;
      else if (suffix === S.gpu && !resolved.gpu) resolved.gpu = state;
      else if (suffix === S.gpuFrequency && !resolved.gpuFrequency)
        resolved.gpuFrequency = state;
      else if (suffix === S.memoryUsed && !resolved.memory)
        resolved.memory = state;
      else if (suffix === S.powerTotal && !resolved.power)
        resolved.power = state;
      else if (
        suffix.startsWith(S.powerRailFamily) &&
        suffix !== S.powerTotal
      )
        resolved.powerRails.push(state);
      else if (suffix.startsWith(S.temperatureFamily)) {
        resolved.temperatures.push(state);
        // The junction zone doubles as the temperature chart default.
        if (suffix === S.temperatureTj) resolved.temperatureTj = state;
        if (suffix === S.temperatureGpu && !resolved.gpuTemperature)
          resolved.gpuTemperature = state;
        else if (suffix === S.temperatureGpuFallback && !gpuTemperatureFallback)
          gpuTemperatureFallback = state;
        if (suffix === S.temperatureCpu && !resolved.cpuTemperature)
          resolved.cpuTemperature = state;
        else if (suffix === S.temperatureCpuFallback && !cpuTemperatureFallback)
          cpuTemperatureFallback = state;
      }
      else if (
        suffix.startsWith(S.fanSpeedFamily) &&
        !resolved.fanSpeed
      )
        resolved.fanSpeed = state;
      else if (suffix === S.uptime && !resolved.uptime) resolved.uptime = state;
      else if (suffix === S.boardHostname && !resolved.hostname)
        resolved.hostname = state;
      else if (suffix === S.boardIp && !resolved.ip) resolved.ip = state;
      else if (suffix === S.boardSystem && !resolved.system)
        resolved.system = state;
      else if (suffix === S.boardJetpack && !resolved.jetpack)
        resolved.jetpack = state;
      else if (suffix === S.boardL4t && !resolved.l4t) resolved.l4t = state;
      else if (
        suffix.startsWith(S.ocCounterFamily) &&
        suffix.endsWith(S.ocCounterTail)
      )
        resolved.ocCounters.push(state);
      else if (
        suffix.startsWith(S.engineFamily) &&
        suffix.endsWith(S.engineTail)
      )
        resolved.engines.push(state);
      else if (
        suffix.startsWith(S.codecFamily) &&
        suffix.endsWith(S.codecTail)
      )
        resolved.codecUtilization.push(state);
      // Inference: per-server tps + the device rollups. The tps
      // family parses kind/port from the suffix — the same registry
      // path as every other section, never assembled entity ids.
      else if (suffix === S.energy && !resolved.energy)
        resolved.energy = state;
      else if (suffix === S.externalEnergy && !resolved.externalEnergy)
        resolved.externalEnergy = state;
      else if (suffix === S.totalEnergyCost && !resolved.totalEnergyCost)
        resolved.totalEnergyCost = state;
      else if (suffix === S.joulesPerToken && !resolved.joulesPerToken)
        resolved.joulesPerToken = state;
      else if (suffix === S.tokenCostLocal && !resolved.tokenCostLocal)
        resolved.tokenCostLocal = state;
      else if (
        suffix === S.tokenCostOwnedLegacy &&
        !resolved.tokenCostLocal &&
        legacyTokenCost === undefined
      )
        legacyTokenCost = state;
      else if (suffix === S.tokenCostCloud && !resolved.tokenCostCloud)
        resolved.tokenCostCloud = state;
      else if (suffix === S.tokenSavingsRate && !resolved.tokenSavingsRate)
        resolved.tokenSavingsRate = state;
      else if (suffix === S.tokenSavingsTotal && !resolved.tokenSavingsTotal)
        resolved.tokenSavingsTotal = state;
      else if (suffix === S.tokenSpendTotal && !resolved.tokenSpendTotal)
        resolved.tokenSpendTotal = state;
      else if (suffix.startsWith(S.llmFamily)) {
        const server = parseInferenceSuffix(suffix);
        if (server !== null)
          resolved.inferenceServers.push({ ...server, state });
        else {
          const phase = parseInferencePhaseSuffix(suffix);
          if (phase !== null) {
            // Only the phase RATE feeds the hero total; lifetime totals
            // are parsed by the helper for its own contract but unused.
            if (phase.metric === "tps") {
              const key = channelKey(phase);
              const target =
                phase.phase === "prefill" ? prefillTps : decodeTps;
              if (!target.has(key)) target.set(key, state);
            }
          } else {
            const models = parseInferenceModelsSuffix(suffix);
            if (models !== null) modelCounts.set(channelKey(models), state);
          }
        }
      }
    } else if (domain === "switch") {
      if (suffix === S.jetsonClocksSwitch && !resolved.jetsonClocksSwitch)
        resolved.jetsonClocksSwitch = state;
    } else if (domain === "binary_sensor") {
      if (suffix === S.agentConnected && !resolved.agentConnected)
        resolved.agentConnected = state;
      else if (suffix === S.throttleActive && !resolved.throttleActive)
        resolved.throttleActive = state;
      else if (suffix.startsWith(S.llmFamily)) {
        const reach = parseInferenceReachabilitySuffix(suffix);
        if (reach !== null) reachability.set(channelKey(reach), state);
      }
    } else if (domain === "fan") {
      if (suffix === S.fanSingle || suffix.startsWith(S.fanFamily)) {
        resolved.fans.push(state);
        if (!resolved.fan) resolved.fan = state;
      }
    } else if (domain === "select") {
      if (suffix === S.powerMode && !resolved.powerMode)
        resolved.powerMode = state;
      else if (suffix === S.gpuClock && !resolved.gpuClockSelect)
        resolved.gpuClockSelect = state;
    } else if (domain === "button") {
      if (suffix === S.dropCache && !resolved.dropCache)
        resolved.dropCache = state;
      else if (suffix === S.restart && !resolved.restart) resolved.restart = state;
      else if (suffix === S.shutdown && !resolved.shutdown)
        resolved.shutdown = state;
      else if (suffix === S.suspend && !resolved.suspend) resolved.suspend = state;
    }
  }

  if (resolved.agentConnected !== undefined) {
    resolved.online =
      resolved.agentConnected.state === "on"
        ? true
        : resolved.agentConnected.state === "off"
          ? false
          : null;
  }
  // The legacy cost suffix applies only when no `token_cost_local`
  // entity was resolved
  resolved.tokenCostLocal ??= legacyTokenCost;

  // Temperature role fallbacks (primary suffix wins wherever it appears).
  if (!resolved.gpuTemperature && gpuTemperatureFallback !== undefined) {
    resolved.gpuTemperature = gpuTemperatureFallback;
  }
  if (!resolved.cpuTemperature && cpuTemperatureFallback !== undefined) {
    resolved.cpuTemperature = cpuTemperatureFallback;
    resolved.cpuTemperatureSource = "soc";
  } else if (resolved.cpuTemperature !== undefined) {
    resolved.cpuTemperatureSource = "cpu";
  }

  // Per-device temperature bar scale: the highest finite positive thermal
  // limit attr across every resolved temperature entity (null when absent).
  let scaleC: number | null = null;
  for (const entity of resolved.temperatures) {
    for (const key of ["max_temp_c", "crit_temp_c"]) {
      const value = parseFiniteNumber(entity.attributes[key]);
      if (value !== null && value > 0 && (scaleC === null || value > scaleC)) {
        scaleC = value;
      }
    }
  }
  resolved.temperatureScaleC = scaleC;

  // attach the side-channels — the ported entry wins over the legacy
  // port-less one; absence leaves the fields undefined (defensive). Phase
  // entities always carry a numeric port (`parseInferencePhaseSuffix`), so
  // they key only by `<kind>:<port>` — no bare-kind fallback.
  for (const server of resolved.inferenceServers) {
    const key = `${server.kind}:${server.port}`;
    server.reachability =
      reachability.get(key) ?? reachability.get(server.kind);
    server.modelsCount =
      modelCounts.get(key) ?? modelCounts.get(server.kind);
    server.prefillTps = prefillTps.get(key);
    server.decodeTps = decodeTps.get(key);
  }

  // stable row order: kind asc, then port
  resolved.inferenceServers.sort(
    (a, b) => a.kind.localeCompare(b.kind) || a.port - b.port,
  );

  return resolved;
}

// ------------------------------------------------------------ cluster view --

/**
 * Extract the entity-role suffix from a cluster entity's unique id
 * (`cluster-<uuid36>-<suffix>`). Returns null for anything else — cluster
 * entities are identified by unique id, never by (rename-volatile) names.
 */
export function clusterSuffix(
  uniqueId: string | undefined,
): string | null {
  if (uniqueId === undefined || !uniqueId.startsWith(CLUSTER_UNIQUE_PREFIX)) {
    return null;
  }
  const rest = uniqueId.slice(CLUSTER_UNIQUE_PREFIX.length);
  if (rest.length <= CLUSTER_UUID_LENGTH + 1) return null;
  if (rest[CLUSTER_UUID_LENGTH] !== "-") return null;
  return rest.slice(CLUSTER_UUID_LENGTH + 1);
}

/** Devices that host a confirmed cluster (the cluster card's picker). */
export function clusterDevices(
  hass: HassLike,
  registry?: EntityRegistry,
): HaDevice[] {
  const clusterIds = new Set<string>();
  for (const entry of toArray(registry ?? hass.entities)) {
    if (
      entry.platform === PLATFORM &&
      entry.device_id !== undefined &&
      entry.device_id !== null &&
      clusterSuffix(entry.unique_id) !== null
    ) {
      clusterIds.add(entry.device_id);
    }
  }
  if (registry === undefined) {
    // Sync fallback for the display-shape entity map (`hass.entities`
    // entries carry NO unique_id — frontend EntityRegistryDisplayEntry):
    // the membership link. `via_device_id` is registry-written on every
    // member (cluster.py) and survives on the full device entries of
    // `hass.devices`, so a jolt device routed via another jolt device
    // proves the target is its cluster — the card-picker stub's only
    // synchronous signal.
    const jolt = new Set(
      joltDevices(hass).map((device) => device.id),
    );
    for (const device of toArray(hass.devices)) {
      const via = device.via_device_id;
      if (
        via !== undefined &&
        via !== null &&
        via !== device.id &&
        jolt.has(device.id) &&
        jolt.has(via)
      ) {
        clusterIds.add(via);
      }
    }
  }
  return toArray(hass.devices).filter(
    (device) => clusterIds.has(device.id),
  );
}

/**
 * Resolve the cluster card's view for one cluster device. Returns `null`
 * only when the id is unknown to `hass.devices` AND hosts no entities — the
 * card then renders its placeholder. Members come from the `via_device`
 * links; every missing entity simply collapses its section.
 */
export function resolveCluster(
  hass: HassLike,
  clusterDeviceId: string,
  registry?: EntityRegistry,
): ResolvedCluster | null {
  const devices = toArray(hass.devices);
  const device = devices.find((entry) => entry.id === clusterDeviceId);
  const entities = deviceEntities(hass, clusterDeviceId, registry);
  if (device === undefined && entities.length === 0) return null;

  const resolved: ResolvedCluster = {
    clusterDeviceId,
    device,
    title: device?.name_by_user || device?.name || clusterDeviceId,
    members: [],
  };

  for (const entry of entities) {
    const state = hass.states[entry.entity_id];
    if (state === undefined) continue; // disabled/removed ⇒ section collapses
    const suffix = clusterSuffix(entry.unique_id);
    if (suffix === null) continue;
    const domain = entry.entity_id.split(".")[0];
    const S = CLUSTER_SUFFIX;

    if (domain === "sensor") {
      if (suffix === S.cpu && !resolved.cpu) resolved.cpu = state;
      else if (suffix === S.gpu && !resolved.gpu) resolved.gpu = state;
      else if (suffix === S.memoryUsed && !resolved.memory)
        resolved.memory = state;
      else if (suffix === S.powerTotal && !resolved.power)
        resolved.power = state;
      else if (suffix === S.power && !resolved.gpuPower)
        resolved.gpuPower = state;
      else if (suffix === S.powerCpu && !resolved.cpuPower)
        resolved.cpuPower = state;
      else if (
        suffix === S.gpuTemperature &&
        !resolved.gpuTemperature
      )
        resolved.gpuTemperature = state;
      else if (
        suffix === S.cpuTemperature &&
        !resolved.cpuTemperature
      )
        resolved.cpuTemperature = state;
      else if (suffix === S.maxTemperature && !resolved.maxTemperature)
        resolved.maxTemperature = state;
      else if (suffix === S.fanRpm && !resolved.fanRpm)
        resolved.fanRpm = state;
      else if (suffix === S.fanPercent && !resolved.fanPercent)
        resolved.fanPercent = state;
      else if (suffix === S.interconnectSpeed && !resolved.interconnectSpeed)
        resolved.interconnectSpeed = state;
      else if (suffix === S.membersDataRate && !resolved.membersDataRate)
        resolved.membersDataRate = state;
      else if (suffix === S.membersOnline && !resolved.membersOnline)
        resolved.membersOnline = state;
      else if (suffix === S.interconnect && !resolved.interconnect)
        resolved.interconnect = state;
    } else if (domain === "button") {
      if (suffix === "restart" && !resolved.restart) resolved.restart = state;
      else if (suffix === "shutdown" && !resolved.shutdown)
        resolved.shutdown = state;
      else if (suffix === "suspend" && !resolved.suspend)
        resolved.suspend = state;
    } else if (
      domain === "binary_sensor" &&
      suffix === S.degraded &&
      !resolved.degraded
    ) {
      resolved.degraded = state;
    }
  }

  // Member chips: every device routed via this cluster device, in a stable
  // (title) order. The anchor prefers `agent_connected` (the availability
  // entity) and falls back to the first registered entity.
  resolved.members = devices
    .filter((candidate) => candidate.via_device_id === clusterDeviceId)
    .map((candidate) => {
      const member = resolveDevice(hass, candidate.id, registry);
      const anchor =
        member?.agentConnected?.entity_id ??
        deviceEntities(hass, candidate.id, registry)[0]?.entity_id;
      return {
        deviceId: candidate.id,
        title:
          member?.title ??
          (candidate.name_by_user || candidate.name || candidate.id),
        online: member?.online ?? null,
        moreInfoEntity: anchor,
        power: member?.power,
        gpuClock: member?.gpuClockSelect,
        hostname: member?.hostname?.state,
        dropCache: member?.dropCache,
        inferenceServers: member?.inferenceServers ?? [],
      };
    })
    .sort((a, b) => a.title.localeCompare(b.title));

  return resolved;
}
