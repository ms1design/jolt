/**
 * Shared presentation layer for both cards — the HA-PC-control-card design
 * language (reference: Solst1cee/HA-PC-control-card) applied to the
 * integration's entity set.
 *
 * The reference bridges Home Assistant theme variables to local tokens
 * (`--jolt-*` here), which is what makes dark + light themes render
 * correctly with zero extra work; every color/spacing decision below is the
 * reference's, renamed to our prefix. The density variants (compact / chip /
 * detailed), the collapsible data sections, and the atoms (dot, menu,
 icon-box, mini-stat, metric bar) are shared by both card classes; each
 * card composes `cardStyles` with little of its own.
 */

import { css, html, nothing, type TemplateResult } from "lit";
import { unsafeHTML } from "lit/directives/unsafe-html.js";
import { DEFAULT_GAUGE_KEYS, DEFAULT_VARIANT, VARIANT_KEYS, type CardVariant } from "./const";
import {
  CHART_DENSITY_POINTS,
  DEFAULT_CHART_DENSITY,
  decimatePoints,
} from "./charts";
import { ChartReadout } from "./chart-readout";
import {
  fmtChartValue,
  modelDisplayName,
  parseFiniteNumber,
} from "./format";

/**
 * Section visibility: the canonical `sections` list enumerates
 * the rendered sections when present; the legacy `panels` map hides
 * individual keys (`false`); neither ⇒ all visible. Canonical wins when
 * both are present.
 */
export function sectionVisible(key: string, config: {
  sections?: readonly string[];
  panels?: Partial<Record<string, boolean>>;
}): boolean {
  if (Array.isArray(config.sections)) return config.sections.includes(key);
  return config.panels?.[key] !== false;
}

/**
 * Hero style of a config: an explicit `stats` enum value wins; otherwise
 * the legacy `variant`/`compact` density maps onto it (detailed→bars,
 * compact→none, chip→chips); a fully keyless config defaults to `circles`.
 * Single source for every density decision below.
 */
export function resolveHero(config: {
  stats?: unknown;
  variant?: unknown;
  compact?: boolean;
}): "none" | "bars" | "circles" | "chips" {
  const stats = config.stats;
  if (stats === "none" || stats === "bars" || stats === "circles" || stats === "chips") {
    return stats;
  }
  // Keyless configs default to `circles`; an explicit `stats` or legacy
  // `variant` keeps its mapped value.
  if (config.variant === undefined && config.compact === undefined) {
    return "circles";
  }
  const variant = resolveVariant(config);
  return variant === "detailed" ? "bars" : variant === "compact" ? "none" : "chips";
}

/** Layout density implied by a hero style (drives the card class, the
 * `data-variant` hook, paddings and the size ladder). */
export function densityFromHero(
  hero: "none" | "bars" | "circles" | "chips",
): "compact" | "chip" | "detailed" {
  if (hero === "chips") return "chip";
  if (hero === "none") return "compact";
  return "detailed";
}

/** Hero-stat resolution — order-bearing `gauges`, the `sections` pattern
 * applied to the hero. An ordered array is canonical (membership AND
 * render order); the legacy map is visibility-only — absent config/map
 * keys default to `DEFAULT_GAUGE_KEYS` (GPU, CPU, MEMORY, PWR, FAN) and
 * the extra temperature/phase gauges are opt-in via `true` or an array.
 * The result intersects `available` (stats with a backing entity/aggregate)
 * — data-gating matches `sectionVisible`: a listed stat without data still
 * hides. ONE resolver for the device AND cluster heroes — no per-card drift. */
export function heroStatKeys(
  gauges: string[] | Record<string, boolean | undefined> | undefined,
  keys: readonly string[],
  available: readonly string[],
): string[] {
  const defaultKeys: readonly string[] = DEFAULT_GAUGE_KEYS;
  let order: string[];
  if (Array.isArray(gauges)) {
    const seen = new Set<string>();
    order = [];
    for (const key of gauges) {
      if (seen.has(key) || !(keys as readonly string[]).includes(key)) continue;
      seen.add(key);
      order.push(key);
    }
  } else {
    const map = gauges as Record<string, boolean | undefined> | undefined;
    const defaults = defaultKeys.filter(
      (key) => keys.includes(key) && map?.[key] !== false,
    );
    const extras = keys.filter(
      (key) => !defaultKeys.includes(key) && map?.[key] === true,
    );
    order = [...defaults, ...extras];
  }
  const has = new Set(available);
  return order.filter((key) => has.has(key));
}

/**
 * Collapsible-state persistence, per device per section —
 * `jolt-card:<device_id>:<section> = open|closed`; absent ⇒ the default
 * (collapsed). EVERYTHING wrapped: private-mode/SSR/disabled storage must
 * degrade to the default, never throw.
 */
export function panelPref(device: string | undefined, key: string): boolean | null {
  try {
    const raw = window.localStorage.getItem(`jolt-card:${device ?? ""}:${key}`);
    if (raw === "open") return true;
    if (raw === "closed") return false;
    return null; // absent or corrupt value: the default
  } catch {
    return null;
  }
}

export function setPanelPref(
  device: string | undefined,
  key: string,
  open: boolean,
): void {
  try {
    window.localStorage.setItem(
      `jolt-card:${device ?? ""}:${key}`,
      open ? "open" : "closed",
    );
  } catch {
    // storage unavailable — the toggle still works for this paint
  }
}

/**
 * Section-row label polish: after the device-prefix strip,
 * drop ONE leading `temperature` token — "temperature Composite" ⇒
 * "Composite". Temperature-section only; a bare "temperature" stays.
 */
export function trimSectionLabel(label: string, section: string): string {
  const head = `${section.toLowerCase()} `;
  const lower = label.toLowerCase();
  return lower.startsWith(head) && lower.length > head.length
    ? label.slice(head.length)
    : label;
}

/**
 * Hero layout of a config: `"center"` only when exactly that;
 * EVERYTHING else — absent, invalid, legacy — is the classic `"left"`.
 */
export function resolveHeader(config: { header?: unknown }): "left" | "center" {
  return config.header === "center" ? "center" : "left";
}

/**
 * Effective variant of a config: the explicit `variant` wins (the
 * `compact | chip | detailed` ladder; the legacy `tile`/`feature` names
 * read as `compact`/`detailed`); the legacy `compact: true` boolean reads
 * as `compact`; anything else falls back to the default (`chip`).
 */
export function resolveVariant(config: {
  variant?: unknown;
  compact?: boolean;
}): CardVariant {
  if (
    config.variant === "compact" ||
    config.variant === "chip" ||
    config.variant === "detailed"
  ) {
    return config.variant;
  }
  if (config.variant === "tile") return "compact"; // legacy name
  if (config.variant === "feature") return "detailed"; // legacy name
  if (config.variant === undefined && config.compact === true) return "compact";
  return DEFAULT_VARIANT;
}

