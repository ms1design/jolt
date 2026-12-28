/**
 * Visual editor for `jolt-device-card` (standard lovelace custom-card
 * editor conventions: `setConfig` in, `config-changed` custom event out).
 *
 * Native HA form — contributors docs, card-editor §"A visual editor with
 * a form": the editor renders ONE `ha-form`, the frontend's own form
 * element, driven by a schema. It is a lazy-loaded GLOBAL custom element
 * (referenced by tag only, never imported — the HA frontend provides it at
 * runtime; custom-ui §"Which tools to use" warns ha-* elements are not a
 * promised API). The schema maps the card config onto the built-in
 * controls:
 *
 * - device: the DEVICE picker restricted to the integration's own
   devices, cluster devices EXCLUDED (those belong to the cluster card's
   editor). Registry-backed, it is a dropdown of the `joltDevices()` set
   minus `clusterDevices()` — one option per Jetson device, zero foreign
   devices and no cluster hubs, and the picked value IS the device id the
   card binds (no entity projection). Without a registry (no `callWS`)
   the integration-filtered native device picker stands in — the two-tier
   shape the cluster editor mirrors for cluster devices.
 * - variant: dropdown select (`mode: "dropdown"` — the selector default is
 *   a radio list under 5 options); name/accent: textfields; gauges/panels:
 *   boolean selectors (ha-switch) inside ha-expansion-panel groups.
 *
 * Lazy-loading: ha-form is defined in the card dialog context (static
 * import chain: edit dialog → card element editor → visibility editor →
 * conditions editor → condition types → ha-form); the selector
 * sub-elements load through ha-form/ha-selector's own machinery when the
 * schema renders. The whenDefined guard upgrades a late definition; if
 * the element never lands, the editor stays inert and the dialog's own
 * YAML mode (provided by hui-element-editor) keeps the config editable —
 * this element is the GUI form only, per the docs.
 */

import { html } from "lit";
import { resolveHeader, resolveHero } from "./card-ui";
import {
  CHART_DENSITY_KEYS,
  CHART_HOUR_CHOICES,
  DEFAULT_CHART_DENSITY,
  DEFAULT_CHART_HOURS,
  normalizeChart,
  normalizeDensity,
} from "./charts";
import {
  CARD_TYPE,
  CHART_SECTION_KEYS,
  DEFAULT_GAUGE_KEYS,
  DEVICE_PANEL_KEYS,
  EDITOR_TAG,
  GAUGE_KEYS,
  ChartSectionKey,
} from "./const";
import {
  chartCandidates,
  clusterDevices,
  joltDevices,
} from "./ha-data";
import { parseFiniteNumber } from "./format";
import {
  pickerRowRenderer,
  pickerValueRendererFor,
  type JoltPickerItem,
} from "./image-picker";
import { deviceImage } from "./device-images";
import { JoltEditorBase } from "./editor-base";
import { RegistryBindingController } from "./registry-binding";
import {
  HELPER_TEXTS,
  HEADER_OPTIONS,
  HERO_STATS_OPTIONS,
  canonicalSelection,
  heroOptions,
  headerPatch,
  selectionFromConfig,
  stripHeader,
  withoutLegacyKeys,
} from "./editor-common";
import type {
  EditorFormData,
  HaFormSchemaEntry,
  JoltDeviceCardConfig,
} from "./types";

// image_plate: default OFF (bare hero) — absent reads as unchecked,
// which IS the default; no pin needed.
const DEFAULT_CONFIG: JoltDeviceCardConfig = { type: CARD_TYPE };

/** Back-compat re-export (tests import the table via the editor). */
export { FIELD_LABELS } from "./editor-common";

/** Multi-select options, labeled from the shared FIELD_LABELS table —
 * the hero `fan` key labeled plain "Fan" (the section keeps
 * "Fan & Cooling" via the shared table). */
const HERO_STAT_OPTIONS = heroOptions(GAUGE_KEYS, { fan: "Fan" });
const SECTION_OPTIONS = heroOptions(DEVICE_PANEL_KEYS);

/** 1h…7d ladder; values are strings (selector-select contract), hours
 * parsed back to numbers on write. */
const HOUR_OPTIONS = CHART_HOUR_CHOICES.map((hours) => ({
  value: String(hours),
  label: hours < 24 ? `${hours} h` : `${hours / 24} d`,
}));

/** Chart-density ladder — the select sits atop the charts expandable. */
const DENSITY_OPTIONS = CHART_DENSITY_KEYS.map((key) => ({
  value: key,
  label:
    key === "balanced"
      ? "Balanced (default)"
      : key === "full"
        ? "Full (every point)"
        : key.charAt(0).toUpperCase() + key.slice(1),
}));

