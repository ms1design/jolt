/**
 * Visual editor for `jolt-cluster-card` — PARITY with the device editor
 * (`editor.ts`): the same native ha-form pattern, the same field kinds,
 * the same canonical writes. Shared machinery lives in `editor-common`
 * (labels, option ladders, visibility projection, CR guards).
 *
 * Cluster-specific:
 *
 * - cluster: the identity row is the image picker (see `image-picker.ts`) —
 *   the registry-derived `clusterDevices()` set (the same
 *   `cluster-<uuid>-<suffix>` detection the card itself binds through);
 *   standalone Orins and foreign devices never appear. The tower stacks
 *   one unit per member (`via_device` count). The native device-picker
 *   fallback is gone: the picker list derives from `hass.entities`
 *   platform tags, which every connected host serves.
 * - panels: the multi-select writes the CANONICAL `sections` list; the
 *   legacy `panels` map loads and is dropped on write (the card resolves
 *   through the shared `sectionVisible`).
 * - stats: full hero ladder — `circles` renders real rings card-side.
 *
 * Lazy-loading + YAML fallback: see the device editor header.
 */

import { html } from "lit";
import { resolveHeader, resolveHero } from "./card-ui";
import {
  CLUSTER_CARD_TYPE,
  CLUSTER_EDITOR_TAG,
  CLUSTER_GAUGE_KEYS,
  CLUSTER_PANEL_KEYS,
  DEFAULT_GAUGE_KEYS,
} from "./const";
import { clusterDevices, toArray } from "./ha-data";
import {
  CLUSTER_TOWER_IMAGE,
  pickerRowRenderer,
  pickerValueRendererFor,
  type JoltPickerItem,
} from "./image-picker";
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
  ClusterEditorFormData,
  HaFormSchemaEntry,
  HaDevice,
  JoltClusterCardConfig,
} from "./types";

// image_plate: default OFF (bare hero) — absent reads as unchecked,
// which IS the default; no pin needed.
const DEFAULT_CONFIG: JoltClusterCardConfig = { type: CLUSTER_CARD_TYPE };

const CLUSTER_STAT_OPTIONS = heroOptions(CLUSTER_GAUGE_KEYS, { fan: "Fan" });
const CLUSTER_SECTION_OPTIONS = heroOptions(CLUSTER_PANEL_KEYS);

/** Legacy `panels` maps: an explicit `interconnect: true` re-flags
 * `members` (the CR3-merged panel) — canonical lists never carry the
 * pre-merge key. */
function withLegacyInterconnect(
  config: JoltClusterCardConfig,
  selected: string[],
): string[] {
  if (
    Array.isArray(config.sections) ||
    config.panels?.interconnect !== true ||
    selected.includes("members")
  ) {
    return selected;
  }
  return ["members", ...selected];
}

/**
 * The schema: the identity field (cluster) lives in the image picker row
 * above the form (`identityRow`) — the native select selector cannot carry
 * the tower graphics (see `image-picker.ts`).
 */
function buildSchema(): readonly HaFormSchemaEntry[] {
  return [
    {
      // The name override is its own fullwidth row.
      type: "grid",
      name: "",
      flatten: true,
      schema: [{ name: "name", selector: { text: {} } }],
    },
    {
      // Hero style and header layout share ONE 2-col row (stacks ≤480px) —
      // identical to the device editor.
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
      // ONE multi-select — selection ⇒ the canonical `gauges` array,
      // order-bearing (the selection order is the hero render order).
      // No `name` on the wrapper: the leaf reads the top-level key.
      type: "expandable",
      title: "Hero stats",
      schema: [
        {
          name: "gauges",
          selector: {
            select: { multiple: true, mode: "dropdown", options: CLUSTER_STAT_OPTIONS },
          },
        } as HaFormSchemaEntry,
      ],
    },
    {
      // Multi-select writing the CANONICAL `sections` list (same chip UI as
      // the device editor's Sections — parity); the legacy `panels` map is
      // honored on load and dropped on write.
      type: "expandable",
      title: "Sections",
      schema: [
        {
          name: "sections",
          // `mode:"dropdown"` forces the chip combobox at ANY option count —
          // 4 keys would otherwise degrade to the checkbox list.
          selector: {
            select: { multiple: true, mode: "dropdown", options: CLUSTER_SECTION_OPTIONS },
          },
        } as HaFormSchemaEntry,
      ],
    },
    { name: "image_plate", selector: { boolean: {} } },
    { name: "accent", selector: { text: {} } },
  ];
}

export class JoltClusterCardEditor extends JoltEditorBase<
  JoltClusterCardConfig,
  ClusterEditorFormData