/** Token bridge + shared atoms/structures. Compose with card-specific css. */
export const cardStyles = css`
  :host {
    --jolt-accent: var(--primary-color, oklch(0.58 0.13 250));
    --jolt-warn: var(--warning-color, #f5a623);
    --jolt-alert: var(--error-color, #db4437);
    --jolt-ok: var(--success-color, #2f9e6e);
    --jolt-bg: var(--ha-card-background, var(--card-background-color, #fff));
    --jolt-fg: var(--primary-text-color, #1a1a1a);
    --jolt-fg2: var(--secondary-text-color, #6b7280);
    --jolt-border: var(--divider-color, rgb(0 0 0 / 8%));
    --jolt-radius: var(--ha-card-border-radius, 18px);
    display: block;
    font-family: var(
      --paper-font-body1_-_font-family,
      -apple-system,
      "Helvetica Neue",
      Helvetica,
      Arial,
      sans-serif
    );
    color: var(--jolt-fg);
    -webkit-font-smoothing: antialiased;
  }
  .card {
    position: relative;
    display: block;
    background: var(--jolt-bg);
    border-radius: var(--jolt-radius);
    border: 1px solid var(--jolt-border);
    box-shadow: var(
      --ha-card-box-shadow,
      0 1px 2px rgb(0 0 0 / 3%),
      0 4px 16px -8px rgb(0 0 0 / 6%)
    );
    overflow: hidden;
    box-sizing: border-box;
  }
  /* The kebab menu is absolutely positioned inside the header and can
   * extend below a short card. Lift the clip only while the menu is open
   * so its items stay visible (and above neighbouring cards). */
  .card.menu-open {
    overflow: visible;
    z-index: 2;
  }

  /* Per-variant horizontal rhythm (reference: 14 / 18 / 22). */
  .compact {
    --pad-x: 14px;
  }
  .chip {
    --pad-x: 18px;
  }
  .detailed {
    --pad-x: 22px;
  }

  /* ── Atoms ─────────────────────────────────────────────────────── */
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 999px;
    background: var(--jolt-fg2);
    display: inline-block;
    flex-shrink: 0;
    transition: background 220ms;
  }
  .dot.live {
    background: var(--jolt-accent);
  }
  .dot.alert {
    background: var(--jolt-alert);
  }
  .dot.idle {
    background: var(--jolt-fg2);
    opacity: 0.55;
  }


  .icon-box {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: 44px;
    height: 44px;
    border-radius: 12px;
    background: color-mix(in oklab, var(--jolt-fg) 8%, var(--jolt-bg));
    color: var(--jolt-fg2);
    transition: background 220ms, color 220ms;
  }
  .icon-box.lg {
    width: 52px;
    height: 52px;
    border-radius: 14px;
  }
  .card.is-on .icon-box {
    background: var(--jolt-accent);
    color: #fff;
  }
  /* Own board line-art as the box glyph: label text hidden, stroke
     weight raised for the small size (css beats the svg attribute). */
    .icon-box svg {
    width: 30px;
    height: auto;
    stroke-width: 2.4;
  }
  .icon-box svg text {
    display: none;
  }
  /* Raster device renders: contained, inset, rounded with the box —
     no background of their own (transparent PNGs theme for free). */
  .icon-box img {
    display: block;
    width: calc(100% - 10px);
    height: calc(100% - 10px);
    object-fit: contain;
  }

  /* Plate-less hero (image_plate false): no tile in either state,
     the media fills the box — the render reads ~30% larger. Beats
     the is-on accent with the compound selector. */
  .icon-box.bare,
  .card.is-on .icon-box.bare {
    background: transparent;
  }
  .icon-box.bare img {
    width: 100%;
    height: 100%;
  }
  /* Stack layers keep the ASPECT height: the bare height:100% rule
   * would stretch each layer element to the (N-dependent) box height and
   * object-center its content, drifting the tower upward by
   * (boxH - imgH)/2 per render -- the stacked hero must stay pinned to
   * the bottom offsets the stackBox math emits. */
  .icon-box.stack img {
    height: auto;
  }

  /* ── Cluster stack (hero) ──────────────────────────────────────── */
  .stack {
    position: relative;
  }
  .stack img {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    width: 100%;
    aspect-ratio: 256 / 219;
    object-fit: contain;
    filter: drop-shadow(0 1px 2px rgb(0 0 0 / 22%));
  }

  /* Device-page activations in the hero: real buttons with the hero's
     geometry kept intact. :where(...) keeps the reset below the .name
     typography in specificity so the name's font size/weight/ellipsis
     still win. */
  :where(button.name) {
    display: block;
    width: 100%;
    max-width: 100%;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    margin: 0;
    text-align: inherit;
    cursor: pointer;
  }
  button.name:hover,
  button.name:focus-visible {
    color: var(--jolt-accent);
  }
  .hero-media-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    margin: 0;
    border-radius: 12px;
    cursor: pointer;
  }

  /* ── Hero ──────────────────────────────────────────────────────── */
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .head .meta {
    flex: 1;
    min-width: 0;
  }
  .name {
    font-size: 15px;
    font-weight: 600;
    letter-spacing: -0.01em;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-top: 0;
    font-size: 12.5px;
    color: var(--jolt-fg2);
  }
  .status .sep {
    opacity: 0.6;
  }
  .status-activate {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    /* Enlarge the hit area vertically without changing row height. */
    padding: 6px 0;
    margin: -6px 0;
    cursor: pointer;
  }
  .status-activate:hover {
    color: var(--jolt-accent);
  }
  .status-activate:focus-visible {
    color: var(--jolt-accent);
  }
  /* Visually-hidden live region: status announcements stay separate from
     the focusable activation controls beside them. */
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .mono {
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-variant-numeric: tabular-nums;
  }

  .compact .head {
    padding: 14px 14px 12px;
  }
  .compact .name {
    font-size: 14px;
  }
  .chip .head {
    padding: 18px;
    gap: 14px;
  }
  .detailed .head {
    padding: 12px 22px 12px;
    align-items: flex-start;
  }

  /* ── Center hero (header=center) ────────────────────────────────
   * Stacked column, everything centered; the kebab stays absolute
   * top-right and the left layout is untouched. */
  .head {
    position: relative;
  }
  .center.head,
  .center .head {
    flex-direction: column;
    text-align: center;
    align-items: center;
    gap: 8px;
    padding-top: 8px;
  }
  .center .name {
    max-width: 100%;
  }
  .center .status {
    justify-content: center;
  }
  .center .menu-btn {
    position: absolute;
    top: 8px;
    right: 8px;
  }
  /* Center hero box 144px (192 −25%) — the img keeps its 10px inset
   * (134 visible); the 256px asset stays the source (1.78× headroom at
   * this box) */
  .center .icon-box {
    width: 144px;
    height: 144px;
    border-radius: 20px;
  }
  .center .hero-media img,
  .center .icon-box svg {
    width: 144px;
    height: 144px;
  }
  /* ── Inference ─────────────────────────────────────────────────── */
  .inf-row {
    display: grid;
    grid-template-columns: 1fr auto;
    row-gap: 2px;
  }
  .inf-row .rlabel {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .inf-row .panel-icon {
    display: inline-flex;
    width: 16px;
    height: 16px;
    color: var(--jolt-fg2);
  }
  .inf-row .panel-icon svg {
    width: 100%;
    height: 100%;
  }
  .inf-row .sub {
    grid-column: 1 / -1;
    font-size: 11.5px;
    color: var(--jolt-fg2);
  }
  .inf-row .sub .muted,
  .muted-text {
    color: var(--jolt-fg2);
  }
  .inf-row .dot.muted {
    background: color-mix(in oklab, var(--jolt-fg) 25%, transparent);
  }
  .inf-footer {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    /* Fill the container — no dead right-side gap at any width */
    justify-content: space-between;
    gap: 4px 14px;
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid color-mix(in oklab, var(--jolt-fg) 10%, transparent);
    font-size: 11.5px;
    color: var(--jolt-fg2);
  }
  .inf-footer .cval.none {
    opacity: 0.55;
  }
  .inf-footer .chip {
    display: inline-flex;
    align-items: baseline;
    gap: 4px;
    white-space: nowrap;
  }
  .inf-footer button.chip {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    cursor: pointer;
  }
  .inf-footer button.chip:hover .cval {
    color: var(--jolt-accent);
  }
  .inf-footer .cicon {
    display: inline-flex;
    width: 12px;
    height: 12px;
    align-self: center;
    opacity: 0.75;
  }
  .inf-footer .cicon svg {
    width: 100%;
    height: 100%;
  }
  .inf-footer .cval {
    color: var(--jolt-fg);
  }
  .inf-row .priced {
    opacity: 0.7;
  }

  /* Per-model savings ledger — muted mini-table, row-grids */
  .model-ledger {
    margin-top: 8px;
    padding-top: 6px;
    border-top: 1px dashed color-mix(in oklab, var(--jolt-fg) 12%, transparent);
    font-size: 11px;
    color: var(--jolt-fg2);
  }
  .model-ledger .ledger-head,
  .model-ledger .ledger-row {
    display: grid;
    grid-template-columns: 1fr auto auto;
    gap: 2px 12px;
    align-items: baseline;
  }
  .model-ledger .ledger-num {
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  .model-ledger .ledger-more {
    opacity: 0.7;
  }
  button.ledger-row {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    width: 100%;
    text-align: left;
    cursor: pointer;
  }
  button.ledger-row:hover > span:first-child {
    color: var(--jolt-accent);
  }
  /* Non-interactive data readouts stay selectable text; activation controls
     opt out of selection so clicks never fight a text selection. */
  div.row .rlabel,
  div.row .rval,
  div.row .sub,
  .inf-footer span.chip .clabel,
  .inf-footer span.chip .cval,
  span.panel-summary {
    user-select: text;
  }
  .panel summary .panel-label,
  .menu button,
  button.row,
  button.row .rlabel,
  button.row .rval,
  button.row .sub,
  button.rlabel,
  button.ledger-row,
  .stat-cell,
  .oc-seg,
  .status-activate,
  button.panel-summary-activate,
  button.section-chart,
  .menu-btn,
  .banner button,
  .inf-footer button.chip,
  .inf-footer button.chip .clabel,
  .inf-footer button.chip .cval {
    user-select: none;
  }

  /* Center chips render ONE row, not the 2×2 grid */
  .center .mini-stats {
    justify-items: center;
    grid-auto-flow: column;
    grid-template-columns: none;
    grid-auto-columns: max-content;
  }
  .detailed .head .meta {
    align-self: center;
  }

  /* ── Chip mini-stats ───────────────────────────────────────────── */
  .mini-stats {
    display: grid;
    grid-template-columns: repeat(2, max-content);
    column-gap: 14px;
    row-gap: 6px;
    justify-content: end;
    flex-shrink: 0;
  }
  .mini-stat {
    text-align: right;
    min-width: 0;
  }
  .mini-stat .mlabel {
    display: block;
    font-size: 10px;
    color: var(--jolt-fg2);
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }
  .mini-stat .mval {
    display: block;
    font-size: 14px;
    font-weight: 600;
    margin-top: 1px;
  }

  /* ── Feature metric bars ───────────────────────────────────────── */
  .metrics {
    padding: 6px var(--pad-x) 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .metric-head {
    display: flex;
    justify-content: space-between;
    margin-bottom: 5px;
    align-items: baseline;
  }
  .metric-head .mlabel {
    font-size: 11px;
    color: var(--jolt-fg2);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    font-weight: 500;
  }
  .metric-head .mval {
    font-size: 12px;
  }
  .metric-bar {
    display: block;
    height: 5px;
    border-radius: 4px;
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
    overflow: hidden;
  }
  .metric-bar .fill {
    display: block;
    height: 100%;
    border-radius: 4px;
    background: var(--jolt-accent);
    transition: width 600ms cubic-bezier(0.4, 0, 0.2, 1);
  }
  .card.is-offline .metrics {
    opacity: 0.35;
  }


  /* ── Collapsible data panels ───────────────────────────────────── */
  .panel {
    border-top: 1px solid var(--jolt-border);
  }
  .panel summary {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 11px var(--pad-x);
    cursor: pointer;
    list-style: none;
    user-select: none;
  }
  .panel summary::-webkit-details-marker {
    display: none;
  }
  .panel summary:hover {
    background: color-mix(in oklab, var(--jolt-fg) 4%, var(--jolt-bg));
  }
  .panel .chevron {
    width: 14px;
    height: 14px;
    color: var(--jolt-fg2);
    flex-shrink: 0;
    transition: transform 200ms;
  }
  .panel[open] .chevron {
    transform: rotate(90deg);
  }
  .panel-label {
    font-size: 11px;
    font-weight: 500;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--jolt-fg2);
  }
  .panel-icon {
    display: inline-flex;
    color: var(--jolt-fg2);
    flex-shrink: 0;
  }
  .panel-icon svg {
    width: 14px;
    height: 14px;
  }
  .panel-summary {
    margin-left: auto;
    font-size: 11px;
    color: var(--jolt-fg2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  button.panel-summary-activate {
    border: none;
    background: none;
    font-family: inherit;
    /* Enlarge the hit area vertically without changing summary height. */
    padding: 6px 0;
    margin: -6px 0;
    margin-left: auto;
    cursor: pointer;
    user-select: none;
  }
  button.panel-summary-activate:hover,
  button.panel-summary-activate:focus-visible {
    color: var(--jolt-accent);
  }
  .panel-body {
    padding: 2px var(--pad-x) 14px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
    .row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 26px;
    width: 100%;
  }
  .row .rlabel {
    font-size: 12.5px;
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    text-align: left;
  }
  .row .rval {
    font-size: 12px;
    color: var(--jolt-fg2);
    white-space: nowrap;
  }
  /* Two-line row variant (cluster Members): the label cell stacks the
     name over a muted sub-line; the rlabel flex:1 is horizontal-noop in
     the column direction. text-align:left — the row centering otherwise
     centers the sub under its label (the broken-members-layout CR). */
  .row .rcol {
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: flex-start;
    text-align: left;
    flex: 1;
    min-width: 0;
  }
  .rcol .sub {
    font-size: 11px;
    color: var(--jolt-fg2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  button.row {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
    padding: 0;
    text-align: left;
  }
  button.row:hover .rlabel {
    color: var(--jolt-accent);
  }
  button.rlabel {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 4px 0;
    margin: -4px 0;
    cursor: pointer;
  }
  button.rlabel:hover,
  button.rlabel:focus-visible {
    color: var(--jolt-accent);
  }
  .stat-cell {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 0;
    cursor: pointer;
  }
  .stat-cell:hover .mlabel,
  .stat-cell:hover .circle-label {
    color: var(--jolt-accent);
  }
  .oc-seg {
    border: none;
    background: none;
    color: inherit;
    font: inherit;
    padding: 4px 0;
    margin: -4px 0;
    cursor: pointer;
  }
  .oc-seg:hover {
    color: var(--jolt-accent);
  }

  /* ── Inline section controls ───────────────────────────────────── */
  .inline-select {
    height: 30px;
    border-radius: 8px;
    border: 1px solid var(--jolt-border);
    background: var(--jolt-bg);
    color: var(--jolt-fg);
    font: inherit;
    font-size: 12px;
    padding: 0 6px;
    max-width: 150px;
    margin-left: auto;
  }
  .row .toggle {
    appearance: none;
    width: 34px;
    height: 20px;
    margin: 0;
    margin-left: auto;
    border-radius: 999px;
    background: color-mix(in oklab, var(--jolt-fg) 18%, var(--jolt-bg));
    position: relative;
    cursor: pointer;
    transition: background 160ms;
    flex-shrink: 0;
  }
  .row .toggle::after {
    content: "";
    position: absolute;
    top: 3px;
    left: 3px;
    width: 14px;
    height: 14px;
    border-radius: 999px;
    background: var(--jolt-bg);
    box-shadow: 0 1px 2px rgb(0 0 0 / 25%);
    transition: transform 160ms cubic-bezier(0.2, 0.7, 0.2, 1);
  }
  .row .toggle:checked {
    background: var(--jolt-accent);
  }
  .row .toggle:checked::after {
    transform: translateX(14px);
  }
  .row .toggle:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  /* ── Circle hero (reference idiom) ─────────────────────────────── */
  .circles {
    display: flex;
    align-items: flex-start;
    justify-content: space-around;
    gap: 8px;
    padding: 0 var(--pad-x) 12px;
    flex-wrap: nowrap; /* single row, always */
  }
  .circle-stat {
    display: flex;
    flex-direction: column;
    align-items: center;
    min-width: 0;
  }
  .circle-ring {
    display: block;
    position: relative;
    width: 64px;
    height: 64px;
  }
  .circle-ring svg {
    width: 100%;
    height: 100%;
    transform: rotate(-90deg); /* 12 o'clock start, reference idiom */
  }
  .ring-track,
  .ring-value {
    fill: none;
    stroke-width: 6;
  }
  .ring-track {
    stroke: color-mix(in oklab, var(--jolt-fg) 12%, transparent);
  }
  .ring-value {
    stroke: var(--jolt-accent);
    stroke-linecap: round;
  }
  .ring-value-text {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    font-size: 12.5px;
    font-weight: 600;
  }
  .circle-label {
    margin-top: 4px;
    font-size: 10px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--jolt-fg2);
  }
  .card.is-offline .circles {
    opacity: 0.35;
  }

  /* ── Section sparkline ─────────────────────────────────────────── */
  button.panel-summary-activate,
  button.section-chart,
  .status-activate,
  button.row,
  button.rlabel,
  button.ledger-row,
  .stat-cell,
  .oc-seg {
    -webkit-tap-highlight-color: transparent;
  }
  .section-chart-shell {
    position: relative; /* hover crosshair/marker/tooltip layer */
    margin: 0 calc(var(--pad-x) * -1) 8px; /* edge-to-edge, no padding */
    height: 56px;
  }
  .section-chart {
    position: relative;
    margin: 0;
    height: 100%;
  }
  button.section-chart {
    display: block;
    width: 100%;
    border: none;
    background: none;
    color: inherit;
    padding: 0;
    font: inherit;
    cursor: pointer;
    user-select: none;
  }
  .section-chart svg {
    display: block;
    width: 100%;
    height: 100%;
  }
  button.section-chart:hover .chart-line {
    stroke: var(--jolt-accent);
  }
  .chart-line {
    fill: none;
    stroke: var(--jolt-accent);
    stroke-width: 1.5;
  }
  .chart-empty {
    display: grid;
    place-items: center;
    height: 100%;
    font-size: 11px;
    color: var(--jolt-fg2);
  }
  .chart-crosshair {
    stroke: var(--jolt-accent);
    stroke-width: 1;
    stroke-dasharray: 2 2;
    opacity: 0.6;
  }
  .chart-crosshair[hidden],
  .chart-marker[hidden],
  .chart-tooltip[hidden] {
    display: none;
  }
  .chart-marker {
    position: absolute;
    width: 8px;
    height: 8px;
    border-radius: 999px;
    background: var(--jolt-accent);
    border: 1.5px solid var(--jolt-bg);
    transform: translate(-50%, -50%);
    pointer-events: none;
  }
  .chart-tooltip {
    position: absolute;
    top: 2px;
    display: flex;
    align-items: baseline;
    gap: 6px;
    padding: 2px 6px;
    border-radius: 6px;
    border: 1px solid var(--jolt-border);
    background: var(--jolt-bg);
    color: var(--jolt-fg);
    font-size: 10.5px;
    line-height: 1.4;
    white-space: nowrap;
    pointer-events: none;
    z-index: 1;
  }
  .chart-tooltip .chart-tip-time {
    color: var(--jolt-fg2);
  }

  /* ── Menu / banner / placeholder ───────────────────────── */
  .menu-btn {
    border: none;
    background: none;
    color: var(--jolt-fg2);
    cursor: pointer;
    /* Square, generous hit area — the kebab is the card's only menu. */
    width: 34px;
    height: 34px;
    padding: 0;
    display: grid;
    place-items: center;
    border-radius: 8px;
    font-size: 1.25em;
    line-height: 1;
    flex-shrink: 0;
    align-self: center;
  }
  .menu-btn:hover {
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
  }
  .menu {
    position: absolute;
    right: 12px;
    top: 44px;
    z-index: 2;
    display: flex;
    flex-direction: column;
    min-width: 160px;
    padding: 6px 0;
    border-radius: 12px;
    background: var(--jolt-bg);
    border: 1px solid var(--jolt-border);
    box-shadow:
      0 4px 16px -8px rgb(0 0 0 / 25%),
      0 2px 6px rgb(0 0 0 / 8%);
  }
  .menu button {
    border: none;
    background: none;
    color: inherit;
    text-align: left;
    padding: 8px 14px;
    cursor: pointer;
    font: inherit;
    font-size: 13px;
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .menu button svg {
    width: 15px;
    height: 15px;
    flex-shrink: 0;
    color: var(--jolt-fg2);
  }
  .menu button:hover {
    background: color-mix(in oklab, var(--jolt-fg) 6%, var(--jolt-bg));
  }
  .menu hr {
    border: none;
    border-top: 1px solid var(--jolt-border);
    margin: 4px 8px;
  }
  .banner {
    margin: 0 var(--pad-x) 10px;
    border-radius: 12px;
    background: color-mix(in oklab, var(--jolt-alert) 10%, var(--jolt-bg));
    border: 1px solid color-mix(in oklab, var(--jolt-alert) 35%, var(--jolt-border));
  }
  .banner button {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 8px;
    border: none;
    background: none;
    color: var(--jolt-alert);
    font: inherit;
    font-size: 12.5px;
    font-weight: 500;
    text-align: left;
    padding: 8px 12px;
    cursor: pointer;
  }
  .banner button:disabled {
    cursor: default;
    opacity: 0.85;
  }
  .placeholder {
    padding: 18px var(--pad-x, 18px);
    color: var(--jolt-fg2);
    font-size: 13px;
  }

  :focus-visible {
    outline: 2px solid var(--jolt-accent);
    outline-offset: 2px;
  }

  @media (prefers-reduced-motion: no-preference) {
    /* Animated fill is a nicety — static render is the baseline. */
    .ring-value {
      transition: stroke-dasharray 600ms cubic-bezier(0.4, 0, 0.2, 1);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .row .toggle,
    .icon-box,
    .panel .chevron,
    .metric-bar .fill,
    .dot {
      transition: none;
    }
  }
`;

