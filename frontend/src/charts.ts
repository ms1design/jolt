/**
 * Per-section history sparklines: config resolution, HA history
 * response parsing and the 24h fetch. Pure functions — the card owns the
 * cache/refresh cadence.
 *
 * Data source: `hass.callApi("GET", /history/period/<ISOstart>
 * ?filter_entity_id=<id>&minimal_response&no_attributes)` — the recorder's
 * 24h window for ONE entity. `minimal_response` shrinks every point after
 * the first to a `[state, last_updated]` tuple; both shapes parse here.
 */

import type { ChartSectionKey } from "./const";
import { parseFiniteNumber } from "./format";
import type { ResolvedDevice } from "./ha-data";
import type { HaState, HassLike } from "./types";

/** First role with a measured (finite numeric) state — skips unavailable /
 * unknown roles so a default chart never points at an empty role. */
function firstMeasured(states: readonly HaState[]): HaState | undefined {
  return states.find((state) => parseFiniteNumber(state.state) !== null);
}

export interface ChartResolution {
  /** The entity to chart; null ⇒ no chart (config off / nothing to map). */
  entityId: string | null;
  /** How the entity was chosen (test + label hook). */
  source: "default" | "override" | "off";
}

/** The default sensor per section — resolved from live roles, never ids. */
export function defaultChartEntity(
  section: ChartSectionKey,
  resolved: ResolvedDevice,
): string | undefined {
  switch (section) {
    case "temperature":
      // The junction zone (role suffix `temperature_tj`) when the board
      // serves it, else the first zone.
      return (
        resolved.temperatureTj?.entity_id ?? resolved.temperatures[0]?.entity_id
      );
    case "clocks":
      return resolved.power?.entity_id; // power_total role
    case "power":
      return resolved.power?.entity_id; // power_total role
    case "engines":
      // First engine load with a measured state, else the first measured
      // codec block (unavailable/unknown roles are skipped).
      return (
        firstMeasured(resolved.engines)?.entity_id ??
        firstMeasured(resolved.codecUtilization)?.entity_id
      );
    case "fan":
      return resolved.fanSpeed?.entity_id; // fan_speed role
    case "inference":
      // First measured inference server's combined tok/s state (unknown /
      // unavailable servers are skipped, matching the engines default).
      return firstMeasured(
        resolved.inferenceServers.map((server) => server.state),
      )?.entity_id;
    case "costs":
      // The accrued-savings total — the section's headline series
      return resolved.tokenSavingsTotal?.entity_id;
  }
}

/**
 * Chart entity for one section: explicit override (validated against the
 * device — a foreign id falls back to the default, warned once), the
 * section default when `true`, or none.
 */
export function resolveChart(
  section: ChartSectionKey,
  config: boolean | string | undefined,
  resolved: ResolvedDevice,
  deviceEntity: (entityId: string) => boolean,
  warn: (message: string) => void = () => {},
): ChartResolution {
  if (config === false || config === undefined) {
    return { entityId: null, source: "off" };
  }
  if (typeof config === "string" && config !== "") {
    if (deviceEntity(config)) {
      return { entityId: config, source: "override" };
    }
    warn(
      `jolt-card: charts.${section} override "${config}" is not an entity of this device — using the default`,
    );
  }
  const fallback = defaultChartEntity(section, resolved);
  return fallback
    ? { entityId: fallback, source: "default" }
    : { entityId: null, source: "off" };
}

/** One history point: seconds-epoch + numeric value. */
export interface ChartPoint {
  t: number;
  v: number;
}

/** Sorted series we already validated (parse/decimate output), avoiding a
 * per-pointermove monotonic scan on full-density series. */
const sortedSeries = new WeakSet<readonly ChartPoint[]>();

function isNonDecreasing(points: readonly ChartPoint[]): boolean {
  for (let i = 1; i < points.length; i++) {
    if (points[i]!.t < points[i - 1]!.t) return false;
  }
  return true;
}

function nearestLinear(
  points: readonly ChartPoint[],
  target: number,
): { index: number; point: ChartPoint } {
  let bestIndex = 0;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (let i = 0; i < points.length; i++) {
    const distance = Math.abs(points[i]!.t - target);
    if (distance < bestDistance) {
      bestDistance = distance;
      bestIndex = i;
    }
  }
  return { index: bestIndex, point: points[bestIndex]! };
}

