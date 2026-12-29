/**
 * Display-side exponential smoothing.
 *
 * The 2 s telemetry stream (1 s floor opt-in) carries honest jtop noise; the CPU % readout
 * visibly sawtooths. This module smooths the RENDERED value only — entity
 * states, attributes, history and the recorder stay raw.
 *
 * Chains are keyed by entity id so multiple devices/cards never share
 * state. The first sample seeds the chain (no fake ramp-up on load); a
 * gap longer than WINDOW_MS or an unparseable state resets it.
 */

/** One render-EMA chain entry: last smoothed value + its sample time. */
interface EmaState {
  value: number;
  at: number;
}

/** Chains keyed by an opaque stable per-metric key (`<deviceId>:<metric>`)
 * — known even when the entity is missing, so the missing-branch can clear.
 * Two cards on one device must smooth identically; the map is bounded by
 * the distinct device metrics ever rendered (a handful per device). */
const chains = new Map<string, EmaState>();

/** Gaps longer than this reset the chain — no smoothing across outages. */
export const EMA_WINDOW_MS = 10_000;

/** Classic exponential average; alpha = the new sample's weight. */
export function ema(prev: number, next: number, alpha: number): number {
  return prev + (next - prev) * alpha;
}

/** Drop every chain (test hook; also the natural reset on reconnect). */
export function resetEmaChains(): void {
  chains.clear();
}

/** Drop one chain — the caller's absent/unavailable path. */
export function dropEma(key: string): void {
  chains.delete(key);
}

/**
 * Advance the chain `key` with one raw sample and return the value to
 * RENDER. Seeds on the first sample or after a >10 s gap (stale-proof);
`null`/non-finite clears the chain and returns null — the caller renders
 * its own absent-value marker.
 *
 * The chain advances per render: a UI-only re-render with an unchanged
 * state re-samples the same value and nudges the average — benign, and
 * state pushes are the 1/s norm the constant is tuned for.
 */
export function emaSample(
  key: string,
  raw: number | null,
  alpha: number,
  now: number = Date.now(),
): number | null {
  if (raw === null || !Number.isFinite(raw)) {
    chains.delete(key);
    return null;
  }
  const prev = chains.get(key);
  if (prev === undefined || now - prev.at > EMA_WINDOW_MS) {
    chains.set(key, { value: raw, at: now });
    return raw;
  }
  const value = ema(prev.value, raw, alpha);
  chains.set(key, { value, at: now });
  return value;
}