/**
 * Inline stroke icons (reference set + card additions, same vocabulary —
 * own line art, MIT; section glyphs share the 24-grid stroke style).
 *
 * Glyph↔entity contract (the card deliberately does not embed mdi — these
 * are the stroke-language counterparts of what HA renders on the entities
 * inside each surface, per homeassistant/components/<domain>/icons.json):
 *
 *   glyph        surface            entity mdi counterpart
 *   -----------  -----------------  --------------------------------------
 *   thermometer  Temperature panel  sensor temperature  -> mdi:thermometer
 *   power        Power panel        sensor power        -> mdi:flash
 *   clock        Clocks panel       sensor frequency    -> mdi:sine-wave
 *   fan          Fan panel          fan / sensor        -> mdi:fan
 *   globe        Network panel      board hostname/ip   -> mdi:server-network
 *   activity     Diagnostics panel  board jetpack etc   -> mdi:rocket-launch
 *   chip         Engines panel      engine load rows    -> mdi:engine
 *   receipt      Costs panel        token_economics set (cash/piggy/
 *                                   wallet/trending-up) -> ledger mark
 *   coins        local chip         token_cost_local    -> mdi:cash
 *   cloud        cloud chip         token_cost_cloud    -> mdi:cash-multiple
 *   bolt         J/t chip           joules_per_token    -> mdi:flash
 *   savings      saved chip         token_savings_total -> mdi:piggy-bank
 *   server       inference fallback llm binary          -> connectivity set
 *   restart      restart menu-item  ButtonDeviceClass.RESTART -> mdi:restart
 *   cache        clear-cache item   drop_cache button   -> mdi:memory-arrow-down
 */