> {
  constructor() {
    super({ ...DEFAULT_CONFIG });
  }

  /** Entity-registry lifecycle: fetch-once-per-connection, race-safe
   * (backs the image picker's cluster list). */
  private _registry = new RegistryBindingController(this, () => this._hass);

  // ── identity row: the image picker (see `identityRow`) ─────────────────

  /** Confirmed clusters, tower-stacked per member count. */
  private _identityItems(): JoltPickerItem[] {
    if (this._hass === undefined) return [];
    const memberCount = (clusterId: string): number =>
      toArray(this._hass!.devices as Record<string, HaDevice>).filter(
        (device) => device.via_device_id === clusterId,
      ).length || 1;
    return clusterDevices(this._hass, this._registry.registry)
      .map((device) => ({
        id: device.id,
        primary: device.name_by_user || device.name || device.id,
        secondary: `${memberCount(device.id)} member${memberCount(device.id) === 1 ? "" : "s"}`,
        image: CLUSTER_TOWER_IMAGE,
        units: memberCount(device.id),
      }))
      .sort((a, b) => a.primary.localeCompare(b.primary));
  }

  /** Stable hooks — the picker diffs property identity across renders. */
  private _pickerItems = (): JoltPickerItem[] => this._identityItems();
  private _pickerRows = (item: JoltPickerItem): unknown =>
    pickerRowRenderer(item);
  private _pickerValue = (value: string): unknown =>
    pickerValueRendererFor(this._identityItems())(value);
  private _onPick = (event: Event): void => {
    const detail = (event as CustomEvent<{ value?: string }>).detail;
    if (!detail) return;
    const id = detail.value;
    this._fireChange({
      cluster: typeof id === "string" && id !== "" ? id : "",
    });
  };

  /** The image picker row — the tower-stacked cluster list (module doc). */
  protected override identityRow(): unknown {
    return html`
      <ha-generic-picker
        class="field-row"
        aria-label="Cluster device"
        .label=${"Cluster device"}
        .helper=${"Cluster devices of the integration — the card binds a cluster, members resolve through it"}
        .placeholder=${"Select cluster"}
        .searchLabel=${"Search"}
        .notFoundLabel=${"No matching clusters"}
        .emptyLabel=${"No clusters found"}
        .value=${this._config.cluster}
        .getItems=${this._pickerItems}
        .rowRenderer=${this._pickerRows}
        .valueRenderer=${this._pickerValue}
        @value-changed=${this._onPick}
      ></ha-generic-picker>
    `;
  }

  /** Schema cache: static shape (no data-derived rows) — build once. */
  private _schema: readonly HaFormSchemaEntry[] | undefined;

  protected override _schemaFor(): readonly HaFormSchemaEntry[] {
    if (this._schema === undefined) this._schema = buildSchema();
    return this._schema;
  }

  /** Per-editor helper copy (field-specific hints) — a field so the
   * base's render binding needs no `.bind`. */
  protected readonly computeHelper = (
    schema: { name?: string },
  ): string | undefined => {
    if (schema.name === "gauges") return HELPER_TEXTS.gauges;
    if (schema.name === "sections") return HELPER_TEXTS.sections;
    return undefined;
  };

  /** config → form data. Visibility maps project into the multi-select
   * ARRAYS (shared `selectionFromConfig`): canonical `sections`; legacy
   * `panels` ⇒ selection; `gauges` order-bearing on the array arm. The
   * cluster id is NOT form data — the identity row owns it (see
   * `identityRow`); form edits never clobber it. */
  protected formData(): ClusterEditorFormData {
    const config = this._config;
    return {
      name: config.name,
      header: resolveHeader(config),
      stats: resolveHero(config),
      gauges: selectionFromConfig(
        CLUSTER_GAUGE_KEYS,
        config.gauges as string[] | Record<string, boolean | undefined>,
        DEFAULT_GAUGE_KEYS,
      ),
      // legacy `panels` maps: an explicit `interconnect: true` re-flags
      // `members` (the merged panel) — the canonical list never carries
      // the pre-merge key
      sections: withLegacyInterconnect(config, selectionFromConfig(
        CLUSTER_PANEL_KEYS,
        config.sections ?? config.panels,
      )),
      image_plate: config.image_plate === true,
      accent: config.accent,
    };
  }

  /** ha-form `value-changed` → the config patch for `_fireChange`.
   * Canonical writes only — mirroring the device editor: `gauges`
   * order-bearing array, `sections` list (legacy `panels` dropped),
   * `stats` canonical density, `header` emitted center-only. The cluster
   * id is not form data — the identity row owns it; the patch omits it so
   * the `_fireChange` merge preserves the picker's value. */
  protected configFromForm(
    data: ClusterEditorFormData,
  ): Partial<JoltClusterCardConfig> {
    // Legacy density resolves BEFORE the strip — the first edit of a
    // variant-era config must still map onto `stats`.
    const legacyVariant = this._config.variant;
    const legacyCompact = this._config.compact;
    const rest = withoutLegacyKeys(
      this._config as unknown as Record<string, unknown>,
      LEGACY_KEYS,
    );
    // header: emit ONLY when center — absent stays byte-equal to legacy
    // left configs (the card normalizes everything else to left).
    const header = resolveHeader({ header: data.header });
    if (header !== "center") stripHeader(rest);
    this._config = rest as unknown as JoltClusterCardConfig;
    return {
      name: data.name,
      ...headerPatch(header),
      stats: resolveHero({
        stats: data.stats,
        variant: legacyVariant,
        compact: legacyCompact,
      }) as JoltClusterCardConfig["stats"],
      gauges: canonicalSelection(CLUSTER_GAUGE_KEYS, data.gauges),
      sections: canonicalSelection(
        CLUSTER_PANEL_KEYS,
        data.sections,
      ) as JoltClusterCardConfig["sections"],
      image_plate: data.image_plate === true,
      accent: data.accent,
    };
  }
}

/** Keys the cluster editor never writes (legacy eras, stripped on edit). */
const LEGACY_KEYS = ["variant", "panels", "compact"] as const;

customElements.define(CLUSTER_EDITOR_TAG, JoltClusterCardEditor);

declare global {
  interface HTMLElementTagNameMap {
    "jolt-cluster-card-editor": JoltClusterCardEditor;
  }
}
