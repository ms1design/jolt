/**
 * Editor-shared primitives for the jolt card editors (`editor.ts`,
 * `cluster-editor.ts`) — the mirror-image half of `card-ui.ts` (which
 * serves the cards). Everything here is editor-only: label tables, the
 * native-selector option ladders, the canonical visibility projection and
 * the CR guards both editors must honor identically.
 *
 * NOTHING in here renders — the editors keep their own `ha-form` wiring;
 * these are the pure functions/tables the forms parameterize with.
 */

// -- labels ----------------------------------------------------------------

/**
 * The merged computeLabel table (doc: "Returns the label of a field.").
 * One table for BOTH editors — the key spaces overlap by design (the
 * hero/panel keys mean the same thing on both cards).
 */
export const FIELD_LABELS: Record<string, string> = {
  device: "Jetson device",
  cluster: "Cluster device",
  name: "Name override",
  accent: "Accent color",
  cpu: "CPU",
  gpu: "GPU",
  memory: "Memory",
  power: "Power",
  temperature: "Temperature",
  clocks: "CPU & GPU clocks",
  fan: "Fan & Cooling",
  inference: "Inference",
  costs: "Costs",
  network: "Network",
  diagnostics: "Diagnostics",
  engines: "Engines",
  members: "Members",
  stats: "Hero style",
  variant: "Header Details",
  header: "Header Variant",
  gauges: "Hero stats shown",
  gpu_temp: "GPU temperature",
  cpu_temp: "CPU temperature",
  prefill: "Prefill tok/s",
  decode: "Decode tok/s",
  sections: "Sections shown",
  chart_temperature: "Temperature chart",
  chart_temperature_entity: "Temperature source",
  chart_temperature_hours: "Temperature range",
  chart_clocks: "CPU & GPU clocks chart",
  chart_clocks_entity: "CPU & GPU clocks source",
  chart_clocks_hours: "CPU & GPU clocks range",
  chart_power: "Power chart",
  chart_power_entity: "Power source",
  chart_power_hours: "Power range",
  chart_engines: "Engines chart",
  chart_engines_entity: "Engines source",
  chart_engines_hours: "Engines range",
  chart_fan: "Fan & Cooling chart",
  chart_fan_entity: "Fan & Cooling source",
  chart_fan_hours: "Fan & Cooling range",
  chart_inference: "Inference chart",
  chart_inference_entity: "Inference source",
  chart_inference_hours: "Inference range",
  chart_costs: "Costs chart",
  chart_costs_entity: "Costs source",
  chart_costs_hours: "Costs range",
  charts: "Section charts",
  image_plate: "Device image plate",
};

export function computeLabel(schema: { name?: string }): string {
  return (
    (schema.name !== undefined && FIELD_LABELS[schema.name]) || schema.name || ""
  );
}

/** Shared helper copy — the multi-select semantics are editor-wide. */
export const HELPER_TEXTS = {
  gauges: "Order follows the selection; unselected stats hide",
  sections: "Only listed sections render (still gated on data existing)",
} as const;

/** The visibility multi-selects' label rows (shared FIELD_LABELS), with
 * per-context overrides — the same key can need a different label per
 * surface (device hero `fan` = "Fan", the section = "Fan & Cooling"). */
export const heroOptions = (
  keys: readonly string[],
  overrides: Record<string, string> = {},
) =>
  keys.map((key) => ({
    value: key,
    label: overrides[key] ?? FIELD_LABELS[key] ?? key,
  }));

// -- selector option ladders ------------------------------------------------

/** Hero-style labels; every hero renders real circles (shared `renderHero`). */
export const STATS_LABELS: Record<string, string> = {
  none: "None",
  bars: "Bars",
  circles: "Circles",
  chips: "Chips",
};

export const HERO_STATS_OPTIONS = (
  ["none", "bars", "circles", "chips"] as const
).map((key) => ({ value: key, label: STATS_LABELS[key] }));

/** Hero-layout options: the label names the layout, the config key
 * stays `header`. */
export const HEADER_OPTIONS = [
  { value: "left", label: "Left" },
  { value: "center", label: "Center" },
] as const;

// -- canonical visibility projection ----------------------------------------

/**
 * The multi-select load arm, shared: an ARRAY config IS the selection
 * (deduped, pruned to known keys — order-bearing); the legacy map is
 * visibility-only. When `defaultKeys` is passed (hero gauges), absent
 * config/map keys default to that set and remaining keys are opt-in via
 * `true`; otherwise (sections) absent keys stay visible in canonical order.
 * Serves `gauges` AND `sections` on both editors.
 */
export function selectionFromConfig(
  keys: readonly string[],
  value: string[] | Record<string, boolean | undefined> | undefined,
  defaultKeys?: readonly string[],
): string[] {
  if (Array.isArray(value)) {
    return [...new Set(value)].filter((key) => keys.includes(key));
  }
  const map = value as Record<string, boolean | undefined> | undefined;
  if (defaultKeys === undefined) {
    return keys.filter((key) => map?.[key] !== false);
  }
  const defaults = defaultKeys.filter(
    (key) => keys.includes(key) && map?.[key] !== false,
  );
  const extras = keys.filter(
    (key) => !defaultKeys.includes(key) && map?.[key] === true,
  );
  return [...defaults, ...extras];
}

/** The multi-select write arm: prune to known keys, preserve order. */
export function canonicalSelection(
  keys: readonly string[],
  value: unknown,
): string[] {
  return (Array.isArray(value) ? value : []).filter((key) =>
    keys.includes(key),
  );
}

// -- CR guards (identical on both editors) ----------------------------------

/**
 * Strip legacy keys the editors never write, returning the mutable rest
 * (the callers spread their patch onto it). Typed loose ON PURPOSE: each
 * editor passes its own config shape and casts the rest back.
 */
export function withoutLegacyKeys(
  config: Record<string, unknown>,
  keys: readonly string[],
): Record<string, unknown> {
  const rest: Record<string, unknown> = { ...config };
  for (const key of keys) delete rest[key];
  return rest;
}

/**
 * The header center-only emit rule, shared: `center` writes the key;
 * `left` (or anything else) emits NOTHING — and the caller must also
 * strip a header key arriving from YAML, or the `{...old,...patch}`
 * merge resurrects the stale value (center→left would no-op).
 */
export function headerPatch(header: unknown): { header: "center" } | Record<string, never> {
  return header === "center" ? { header: "center" as const } : {};
}

/** Strip a stale `header` key in place (the left-arm of `headerPatch`). */
export function stripHeader(config: Record<string, unknown>): void {
  delete config.header;
}