export const ICONS = {
  restart:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v5h-5"/></svg>',
  cache:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6c0 1.7 3.6 3 8 3s8-1.3 8-3-3.6-3-8-3-8 1.3-8 3Z"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><path d="M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>',
  chevron:
    '<svg class="chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
  devices:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="13" height="10" rx="1.5"/><path d="M8 18h3"/><path d="M9.5 14v4"/><rect x="15" y="9" width="6" height="11" rx="1.5"/></svg>',
  power:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v8"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>',
  powerSleep:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg>',
  thermometer:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4a2 2 0 0 0-4 0v10.1a4 4 0 1 0 4 0Z"/></svg>',
  clock:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  fan:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1.6"/><path d="M12 10.4C12 7.2 13.8 4.8 16 5.6s.4 4-4 4.8Z"/><path d="M13.4 13.2c2.8 1.6 3.6 4.4 1.6 5.8s-3.6-1.6-1.6-5.8Z"/><path d="M10.6 13.2c-2.8 1.6-5.2.8-5.6-1.6S8.2 9.6 10.6 13.2Z"/></svg>',
  globe:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a13.5 13.5 0 0 1 3.5 9 13.5 13.5 0 0 1-3.5 9 13.5 13.5 0 0 1-3.5-9A13.5 13.5 0 0 1 12 3Z"/></svg>',
  activity:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>',
  bolt:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 5.5 13.5H11L10.5 22l8-11.5H12L13 2Z"/></svg>',
  chip:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 10h4v4h-4z"/><path d="M12 4v3M12 17v3M4 12h3M17 12h3M8.5 4.5v2.5M15.5 4.5v2.5M8.5 17v2.5M15.5 17v2.5M4.5 8.5H7M4.5 15.5H7M17 8.5h2.5M17 15.5h2.5" stroke-width="1.5"/></svg>',
  receipt:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12v16l-2 1-2-1-2 1-2-1-2 1-2-1z"/><path d="M9 7.5h6"/><path d="M9 11.5h6"/></svg>',
  // Inference servers: one mark per kind (mdi vocabulary, own strokes)
  ollama:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="7" width="14" height="11" rx="3"/><path d="M9 12h.01M15 12h.01"/><path d="M12 7V4M8 4.5 9.5 7M16 4.5 14.5 7"/></svg>',
  vllm:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4.5 13.5H11L10 22l8.5-11.5H12L13 2Z"/></svg>',
  litellm:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h13l-3-3M20 17H7l3 3"/></svg>',
  tensorfold:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9Z"/><path d="m4 7.5 8 4.5 8-4.5"/><path d="M12 12v9"/></svg>',
  server:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/></svg>',
  coins:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="6.5" rx="7" ry="3"/><path d="M5 6.5v11c0 1.66 3.1 3 7 3s7-1.34 7-3v-11"/><path d="M5 12c0 1.66 3.1 3 7 3s7-1.34 7-3"/></svg>',
  cloud:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19a4.5 4.5 0 0 0 .42-8.98 7 7 0 0 0-13.6 1.9A4 4 0 0 0 6 19Z"/></svg>',
  savings:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="16.5" rx="7" ry="3"/><path d="M5 16.5v1.5c0 1.66 3.1 3 7 3s7-1.34 7-3v-1.5"/><path d="M12 11V4.5"/><path d="m9.5 7 2.5-2.5L14.5 7"/></svg>',
} as const;

