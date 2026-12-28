/**
 * Small formatting helpers (pure, unit-testable).
 */

import { MAX_TITLE_CHARS } from "./const";

/** A registry attribute as a finite number, else null. */
export function numAttr(attributes: Record<string, unknown>, key: string): number | null {
  const value = attributes[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * Parse a HA state/attribute value as a finite number, else null.
 * Rejects null/undefined/empty/whitespace strings, booleans and non-finite
 * values instead of letting `Number("")`/`Number(null)` coerce to 0.
 */
export function parseFiniteNumber(value: unknown): number | null {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (trimmed === "") return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Truncate for single-line display with an ellipsis. */
export function truncate(text: string, max: number = MAX_TITLE_CHARS): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** Display-only deployment suffixes stripped from legacy model payloads
 * (mirrors the integration's `strip_display_suffixes`). */
const DISPLAY_SUFFIX_RE = /(?:[-_.](?:derisked|abliterated))+$/i;

/**
 * User-facing model name for display only: prefer a non-empty backend
 * `display_name`, else fall back to the identity with repeated trailing
 * `-DERISKED`/`-ABLITERATED` deployment suffixes removed (case-insensitive),
 * preserving the remaining name, case, and trimmed whitespace. Identity,
 * pricing, matching, and sorting keys must never be derived from this.
 */
export function modelDisplayName(identity: string, displayName?: unknown): string {
  if (typeof displayName === "string") {
    const trimmed = displayName.trim();
    if (trimmed !== "") return trimmed;
  }
  const text = identity.trim();
  if (text === "") return "";
  const match = DISPLAY_SUFFIX_RE.exec(text);
  if (match !== null && match.index > 0) {
    return text.slice(0, match.index).trimEnd();
  }
  return text;
}

/** Percent → "87%" (rounded to integer). */
export function fmtPercent(value: number | null): string {
  if (value === null) return "—";
  return `${Math.round(value)}%`;
}

/** MiB → "21.3/32 G"-style pair. */
/** Memory pair → "232.1G/243.4G" — GiB in, GiB out (the entity contract:
 * sensor state and `total_gib` attr are GiB; no division here). */
export function fmtMemory(usedGiB: number | null, totalGiB: number | null): string {
  if (usedGiB === null && totalGiB === null) return "—";
  const gib = (gib: number | null): string =>
    gib === null ? "—" : `${gib.toFixed(1)}G`;
  return `${gib(usedGiB)}/${gib(totalGiB)}`;
}

/** Watts → "38 W". */
export function fmtWatts(value: number | null): string {
  return value === null ? "—" : `${Math.round(value)} W`;
}

/** Celsius → "52 °C". */
export function fmtTemp(value: number | null): string {
  return value === null ? "—" : `${Math.round(value)} °C`;
}

/** Compact token count — "1.2M" / "300K" / "94.5K" / "712"; the caller
 * guards finiteness/sign. */
export function fmtCompact(value: number): string {
  if (value >= 1e6) return `${(value / 1e6).toFixed(1)}M`;
  if (value >= 1e5) return `${Math.round(value / 1e3)}K`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}K`;
  return `${Math.round(value)}`;
}

/** Per-currency symbol placement — prefix is the exception-free
 * default; the suffix set follows each locale's convention. A code with
 * no entry renders the RAW CODE as a suffix (never a wrong-side symbol).
 * Source of the code: the sensor's `unit_of_measurement` leading token,
 * else the hub config. */
export interface CurrencyEntry {
  symbol: string;
  suffix?: boolean;
}

export const CURRENCIES: Record<string, CurrencyEntry> = {
  // symbol-before amount
  USD: { symbol: "$" },
  EUR: { symbol: "\u20ac" },
  GBP: { symbol: "\u00a3" },
  JPY: { symbol: "\u00a5" },
  CNY: { symbol: "\u00a5" },
  INR: { symbol: "\u20b9" },
  CHF: { symbol: "CHF" },
  AUD: { symbol: "A$" },
  CAD: { symbol: "C$" },
  BRL: { symbol: "R$" },
  // symbol-after amount
  PLN: { symbol: "z\u0142", suffix: true },
  SEK: { symbol: "kr", suffix: true },
  DKK: { symbol: "kr", suffix: true },
  NOK: { symbol: "kr", suffix: true },
  HUF: { symbol: "Ft", suffix: true },
  CZK: { symbol: "K\u010d", suffix: true },
  RUB: { symbol: "\u20bd", suffix: true },
  TRY: { symbol: "\u20ba", suffix: true },
  KRW: { symbol: "\u20a9" },
  ILS: { symbol: "\u20aa" },
};

/** Placement-aware money render for pre-formatted amount strings: the
 * lookup upper-cases (HA canonicalizes codes); unknown codes suffix the
 * raw code; no code at all leaves the amount bare. */
export function fmtMoney(amount: string, code: string | undefined): string {
  const entry = code === undefined ? undefined : CURRENCIES[code.toUpperCase()];
  if (entry === undefined) {
    return code ? `${amount} ${code}` : amount;
  }
  return entry.suffix
    ? `${amount} ${entry.symbol}`
    : `${entry.symbol}${amount}`;
}

/** Fixed-precision decimal render for pre-guarded values: the caller has
 * already reduced the state to a finite number —
 * this only owns the precision (J/t 3 dp, local/cloud 3 dp per the py sensors'
 * `suggested_display_precision`, savings 2 dp). */
export function fmtFixed(value: number, decimals: number): string {
  return value.toFixed(decimals);
}

/** Chart tooltip numeric render — up to four significant digits, no
 * fabricated precision. Non-finite values degrade to an em dash. */
function fmtChartNumber(value: number): string {
  if (!Number.isFinite(value)) return "\u2014";
  return String(Number(value.toPrecision(4)));
}

/**
 * Suffix for a currency-like unit: absent/empty, exactly the currency code
 * (`USD`, `EUR`, …), or `<CODE>/...` (e.g. `USD/MWh`, `USD/1M tokens`).
 * Returns null for any other literal unit so non-money overrides (W, °C,
 * tok/s, %, RPM, …) keep their real unit instead of the hub currency.
 */
function currencyUnitSuffix(
  trimmedUnit: string,
  currencyCode: string,
): string | null {
  if (trimmedUnit === "") return "";
  const code = currencyCode.toUpperCase();
  const unitUpper = trimmedUnit.toUpperCase();
  if (unitUpper === code) return "";
  if (unitUpper.startsWith(`${code}/`)) {
    return trimmedUnit.slice(code.length);
  }
  return null;
}

/**
 * Honest chart-hover value text from the entity's unit metadata:
 * temperatures/power/percent/tok-s render `value unit`; a currency-like
 * unit (absent, the matching code, or `<CODE>/...`) renders through the
 * placement-aware money table; any other literal unit is shown as-is; a
 * missing unit renders bare — never a guessed symbol or unit.
 */
export function fmtChartValue(
  value: number,
  unit: string | undefined,
  currency?: string,
): string {
  const amount = fmtChartNumber(value);
  const trimmed = unit?.trim() ?? "";
  const code = currency?.trim();
  if (code !== undefined && code !== "") {
    const suffix = currencyUnitSuffix(trimmed, code);
    if (suffix !== null) {
      if (!Number.isFinite(value)) return "\u2014";
      return `${fmtMoney(amount, code)}${suffix}`;
    }
  }
  return trimmed === "" ? amount : `${amount} ${trimmed}`;
}

/** Local chart-hover timestamp (date + time) for a seconds-epoch point. */
export function fmtChartTime(epochSeconds: number): string {
  const date = new Date(epochSeconds * 1000);
  if (Number.isNaN(date.getTime())) return "\u2014";
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Duration seconds → the two largest nonzero units, "6d 22h" style (the
 * uptime sensor's contract: seconds, `device_class: duration`). Under a
 * minute renders bare seconds; null/NaN → null.
 */
export function fmtDuration(seconds: number | null): string | null {
  if (seconds === null || !Number.isFinite(seconds)) return null;
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days}d${hours > 0 ? ` ${hours}h` : ""}`;
  if (hours > 0) return `${hours}h${minutes > 0 ? ` ${minutes}m` : ""}`;
  if (minutes > 0) return `${minutes}m${secs > 0 ? ` ${secs}s` : ""}`;
  return `${secs}s`;
}