/**
 * The editor's form schema. The identity field (device) is NOT here — it
 * renders as the image picker row above the form (`identityRow`), which the
 * native select selector cannot carry (see `image-picker.ts`). Per-section
 * chart rows stack VERTICALLY
 * (boolean, then device-filtered entity picker, then range dropdown —
 * each a full-width row with its label above). The entity pickers only
 * list the device's entities FITTING the section (attribute-derived — see
 * `chartCandidates`).
 */
function buildSchema(
  chartCandidatesBySection: Record<string, string[]>,
  /** Chart sub-fields reveal only when the section's switch is on —
   * the native ha-form pattern (schema recomputed from the data; values
   * retained while hidden). */
  chartsOpen: Partial<Record<ChartSectionKey, boolean>> = {},
): readonly HaFormSchemaEntry[] {
  const chartRows: HaFormSchemaEntry[] = [
    {
      // Card-level point budget for every sparkline (see
      // `CHART_DENSITY_POINTS`); lives inside the charts expandable —
      // it only means something when a chart exists.
      name: "chart_density",
      selector: {
        select: { mode: "dropdown", options: DENSITY_OPTIONS },
      },
    } as HaFormSchemaEntry,
  ];
  for (const section of CHART_SECTION_KEYS) {
    chartRows.push({ name: `chart_${section}`, selector: { boolean: {} } });
    if (chartsOpen[section] !== true) continue;
    chartRows.push(
      {
        name: `chart_${section}_entity`,
        selector: {
          entity: {
            include_entities: chartCandidatesBySection[section] ?? [],
          },
        },
      },
      {
        name: `chart_${section}_hours`,
        selector: { select: { mode: "dropdown", options: HOUR_OPTIONS } },
      },
    );
  }
  return [
    {
      // The name override is its own fullwidth row.
      type: "grid",
      name: "",
      flatten: true,
      schema: [{ name: "name", selector: { text: {} } }],
    },
    {
      // Hero style and header layout share ONE 2-col row (stacks ≤480px).
      // The hero style carries the density (see `resolveHero`); `variant`
      // is legacy-load-only and never written.
      type: "grid",
      name: "",
      flatten: true,
      schema: [
        {
          name: "stats",
          selector: { select: { mode: "dropdown", options: HERO_STATS_OPTIONS } },
        },
        {
          name: "header",
          selector: { select: { mode: "dropdown", options: [...HEADER_OPTIONS] } },
        },
      ],
    },
    {
      // No `name`: the multi-select leaf reads the TOP-LEVEL `gauges` key —
      // a named expandable nests sub-data (data.gauges.gauges), which
      // renders as an empty selection.
      type: "expandable",
      title: "Hero stats",
      // ONE multi-select (ha-selector-select multiple renders the chip-set
      // UI and emits arrays on frontend 20250109.2) instead of a boolean
      // per stat. Selection ⇒ the canonical `gauges` array — order-bearing;
      // the selection order is the hero render order.
      schema: [
        {
          name: "gauges",
          selector: {
            select: {
              // `mode:"dropdown"` forces the combobox+chip skin at ANY
              // option count. Without it ha-selector-select auto-picks by
              // count — <=5 options render the plain checkbox list, and the
              // 4-key hero loses the autocomplete-chip UI the >5 Sections
              // list gets: multiple+dropdown => ha-sortable+ha-combo-box,
              // chips in value-array order.
              multiple: true,
              mode: "dropdown",
              options: HERO_STAT_OPTIONS,
            },
          },
        } as HaFormSchemaEntry,
      ],
    },
    {
      type: "expandable",
      title: "Sections",
      // Multi-select writing the CANONICAL `sections` list; the legacy
      // `panels` map is honored on load and dropped on write.
      schema: [
        {
          name: "sections",
          selector: {
            select: { multiple: true, options: SECTION_OPTIONS },
          },
        } as HaFormSchemaEntry,
      ],
    },
    { type: "expandable", name: "charts", title: "Section charts", schema: chartRows },
    { name: "image_plate", selector: { boolean: {} } },
    { name: "accent", selector: { text: {} } },
  ];
}

export class JoltDeviceCardEditor extends JoltEditorBase<
  JoltDeviceCardConfig,
  EditorFormData