/** Inference-server kind icon: known engines get their own mark, every
 * other kind falls back to the generic server glyph. Shared by the device
 * and cluster cards so the kind vocabulary stays identical. */
export function inferenceIcon(kind: string): string {
  const key = kind.toLowerCase();
  if (key === "ollama") return ICONS.ollama;
  if (key === "vllm") return ICONS.vllm;
  if (key === "litellm") return ICONS.litellm;
  if (key === "tensorfold") return ICONS.tensorfold;
  return ICONS.server;
}

/** One inference-server state view (shared honesty rules, both cards). */
export interface InferenceServerView {
  dot: "live" | "muted";
  live: boolean;
  /** Primary value text while live (model · tok/s, or tok/s alone). */
  valueText: string | null;
  /** Secondary line: model count / auth / no-data (null while live and
   * count <= 1). */
  subText: string | null;
  /** True when a non-live server carries priced model metadata. */
  priced: boolean;
}

interface InferenceStateLike {
  state: string;
  attributes?: Record<string, unknown>;
}

export interface InferenceServerLike {
  state: InferenceStateLike;
  reachability?: InferenceStateLike;
  modelsCount?: InferenceStateLike;
}

/** Derive the shared per-server display view (dot / value / sub). */
export function inferenceServerView(server: InferenceServerLike): InferenceServerView {
  const total = parseFiniteNumber(server.state.state);
  const completion = server.state.attributes?.["completion_tps"];
  // Decode rate leads while positive; a 0-decode engine (embedding
  // servers, prefill-only) falls back to the total so activity is not
  // hidden behind a permanent 0.0 tok/s.
  const decode =
    typeof completion === "number" && Number.isFinite(completion) && completion > 0
      ? completion
      : null;
  const value = decode ?? total;
  const live = value !== null;
  const reach = server.reachability?.state;
  const dot: "live" | "muted" =
    reach === "on" ? "live" : reach === "off" ? "muted" : live ? "live" : "muted";
  const authed =
    server.reachability?.attributes?.["auth_required"] === true;
  const models = server.state.attributes?.["models"];
  const hasModels = models !== null && typeof models === "object";
  const rated = hasModels
    ? (Object.entries(
        models as Record<
          string,
          {
            tok_s?: number;
            usd_per_mtok?: number;
            display_name?: unknown;
          }
        >,
      ) as Array<
        [
          string,
          {
            tok_s?: number;
            usd_per_mtok?: number;
            display_name?: unknown;
          },
        ]
      >)
    : [];
  const count =
    parseFiniteNumber(server.modelsCount?.state) ??
    (hasModels ? Object.keys(models as object).length : null);
  let valueText: string | null = null;
  let subText: string | null = null;
  let priced = false;
  if (live) {
    const serving = rated
      .filter(([, stats]) => typeof stats.tok_s === "number")
      .sort((a, b) => (b[1].tok_s as number) - (a[1].tok_s as number));
    valueText =
      serving.length > 0
        ? `${modelDisplayName(serving[0]![0], serving[0]![1].display_name)} · ${(value as number).toFixed(1)} tok/s`
        : `${(value as number).toFixed(1)} tok/s`;
    if ((count ?? 0) > 1) subText = `${count} models`;
  } else {
    if (count !== null) {
      subText = `${count} model${count === 1 ? "" : "s"}`;
    } else if (authed) {
      subText = "auth required";
    } else {
      subText = "no data";
    }
    priced = rated.some(([, stats]) => stats.usd_per_mtok !== undefined);
  }
  return { dot, live, valueText, subText, priced };
}

/** Select options for the variant field — dropdown mode, both editors. */
export const VARIANT_OPTIONS = VARIANT_KEYS.map((key) => ({
  value: key as string,
  label: { compact: "Compact", chip: "Chip", detailed: "Detailed" }[key],
}));

/**
 * Hero media activation for the device-page navigation: a real button
 * when a device id exists; the plain media node otherwise (never an inert
 * control). The media itself stays aria-hidden, so the button carries the
 * accessible name and tooltip.
 */
export function heroMediaLink(
  deviceId: string | undefined,
  label: string,
  media: TemplateResult,
  onOpen: (deviceId: string) => void,
): TemplateResult {
  if (deviceId === undefined || deviceId === "") return media;
  return html`<button
    type="button"
    class="hero-media-btn"
    data-device-page=${deviceId}
    title="Open device page"
    aria-label=${`Open device page for ${label} (device image)`}
    @click=${() => onOpen(deviceId)}
  >${media}</button>`;
}

/**
 * Hero name activation for the device-page navigation: a real button when
 * a device id exists (native Enter/Space + click handling); a plain `.name`
 * node otherwise. `dataHeroName` carries the center-header test hook on
 * the same node.
 */
export function heroNameLink(
  deviceId: string | undefined,
  label: string,
  text: string,
  onOpen: (deviceId: string) => void,
  dataHeroName = false,
): TemplateResult {
  if (deviceId === undefined || deviceId === "") {
    return html`<div class="name" ?data-hero-name=${dataHeroName}>${text}</div>`;
  }
  return html`<button
    type="button"
    class="name name-btn"
    data-device-page=${deviceId}
    ?data-hero-name=${dataHeroName}
    title="Open device page"
    aria-label=${`Open device page for ${label}`}
    @click=${() => onOpen(deviceId)}
  >${text}</button>`;
}

/** The rounded-square hero icon (own board line-art as the glyph).
 * `bare` drops the accent plate — transparent box, glyph unscaled. */
export function iconBox(art: string, large = false, bare = false): TemplateResult {
  const cls = large ? "icon-box lg" : "icon-box";
  return html`<span class=${bare ? `${cls} bare` : cls} aria-hidden="true">
    ${unsafeHTML(art)}
  </span>`;
}

/** The hero box hosting a raster device render (data-URI, transparent).
 * `bare` drops the accent plate: no background, the render fills the
 * box inset-free — visibly larger than the plated variant. */
export function imageBox(src: string, large = false, bare = false): TemplateResult {
  const cls = large ? "icon-box lg" : "icon-box";
  return html`<span class=${bare ? `${cls} bare` : cls} aria-hidden="true">
    <img src=${src} alt="" decoding="async" />
  </span>`;
}