/**
 * Nearest chart point to an x-fraction (0..1, clamped) of the window.
 * Time is the x-axis, so the search is by timestamp distance — uneven
 * recorder gaps stay honest. Binary search over chronological points
 * (full-density series stay cheap); non-monotonic input falls back to the
 * linear scan. Ties resolve to the earlier point; empty input returns null.
 * Pure for the hover/keyboard readout.
 */
export function nearestChartPoint(
  points: readonly ChartPoint[],
  xFraction: number,
): { index: number; point: ChartPoint } | null {
  if (points.length === 0) return null;
  const fraction = Number.isFinite(xFraction)
    ? Math.min(1, Math.max(0, xFraction))
    : 0;
  if (points.length === 1) return { index: 0, point: points[0]! };
  const t0 = points[0]!.t;
  const t1 = points[points.length - 1]!.t;
  const target = t0 + fraction * (t1 - t0);
  if (!sortedSeries.has(points)) {
    if (!isNonDecreasing(points)) return nearestLinear(points, target);
    sortedSeries.add(points);
  }
  // Lower bound: first index with t >= target (first duplicate on equality).
  let lo = 0;
  let hi = points.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (points[mid]!.t < target) lo = mid + 1;
    else hi = mid;
  }
  const upper = lo;
  if (upper === 0) return { index: 0, point: points[0]! };
  const lower = upper - 1;
  const upperDistance = Math.abs(points[upper]!.t - target);
  const lowerDistance = Math.abs(points[lower]!.t - target);
  let best = lowerDistance <= upperDistance ? lower : upper;
  // Duplicate timestamps: resolve to the earliest index with that timestamp.
  const bestT = points[best]!.t;
  while (best > 0 && points[best - 1]!.t === bestT) best--;
  return { index: best, point: points[best]! };
}

/** Parse one history record (object or minimal-response tuple). */
function parseRecord(record: unknown): { t: number; v: number } | null {
  let state: unknown;
  let stamp: unknown;
  if (Array.isArray(record)) {
    [state, stamp] = record;
  } else if (typeof record === "object" && record !== null) {
    const row = record as Record<string, unknown>;
    state = row.state;
    stamp = row.last_updated ?? row.last_changed;
  } else {
    return null;
  }
  const value = parseFiniteNumber(state);
  const time = Date.parse(typeof stamp === "string" ? stamp : "");
  if (value === null || Number.isNaN(time)) return null;
  return { t: Math.floor(time / 1000), v: value };
}

/**
 * Parse a `/history/period` response for one entity → chronological
 * numeric points. Anything unparseable is skipped; [] ⇒ honest-empty.
 */
export function parseHistory(response: unknown): ChartPoint[] {
  const series = Array.isArray(response) ? response[0] : undefined;
  if (!Array.isArray(series)) return [];
  const points = series
    .map(parseRecord)
    .filter((point): point is ChartPoint => point !== null);
  points.sort((a, b) => a.t - b.t);
  sortedSeries.add(points);
  return points;
}

/** The 24h-window ISO stamp for the history URL. */
export function windowStart(hours: number, now: Date = new Date()): string {
  return new Date(now.getTime() - hours * 3600 * 1000).toISOString();
}

/** Build the history request path (filter/minimal/no-attributes).
 * No leading slash: `hass.callApi` concatenates onto `…/api/` itself —
 * a leading slash produces `/api//history`, which 404s. */
export function historyPath(entityId: string, hours: number = 24, now: Date = new Date()): string {
  return `history/period/${windowStart(hours, now)}?filter_entity_id=${encodeURIComponent(
    entityId,
  )}&minimal_response&no_attributes`;
}

/** Chart range choices (hours) — the editor's 1h…7d ladder. */
export const CHART_HOUR_CHOICES = [1, 6, 24, 72, 168] as const;
export const DEFAULT_CHART_HOURS = 24;

/** ── Chart density ─────────────────────────────────────────────────
 * The recorder stores the 2 s agent push (1 s opt-in) — tens of thousands of
 * points per window — and plotting them 1:1 into a ~100-unit viewBox
 * is ink soup. Native HA plots per-pixel buckets; so do we: the card
 * decimates to a point BUDGET with min-max pairing (peaks survive),
 * time-bucketed so irregular gaps stay honest. User-selectable, sane
 * capped; `full` is the escape hatch (raw, the pre-density look). */