> {
  constructor() {
    super({ ...DEFAULT_CONFIG });
  }

  /** Entity-registry lifecycle: fetch-once-per-connection, race-safe
   * (backs the image picker's device list, as the cluster editor's does). */
  private _registry = new RegistryBindingController(this, () => this._hass);

  // ── identity row: the image picker (see `identityRow`) ─────────────────

  /** Non-cluster integration devices, named, imaged, sorted. */
  private _identityItems(): JoltPickerItem[] {
    if (this._hass === undefined) return [];
    const clusterIds = new Set(
      clusterDevices(this._hass, this._registry.registry).map((d) => d.id),
    );
    return joltDevices(this._hass, this._registry.registry)
      .filter((device) => !clusterIds.has(device.id))
      .map((device) => {
        const name = device.name_by_user || device.name || device.id;
        return {
          id: device.id,
          primary: name,
          secondary: device.model ?? undefined,
          image: deviceImage(device.name, device.model) ?? undefined,
        };
      })
      .sort((a, b) => a.primary.localeCompare(b.primary));
  }

  /** Stable hooks — the picker diffs property identity across renders. */
  private _pickerItems = (): JoltPickerItem[] => this._identityItems();
  private _pickerRows = (item: JoltPickerItem): unknown =>
    pickerRowRenderer(item);
  private _pickerValue = (value: string): unknown =>
    pickerValueRendererFor(this._identityItems())(value);
  private _onPick = (event: Event): void => {
    const detail = (
      event as CustomEvent<{ value?: string }>
    ).detail as { value?: string };
    if (!detail) return; // no detail ⇒ not a picker value event
    const id = detail.value;
    this._fireChange({
      device: typeof id === "string" && id !== "" ? id : "",
    });
  };

  /** The image picker row — the native select selector cannot carry the
   * device renders, so the identity field lives outside the ha-form
   * (module doc). The value binds `config.device` directly; form edits
   * never touch it (no `device` key in the form data). */
  protected override identityRow(): unknown {
    return html`
      <ha-generic-picker
        class="field-row"
        aria-label="Jetson device"
        .label=${"Jetson device"}
        .helper=${"Jetson devices of the integration — cluster devices are the Cluster Card's field"}
        .placeholder=${"Select device"}
        .searchLabel=${"Search"}
        .notFoundLabel=${"No matching devices"}
        .emptyLabel=${"No devices found"}
        .value=${this._config.device}
        .getItems=${this._pickerItems}
        .rowRenderer=${this._pickerRows}
        .valueRenderer=${this._pickerValue}
        @value-changed=${this._onPick}
      ></ha-generic-picker>
    `;
  }

  /** Schema cache, keyed on device + chart state + candidate lists —
   * chart toggles, device picks and hass/registry/state changes reshape
   * the entity pickers. */
  private _schemaSig: string | undefined;
  private _schema: readonly HaFormSchemaEntry[] | undefined;

  private _chartsSignature(
    open: Partial<Record<ChartSectionKey, boolean>>,
    candidates: Record<string, string[]>,
  ): string {
    return CHART_SECTION_KEYS.map(
      (section) =>
        `${open[section] === true ? 1 : 0}:${JSON.stringify(candidates[section] ?? [])}`,
    ).join("|");
  }

  protected override _schemaFor(): readonly HaFormSchemaEntry[] {
    const device = this._config.device;
    const hass = this._hass;
    // Chart-override pickers offer only THIS device's entities FITTING
    // the section (device_class/unit-derived); unknown device ⇒ empty lists.
    // Candidates are re-read every render so registry/state/entity arrivals
    // invalidate the cached schema via the signature below.
    const empty: Record<string, string[]> = {};
    const candidates =
      device === undefined || device === "" || hass === undefined
        ? empty
        : (Object.fromEntries(
            CHART_SECTION_KEYS.map((section) => [
              section,
              chartCandidates(
                hass,
                device,
                section,
                this._registry.registry,
              ),
            ]),
          ) as Record<string, string[]>);
    const open = Object.fromEntries(
      CHART_SECTION_KEYS.map((section) => [
        section,
        normalizeChart(this._config.charts?.[section]) !== null,
      ]),
    ) as Partial<Record<ChartSectionKey, boolean>>;
    const signature = `${device ?? ""}#${this._chartsSignature(open, candidates)}`;
    if (this._schema === undefined || this._schemaSig !== signature) {
      this._schema = buildSchema(candidates, open);
      this._schemaSig = signature;
    }
    return this._schema;
  }

  /** Per-editor helper copy (field-specific hints) — a field so the
   * base's render binding needs no `.bind`. */
  protected readonly computeHelper = (
    schema: { name?: string },
  ): string | undefined => {
    if (schema.name === "gauges") return HELPER_TEXTS.gauges;
    if (schema.name === "sections") return HELPER_TEXTS.sections;
    if (schema.name?.endsWith("_entity")) {
      return "Blank: the section's default sensor";
    }
    if (schema.name?.endsWith("_hours")) {
      return "History window the sparkline fetches";
    }
    return undefined;
  };

  /** config → form data. The visibility maps project into
   * multi-select ARRAYS (canonical `sections` list; legacy `panels` map
   * ⇒ selection), and charts normalize through the canonical spec
   * (legacy bool/string included) — the form always edits the resolved
   * shape. */
  protected formData(): EditorFormData {
    const config = this._config;
    const charts: Record<string, unknown> = {};
    for (const section of CHART_SECTION_KEYS) {
      const spec = normalizeChart(config.charts?.[section]);
      charts[`chart_${section}`] = spec !== null;
      charts[`chart_${section}_entity`] = spec?.entity ?? "";
      const hours = spec?.hours ?? DEFAULT_CHART_HOURS;
      // Non-ladder hours (hand-written YAML) pass through; the dropdown
      // shows blank until a ladder stop is picked.
      charts[`chart_${section}_hours`] = String(hours);
    }
    // the density rides the charts object (the select lives in its
    // expandable); normalized so legacy/garbage reads as balanced
    charts.chart_density = normalizeDensity(config.chart_density);
    // gauges is ORDER-bearing — an array config loads AS the
    // selection (shared `selectionFromConfig`); the legacy map stays
    // visibility-only in canonical order.
    const gaugesSelection = selectionFromConfig(
      GAUGE_KEYS,
      config.gauges as string[] | Record<string, boolean | undefined>,
      DEFAULT_GAUGE_KEYS,
    );
    const sectionsSelection = selectionFromConfig(
      DEVICE_PANEL_KEYS,
      config.sections ?? config.panels,
    );
    return {
      name: config.name,
      header: resolveHeader(config),
      // the hero style RESOLVES the legacy density (variant/compact map)
      stats: resolveHero(config),
      gauges: [...gaugesSelection],
      sections: [...sectionsSelection],
      charts,
      image_plate: config.image_plate === true,
      accent: config.accent,
    };
  }

  /** ha-form `value-changed` → the config patch for `_fireChange`.
   * Writes the CANONICAL shapes only: `sections` list (legacy `panels`
   * dropped), `gauges` as the ORDER-BEARING selection array (no
   * map, no extras — canonical out), charts as
   * `{enabled, entity?, hours}` objects —
   * disabled sections emit no key at all. */
  protected configFromForm(
    data: EditorFormData,
  ): Partial<JoltDeviceCardConfig> {
    const record = data.charts as Record<string, unknown> | undefined;
    const charts: NonNullable<JoltDeviceCardConfig["charts"]> = {};
    for (const section of CHART_SECTION_KEYS) {
      if (record?.[`chart_${section}`] !== true) continue;
      const entity = record?.[`chart_${section}_entity`];
      const hoursRaw = record?.[`chart_${section}_hours`];
      const hoursParsed = parseFiniteNumber(hoursRaw);
      const spec: { enabled: true; entity?: string; hours: number } = {
        enabled: true,
        hours:
          hoursParsed !== null && hoursParsed > 0
            ? hoursParsed
            : DEFAULT_CHART_HOURS,
      };
      if (typeof entity === "string" && entity !== "") spec.entity = entity;
      charts[section] = spec;
    }
    // gauges is ORDER-bearing — the selection array IS the config
    // (shared `canonicalSelection`: selection order = render order;
    // canonical out only, mirroring `sections`).
    const gauges = canonicalSelection(GAUGE_KEYS, data.gauges);
    // Sections: the multi-select IS the canonical list.
    const sections = canonicalSelection(DEVICE_PANEL_KEYS, data.sections) as JoltDeviceCardConfig["sections"];
    // The hero style IS the density — variant is legacy-load
    // only and never written.
    const stats = data.stats as JoltDeviceCardConfig["stats"];
    // Rebuild without the legacy map — the editor owns the canonical form.
    const rest = withoutLegacyKeys(
      this._config as unknown as Record<string, unknown>,
      ["panels", "variant", "compact"],
    );
    // header: emit ONLY when center — absent stays byte-equal to legacy
    // left configs (the card normalizes everything else to left). A left
    // write must also strip a header key arriving from YAML, or the
    // {...old,...patch} merge would resurrect it.
    const header = resolveHeader({
      header: data.header,
    }) as JoltDeviceCardConfig["header"];
    if (header !== "center") stripHeader(rest);
    // chart density: same strip-default contract — `balanced` writes no
    // key (the card normalizes everything to it), the ladder writes
    // canonical. A default write strips a key arriving from YAML.
    const density = normalizeDensity(
      (data.charts as Record<string, unknown> | undefined)?.chart_density,
    );
    if (density === DEFAULT_CHART_DENSITY) delete rest.chart_density;
    this._config = rest as unknown as JoltDeviceCardConfig;
    return {
      name: data.name,
      ...headerPatch(header),
      stats,
      gauges,
      sections,
      charts,
      ...(density !== DEFAULT_CHART_DENSITY ? { chart_density: density } : {}),
      image_plate: data.image_plate === true,
      accent: data.accent,
    };
  }
}

customElements.define(EDITOR_TAG, JoltDeviceCardEditor);

declare global {
  interface HTMLElementTagNameMap {
    "jolt-device-card-editor": JoltDeviceCardEditor;
  }
}