/** Isometric-stack depth cap: past four units the pile turns to mud. */
export const STACK_MAX = 4;

/**
 * The cluster hero: the Spark render stacked once per member — constant
 * Y offset per layer, the base unit painted last so its top face
 * occludes the unit above (physical tower). `count` comes from the
 * resolved members; 1 ⇒ a single unit.
 */
export const STACK_STEP = 0.16;

export const STACK_PAD_PX = 3;

export function stackBox(
  src: string,
  count: number,
  large = true,
  bare = false,
  center = false,
): TemplateResult {
  const depth = Math.max(1, Math.min(count, STACK_MAX));
  // Center-header heroes scale the tile to 144px (see `.center .icon-box`);
  // the stack pitch and pad scale with it so layers keep the same
  // proportional separation as the 52px left-header tower.
  const base = center ? 144 : large ? 52 : 44;
  // The rendered canvas height at this tile width (aspect 256:219).
  const imgH = base * (219 / 256);
  const step = base * STACK_STEP;
  // Tile = tower + a small symmetric pad; never below the single tile.
  const padPx = center ? STACK_PAD_PX * (base / 52) : STACK_PAD_PX;
  const towerH = imgH + (depth - 1) * step;
  const height = Math.max(base, Math.round(towerH + 2 * padPx));
  // Vertical centering: the tower floats `pad` off the tile bottom, so
  // the empty band splits evenly above and below it.
  const pad = (height - towerH) / 2;
  const layers: TemplateResult[] = [];
  for (let i = 0; i < depth; i++) {
    // Constant Y offset per layer; HIGHER units paint over lower ones —
    // viewed from above, the upper chassis is nearer than the one below.
    const bottom = Math.round(pad + i * step);
    const style = `bottom:${bottom}px;z-index:${i + 1};`;
    layers.push(html`<img src=${src} alt="" decoding="async" style=${style} />`);
  }
  return html`<span
    class=${bare
      ? large
        ? "icon-box lg stack bare"
        : "icon-box stack bare"
      : large
        ? "icon-box lg stack"
        : "icon-box stack"}
    data-stack=${depth}
    style=${height > base ? `min-height:${height}px;` : ""}
    aria-hidden="true"
  >
    ${layers}
  </span>`;
}

/** Chip-variant statistic: tiny uppercase label over a mono value. */
export function miniStat(
  key: string,
  label: string,
  value: string,
  /** Native-tooltip metric explanation. */
  title?: string,
  entityId?: string,
  onClick?: () => void,
): TemplateResult {
  const body = html`<span class="mlabel">${label}</span
    ><span class="mval mono">${value}</span>`;
  if (onClick === undefined) {
    return html`<div class="mini-stat" data-stat=${key} title=${title}>
      ${body}
    </div>`;
  }
  return html`<button
    type="button"
    class="mini-stat stat-cell"
    data-stat=${key}
    data-entity-id=${entityId ?? nothing}
    title=${title}
    @click=${onClick}
  >
    ${body}
  </button>`;
}

/** Feature-variant metric: label/value row over a thin progress bar. */
export function metricRow(
  key: string,
  label: string,
  value: string,
  fraction: number | null,
  /** Native-tooltip metric explanation. */
  title?: string,
  entityId?: string,
  onClick?: () => void,
): TemplateResult {
  const pct =
    fraction === null
      ? 0
      : Math.round(Math.min(1, Math.max(0, fraction)) * 100);
  const body = html`<span class="metric-head">
      <span class="mlabel">${label}</span>
      <span class="mval mono">${value}</span>
    </span>
    <span class="metric-bar">
      <span class="fill" style="width: ${pct}%"></span>
    </span>`;
  if (onClick === undefined) {
    return html`<div class="metric" data-stat=${key} title=${title}>
      ${body}
    </div>`;
  }
  return html`<button
    type="button"
    class="metric stat-cell"
    data-stat=${key}
    data-entity-id=${entityId ?? nothing}
    title=${title}
    @click=${onClick}
  >
    ${body}
  </button>`;
}

/**
 * Activation target for an entity-backed value: the entity id (also a
 * stable data hook) plus the callback that dispatches more-info. Clicking
 * the control must not toggle an enclosing `<details>` panel.
 */
export interface MoreInfoTarget {
  entityId: string;
  /** Native tooltip explaining what opens. */
  title?: string;
  /** Distinct accessible name for the activation control. */
  ariaLabel?: string;
  onClick: () => void;
}

/**
 * Collapsible data section — collapsed by default, native `details`. The
 * summary row carries the section icon + title left and the live summary
 * (e.g. median temperature) right; `chart` (optional 24h sparkline)
 * renders at the top of the expanded body, edge-to-edge. An entity-backed
 * summary renders as a button that opens more-info without toggling the
 * details panel; synthetic/aggregate summaries stay inert.
 */
export function dataPanel(
  key: string,
  icon: string,
  label: string,
  summary: string,
  rows: TemplateResult | TemplateResult[],
  chart?: TemplateResult,
  /** Pre-paint restored state — avoids the open flicker. */
  open?: boolean,
  /** toggle handler: persists via `setPanelPref` in the card. */
  onToggle?: (open: boolean) => void,
  /** Entity-backed summary activation (optional; inert when omitted). */
  summaryTarget?: MoreInfoTarget,
): TemplateResult {
  const summaryBody =
    summaryTarget === undefined
      ? html`<span class="panel-summary">${summary}</span>`
      : html`<button
          type="button"
          class="panel-summary panel-summary-activate"
          data-entity-id=${summaryTarget.entityId}
          title=${summaryTarget.title ?? nothing}
          aria-label=${summaryTarget.ariaLabel ??
          `Open ${label} details: ${summary}`}
          @click=${(event: Event) => {
            // The summary is interactive content inside <summary>; keep the
            // details toggle from firing while the button activates more-info.
            event.preventDefault();
            event.stopPropagation();
            summaryTarget.onClick();
          }}
        >${summary}</button>`;
  return html`<details
    class="panel"
    data-panel=${key}
    ?open=${open === true ? true : undefined}
    @toggle=${onToggle
      ? (event: Event) => {
          onToggle((event.target as HTMLDetailsElement).open);
        }
      : nothing}
  >
    <summary>
      ${unsafeHTML(ICONS.chevron)}
      <span class="panel-icon">${unsafeHTML(icon)}</span>
      <span class="panel-label">${label}</span>
      ${summaryBody}
    </summary>
    <div class="panel-body">
      ${chart ?? nothing}
      ${rows}
    </div>
  </details>`;
}

/**
 * Hero circle gauge (ha-homelab-server-card idiom): 64-unit
 * viewBox ring rotated -90° (12 o'clock start), track at 12% fg, value
 * arc with rounded caps via dasharray, value centered, label under the
 * ring. `fraction` 0..1; null ⇒ empty arc, dash for the value.
 */
export function circleStat(
  key: string,
  label: string,
  value: string,
  fraction: number | null,
  /** Native-tooltip metric explanation. */
  title?: string,
  entityId?: string,
  onClick?: () => void,
): TemplateResult {
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const pct = fraction === null ? 0 : Math.min(1, Math.max(0, fraction));
  const dash = `${(circumference * pct).toFixed(2)} ${circumference.toFixed(2)}`;
  const body = html`<span class="circle-ring">
      <svg viewBox="0 0 64 64" role="img" aria-label="${label} ${value}">
        <circle class="ring-track" cx="32" cy="32" r="${radius}"></circle>
        <circle
          class="ring-value"
          cx="32"
          cy="32"
          r="${radius}"
          stroke-dasharray=${dash}
        ></circle>
      </svg>
      <span class="ring-value-text mono">${value}</span>
    </span>
    <span class="circle-label">${label}</span>`;
  if (onClick === undefined) {
    return html`<div class="circle-stat" data-stat=${key} title=${title}>
      ${body}
    </div>`;
  }
  return html`<button
    type="button"
    class="circle-stat stat-cell"
    data-stat=${key}
    data-entity-id=${entityId ?? nothing}
    title=${title}
    aria-label="${label} ${value}"
    @click=${onClick}
  >
    ${body}
  </button>`;
}