export const CHART_DENSITY_POINTS = {
  low: 60,
  balanced: 150,
  high: 300,
  full: Number.POSITIVE_INFINITY,
} as const;
export type ChartDensity = keyof typeof CHART_DENSITY_POINTS;
export const CHART_DENSITY_KEYS = Object.keys(
  CHART_DENSITY_POINTS,
) as ChartDensity[];
export const DEFAULT_CHART_DENSITY: ChartDensity = "balanced";

export function normalizeDensity(value: unknown): ChartDensity {
  return typeof value === "string" && value in CHART_DENSITY_POINTS
    ? (value as ChartDensity)
    : DEFAULT_CHART_DENSITY;
}

/**
 * Time-bucketed min-max decimation. The window splits into
 * `ceil(maxPoints / 2)` equal time buckets; each contributes its min and
 * max point (chronological), so peaks and dips survive any zoom while
 * the output never exceeds `maxPoints`. ≤`maxPoints` input passes
 * through untouched; the first/last points always ride along.
 */
export function decimatePoints(
  points: readonly ChartPoint[],
  maxPoints: number,
): ChartPoint[] {
  if (points.length <= maxPoints) return [...points];
  // two slots reserved for the window edges (always included)
  const bucketCount = Math.max(1, Math.floor((maxPoints - 2) / 2));
  const t0 = points[0]!.t;
  const t1 = points[points.length - 1]!.t;
  const span = Math.max(1, t1 - t0);
  const mins = new Array<ChartPoint | undefined>(bucketCount);
  const maxs = new Array<ChartPoint | undefined>(bucketCount);
  for (const p of points) {
    const b = Math.min(
      bucketCount - 1,
      Math.floor(((p.t - t0) / span) * bucketCount),
    );
    const min = mins[b];
    if (min === undefined || p.v < min.v) mins[b] = p;
    const max = maxs[b];
    if (max === undefined || p.v > max.v) maxs[b] = p;
  }
  const out: ChartPoint[] = [];
  for (let b = 0; b < bucketCount; b++) {
    const min = mins[b];
    const max = maxs[b];
    if (min === undefined) continue; // empty bucket (sparse gaps)
    out.push(min);
    if (max !== undefined && max !== min) out.push(max);
  }
  // the window edges always ride - the path must span the full range
  const first = points[0]!;
  const last = points[points.length - 1]!;
  if (!out.includes(first)) out.push(first);
  if (!out.includes(last)) out.push(last);
  // min/max of a bucket may invert time order — the path needs chrono
  out.sort((a, b) => a.t - b.t);
  sortedSeries.add(out);
  return out;
}

/** Canonical normalized chart config. */
export interface NormalizedChart {
  enabled: boolean;
  entity?: string;
  hours: number;
}

/**
 * Normalize ANY accepted chart value into the canonical shape:
 * `false`/absent ⇒ off; `true` ⇒ default sensor, 24h; string ⇒ legacy
 * entity override; object ⇒ canonical (any positive finite `hours`
 * passes; the editor offers the five stops).
 */
export function normalizeChart(
  value:
    | boolean
    | string
    | { enabled?: boolean; entity?: string; hours?: number }
    | null
    | undefined,
): NormalizedChart | null {
  // `charts: {temperature:}`-style nulls are legal YAML —
  // disabled, exactly like false/absent. Without this
  // guard the object branch dereferences `null.enabled` and crashes the
  // card render AND the editor's formData.
  if (value === null || value === undefined || value === false) return null;
  if (value === true) return { enabled: true, hours: DEFAULT_CHART_HOURS };
  if (typeof value === "string") {
    return value === ""
      ? { enabled: true, hours: DEFAULT_CHART_HOURS }
      : { enabled: true, entity: value, hours: DEFAULT_CHART_HOURS };
  }
  if (typeof value === "object") {
    if (value.enabled === false) return null;
    const hours =
      typeof value.hours === "number" && Number.isFinite(value.hours) && value.hours > 0
        ? value.hours
        : DEFAULT_CHART_HOURS;
    return {
      enabled: true,
      entity: typeof value.entity === "string" && value.entity !== "" ? value.entity : undefined,
      hours,
    };
  }
  return null;
}

/** Fetch + parse one entity's history window; null when the surface misses. */
export async function fetchHistory(
  hass: HassLike,
  entityId: string,
  hours: number = DEFAULT_CHART_HOURS,
): Promise<ChartPoint[] | null> {
  if (hass.callApi === undefined) return null;
  try {
    return parseHistory(await hass.callApi("GET", historyPath(entityId, hours)));
  } catch {
    return null; // recorder hiccup ⇒ empty state, never a card error
  }
}