/** The circle row: single line, no wrap, one cell per hero stat. */
export function circleRow(stats: TemplateResult[]): TemplateResult {
  return html`<div class="circles" role="group" aria-label="Hero statistics">
    ${stats}
  </div>`;
}

/** One hero gauge, renderer-agnostic: the card resolves value+fraction
 * (the card-specific part); the hero KIND is pure presentation. */
export interface GaugeSpec {
  key: string;
  label: string;
  value: string;
  fraction: number | null;
  /** Native-tooltip explanation. */
  title?: string;
  /** Backing entity id — exposed as a data hook and click target. */
  entityId?: string;
  /** More-info activation; omitted ⇒ non-interactive stat cell. */
  onClick?: () => void;
}

/** Render resolved gauges in the given hero style — the shared ladder
 * body (chips/bars/circles). Empty result ⇒ nothing. */
export function renderHero(
  specs: GaugeSpec[],
  hero: "chips" | "bars" | "circles",
): TemplateResult | typeof nothing {
  const cells = specs.map(
    ({ key, label, value, fraction, title, entityId, onClick }) => {
      switch (hero) {
        case "chips":
          return miniStat(key, label, value, title, entityId, onClick);
        case "bars":
          return metricRow(key, label, value, fraction, title, entityId, onClick);
        default:
          return circleStat(
            key,
            label,
            value,
            fraction,
            title,
            entityId,
            onClick,
          );
      }
    },
  );
  if (cells.length === 0) return nothing;
  switch (hero) {
    case "chips":
      return html`<div class="mini-stats">${cells}</div>`;
    case "bars":
      return html`<div class="metrics">${cells}</div>`;
    default:
      return circleRow(cells);
  }
}

/** Hover/keyboard value metadata — the entity's honest unit/currency. */
export interface ChartValueMeta {
  /** Entity `unit_of_measurement` when present (never guessed). */
  unit?: string;
  /** Display currency code for money sections (costs). */
  currency?: string;
}

/**
 * Section sparkline: edge-to-edge history line with gradient fill on
 * a 100×40 stretched box (non-scaling stroke keeps the weight honest).
 * The point budget (`maxPoints`, the card's chart density) decimates
 * recorder-density series to ~1 segment per half-bucket — min-max
 * pairing keeps every peak; time-based x keeps gaps honest. Fewer than
 * two points ⇒ the honest-empty note.
 *
 * Hover/touch/keyboard readout: pointer x maps through the root's
 * bounding box (the svg stretches with preserveAspectRatio=none) to the
 * nearest decimated point by timestamp; the crosshair, marker and
 * tooltip show its timestamp + value/unit, and keyboard arrows step the
 * same readout while the chart button is focused. The button's click
 * activation stays intact; Escape/pointerleave clear the readout.
 */
export function sectionChart(
  section: string,
  points: readonly { t: number; v: number }[],
  gradientId: string,
  maxPoints: number = CHART_DENSITY_POINTS[DEFAULT_CHART_DENSITY],
  /** Entity-backed chart activation (optional; inert when omitted). */
  target?: MoreInfoTarget,
  /** Entity unit/currency metadata for honest tooltip values. */
  meta?: ChartValueMeta,
): TemplateResult {
  const wrap = (
    content: TemplateResult,
    handlers?: {
      pointermove?: (event: PointerEvent) => void;
      pointerdown?: (event: PointerEvent) => void;
      pointerleave?: (event: PointerEvent) => void;
      pointercancel?: (event: PointerEvent) => void;
      keydown?: (event: KeyboardEvent) => void;
      blur?: (event: FocusEvent) => void;
    },
  ): TemplateResult => {
    const onPointerMove = handlers?.pointermove === undefined
      ? nothing
      : handlers.pointermove;
    const onPointerDown = handlers?.pointerdown === undefined
      ? nothing
      : handlers.pointerdown;
    const onPointerLeave = handlers?.pointerleave === undefined
      ? nothing
      : handlers.pointerleave;
    const onPointerCancel = handlers?.pointercancel === undefined
      ? nothing
      : handlers.pointercancel;
    const onKeyDown = handlers?.keydown === undefined ? nothing : handlers.keydown;
    const onBlur = handlers?.blur === undefined ? nothing : handlers.blur;
    if (target === undefined) {
      return html`<div class="section-chart-shell">
        <div
          class="section-chart"
          data-section-chart=${section}
          @pointermove=${onPointerMove}
          @pointerdown=${onPointerDown}
          @pointerleave=${onPointerLeave}
          @pointercancel=${onPointerCancel}
        >
          ${content}
        </div>
        <span class="chart-live sr-only" role="status" aria-live="polite"></span>
      </div>`;
    }
    return html`<div class="section-chart-shell">
      <button
        type="button"
        class="section-chart section-chart-activate"
        data-section-chart=${section}
        data-entity-id=${target.entityId}
        title=${target.title ?? nothing}
        aria-label=${target.ariaLabel ?? `Open ${section} chart details`}
        @click=${target.onClick}
        @pointermove=${onPointerMove}
        @pointerdown=${onPointerDown}
        @pointerleave=${onPointerLeave}
        @pointercancel=${onPointerCancel}
        @keydown=${onKeyDown}
        @blur=${onBlur}
      >
        ${content}
      </button>
      <span class="chart-live sr-only" role="status" aria-live="polite"></span>
    </div>`;
  };
  if (points.length < 2) {
    return wrap(html`<div class="chart-empty">no history</div>`);
  }
  const pts = decimatePoints(points, maxPoints);
  const values = pts.map((point) => point.v);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const t0 = pts[0]!.t;
  const t1 = pts[pts.length - 1]!.t;
  const tSpan = Math.max(1, t1 - t0);
  const rawCoords = pts.map((point) => {
    // time-x: uneven recorder gaps render where they happened
    const x = ((point.t - t0) / tSpan) * 100;
    const y = 36 - ((point.v - min) / span) * 32; // 4px pads in the 40 box
    return { x, y };
  });
  const coords = rawCoords.map(
    ({ x, y }) => `${x.toFixed(2)} ${y.toFixed(2)}`,
  );
  const line = `M${coords.join(" L")}`;
  const area = `${line} L100 40 L0 40 Z`;
  const formatValue = (value: number): string =>
    fmtChartValue(value, meta?.unit, meta?.currency);
  const readout = new ChartReadout(pts, rawCoords, formatValue);
  const handlers = {
    pointermove: (event: PointerEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.showFromPointer(root, event.clientX);
    },
    pointerdown: (event: PointerEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.showFromPointer(root, event.clientX);
    },
    pointerleave: (event: PointerEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.clear(root);
    },
    pointercancel: (event: PointerEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.clear(root);
    },
    keydown: (event: KeyboardEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.handleKeyDown(root, event);
    },
    blur: (event: FocusEvent): void => {
      const root = event.currentTarget as HTMLElement | null;
      if (root !== null) readout.clear(root);
    },
  };
  return wrap(
    html`<svg
        viewBox="0 0 100 40"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id=${gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop
              offset="0%"
              stop-color="var(--jolt-accent)"
              stop-opacity="0.28"
            ></stop>
            <stop
              offset="100%"
              stop-color="var(--jolt-accent)"
              stop-opacity="0.02"
            ></stop>
          </linearGradient>
        </defs>
        <path class="chart-area" d=${area} fill=${`url(#${gradientId})`}></path>
        <path
          class="chart-line"
          d=${line}
          vector-effect="non-scaling-stroke"
        ></path>
        <line
          class="chart-crosshair"
          x1="0"
          y1="0"
          x2="0"
          y2="40"
          vector-effect="non-scaling-stroke"
          hidden
        ></line>
      </svg>
      <span class="chart-marker" hidden aria-hidden="true"></span>
      <span class="chart-tooltip" hidden aria-hidden="true">
        <span class="chart-tip-time"></span>
        <span class="chart-tip-value mono"></span>
      </span>`,
    handlers,
  );
}

/** One panel data row; `clickable` renders a button (fires `onClick`). */
export function dataRow(
  label: string,
  value: string | TemplateResult,
  onClick?: () => void,
  dotClass?: string,
  /** One-line plain-language metric explanation (native tooltip). */
  title?: string,
  /** Backing entity id — exposed as a stable data hook. */
  entityId?: string,
  /** Distinct accessible name for activation rows (optional). */
  ariaLabel?: string,
): TemplateResult {
  const dot =
    dotClass === undefined
      ? html``
      : html`<span class=${`dot ${dotClass}`} aria-hidden="true"></span>`;
  const tip = title ?? nothing;
  const entityAttr = entityId === undefined ? nothing : entityId;
  if (onClick === undefined) {
    return html`<div class="row" title=${tip} data-entity-id=${entityAttr}>
      ${dot}<span class="rlabel">${label}</span
      ><span class="rval mono">${value}</span>
    </div>`;
  }
  return html`<button
    type="button"
    class="row"
    title=${tip}
    data-entity-id=${entityAttr}
    aria-label=${ariaLabel ?? nothing}
    @click=${onClick}
  >
    ${dot}<span class="rlabel">${label}</span
    ><span class="rval mono">${value}</span>
  </button>`;
}

// ── Kebab menu (the ONE menu component for both cards) ─────────────────

/** DOM id linking the trigger to its menu (`aria-controls`). Unique per
 * shadow root — each card renders exactly one menu. */
const MENU_ID = "jolt-menu";

/** The menu's item buttons, in DOM order. */
function menuItemsIn(root: ParentNode): HTMLButtonElement[] {
  return Array.from(
    root.querySelectorAll<HTMLButtonElement>(`#${MENU_ID} button`),
  );
}

/** Menu-side keys (APG menu-button): ArrowDown/Up walk the items with
 * wrap; Escape closes AND returns focus to the trigger. */
function menuKeydown(event: KeyboardEvent, close: () => void): void {
  const key = event.key;
  if (key !== "ArrowDown" && key !== "ArrowUp" && key !== "Escape") return;
  const menu = event.currentTarget as HTMLElement;
  if (key === "Escape") {
    close();
    // the trigger persists across the re-render — focus it directly
    const root = menu.getRootNode();
    if (root instanceof ShadowRoot) {
      root.querySelector<HTMLButtonElement>(".menu-btn")?.focus();
    }
    return;
  }
  const items = Array.from(menu.querySelectorAll<HTMLButtonElement>("button"));
  const current = items.indexOf(event.target as HTMLButtonElement);
  if (current === -1) return; // keydown on the container, not an item
  if (items.length < 2) return; // nowhere to move
  event.preventDefault();
    const next =
    key === "ArrowDown"
      ? items[(current + 1) % items.length]
      : items[(current - 1 + items.length) % items.length];
  next?.focus();
}

/** Trigger-side keys: while open, ArrowDown/Up walk INTO the items
 * (first/last); Escape closes via the card's toggle. Closed, the native
 * `<button>` activation owns Enter/Space — no handling. */
function triggerKeydown(
  event: KeyboardEvent,
  onToggle: () => void,
  open: boolean,
): void {
  if (!open) return;
  if (event.key === "Escape") {
    onToggle(); // the menu is open — toggling closes it
    return;
  }
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const root = (event.currentTarget as HTMLElement).getRootNode();
  const items = root instanceof ShadowRoot ? menuItemsIn(root) : [];
  const target = event.key === "ArrowDown" ? items[0] : items[items.length - 1];
  if (target === undefined) return; // menu not rendered yet
  event.preventDefault();
  target.focus();
}

/** The ⋮ trigger — identical markup on both cards. `open` drives
 * `aria-expanded`; `aria-controls` links to the menu id. Keyboard: the
 * native button activation opens (Enter/Space/click); the APG
 * menu-button keys ride `triggerKeydown`. */
export function kebabButton(
  onToggle: () => void,
  open?: boolean,
): TemplateResult {
  return html`<button
    type="button"
    class="menu-btn"
    aria-label="Card menu"
    aria-haspopup="menu"
    aria-expanded=${open === true ? "true" : "false"}
    aria-controls=${MENU_ID}
    @click=${onToggle}
    @keydown=${(event: KeyboardEvent) =>
      triggerKeydown(event, onToggle, open === true)}
  >
    ⋮
  </button>`;
}

/** One entry of the kebab dropdown; the icon is mandatory — the menu is
 * iconified by contract (device-card parity CR). */
export interface KebabAction {
  icon: string;
  label: string;
  action: () => void;
}

/**
 * The shared kebab dropdown body. `groups` are existence-gated sections,
 * joined by separators (never leading/trailing; empties skipped). The
 * open-state + outside-dismiss stay card-side; every action fires and then
 * `close` hides the menu. Keyboard: ArrowUp/Down walk the items (wrap),
 * Escape closes and refocuses the trigger (APG menu-button) — see
 * `menuKeydown`.
 */
export function kebabMenu(
  groups: KebabAction[][],
  close: () => void,
): TemplateResult {
  const separator = html`<hr aria-hidden="true" />`;
  const nodes: unknown[] = [];
  for (const group of groups) {
    if (group.length === 0) continue;
    if (nodes.length > 0) nodes.push(separator);
    for (const entry of group) {
      nodes.push(html`<button
        type="button"
        role="menuitem"
        @click=${() => {
          entry.action();
          close();
        }}
      >
        ${unsafeHTML(entry.icon)}${entry.label}
      </button>`);
    }
  }
  return html`<div
    class="menu"
    role="menu"
    id=${MENU_ID}
    @keydown=${(event: KeyboardEvent) => menuKeydown(event, close)}
  >
    ${nodes}
  </div>`;
}

/**
 * Chrome for the visual editors. The editors are stock HA: they render a
 * single `ha-form` (the frontend's own form element — native entity picker,
 * select, switch, expansion panels, textfields), so the host only needs to
 * be a block. The bespoke form CSS is gone with the bespoke controls.
 */
export const editorStyles = css`
  :host {
    display: block;
  }
  /* The identity row (image picker) sits above the ha-form — ha-form rows
   * carry their own spacing; give the row the same rhythm. */
  ha-generic-picker.field-row {
    display: block;
    margin-bottom: 16px;
  }
`;

/**
 * UI label of one `gpu_clock` select option: the MHz preset verbatim, the
 * sentinel `default` (the power mode's own cap) capitalized for the menu.
 * The value side stays the entity option string, `default` bare.
 */
export function clockOptionLabel(option: string): string {
  return option === "default" ? "Default" : option;
}

/**
 * One-line plain-language explanations for every metric row; native
 * `title` tooltips, no duplicates where a more specific one exists.
 */
export const TIPS = {
  cpu: "CPU utilization across all cores",
  gpu: "GPU utilization as reported by the driver",
  memory: "Memory share of the capacity the module reports",
  power: "Instant onboard module/GPU power draw (not wall power)",
  temp: "Zone temperature from the onboard thermal sensors",
  gpuTemp: "GPU temperature from the onboard thermal sensor",
  cpuTemp: "CPU temperature from the onboard thermal sensor",
  socTemp:
    "CPU/SoC temperature from the board thermal zone (no dedicated CPU sensor)",
  prefill: "Summed prefill tokens/s across every engine and model",
  decode: "Summed decode tokens/s across every engine and model",
  cpuFreq: "Fastest per-core frequency, from the governor's kHz map",
  gpuFreq: "GPU frequency as reported by the clock subsystem",
  jetson: "The jetson_clocks locked-frequency performance switch",
  gpuClock: "GPU clock preset; default = the power mode's own maximum",
  rail: "Power draw on this voltage rail",
  powerMode: "The power envelope the device is running in",
  fanPercent: "Fan duty cycle",
  fanRpm: "Tachometer revolutions per minute",
  fanPreset: "The fan's configured speed profile",
  hostname: "The board's network hostname",
  ip: "Primary LAN address",
  connect: "Cluster membership over the ConnectX-7 link",
  system: "The operating system the device runs",
  jetpack: "The JetPack / CUDA release the board runs",
  l4t: "The Linux-for-Tegra board-support package version",
  throttle: "Thermal-throttle flag — on while a zone sits at its trip point",
  ocEvents: "Over-current events per counter (cumulative since driver load)",
  engine: "Hardware block load; frequency detail rides the entity attributes",
  codec: "Hardware codec block utilization (NVML)",
} as const;
