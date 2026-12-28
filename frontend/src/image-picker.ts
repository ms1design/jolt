/**
 * Image picker plumbing for the editors' identity fields (device / cluster).
 *
 * The native `ha-select` option contract (`HaSelectOption`) carries an MDI
 * path only — no images — and `ha-selector-select` passes nothing graphic
 * through, so the identity rows render the frontend's own picker element,
 * `ha-generic-picker`, with a custom `rowRenderer`: the exact mechanism the
 * HA frontend itself uses for avatar-in-dropdown (`ha-user-picker` →
 * `ha-combo-box-item`, whose `start` slot is documented "icon, badge,
 * image" and styles `::slotted(img)` at 32px). Rows carry the bundled
 * device renders (`device-images.ts`, data URIs — zero extra bytes);
 * clusters render the DGX Spark tower stacked once per member, the same
 * `stackBox` geometry the cluster hero uses.
 *
 * The value contract stays the editors': `value-changed` `{value: id}` in,
 * `config-changed` out; this module only draws.
 */

import { html, nothing, type TemplateResult } from "lit";
import { DEVICE_IMAGES } from "./device-images";

/** A picker entry: the native item fields plus our graphic payload. */
export interface JoltPickerItem {
  id: string;
  primary: string;
  secondary?: string;
  /** Device render (data URI); absent ⇒ text-only row. */
  image?: string;
  /** >1 ⇒ the isometric tower stacks this many units (cluster rows). */
  units?: number;
}

/** Row/field graphic width — the `ha-combo-box-item` 32px convention. */
export const PICKER_IMG_PX = 32;

/** Per-layer Y offset of the tower, px — the card hero's `STACK_STEP`
 * ratio (0.16 × width) at the 32px row scale. */
const STACK_STEP_PX = 5;

/** Tower depth cap — past four the pile turns to mud (STACK_MAX parity). */
const STACK_MAX_UNITS = 4;

/**
 * The leading graphic of a picker row / collapsed value: the device
 * render, or — for `units > 1` — the stacked tower (lower layers peeking
 * under the unit above, constant Y offset, `z-index` ascending with
 * height; the same occlusion order as the cluster hero's `stackBox`).
 * Always slotted into `ha-combo-box-item`'s `start` — both the row
 * renderer and the value renderer feed that slot (the field wraps the
 * value in its own `ha-combo-box-item`, whose flex layout owns the
 * alignment; no margins of ours).
 */
function pickerGraphic(item: JoltPickerItem): TemplateResult | typeof nothing {
  const img = (bottom: number, z: number): TemplateResult =>
    html`<img
      slot="start"
      src=${item.image}
      alt=""
      decoding="async"
      style=${`position:absolute;left:0;bottom:${bottom}px;width:${PICKER_IMG_PX}px;z-index:${z};`}
    />`;

  if (item.image === undefined) return nothing;
  const units = Math.max(1, Math.min(item.units ?? 1, STACK_MAX_UNITS));
  if (units === 1) {
    return html`<img
      slot="start"
      src=${item.image}
      alt=""
      decoding="async"
      style=${`width:${PICKER_IMG_PX}px;height:auto;`}
    />`;
  }
  const imgH = Math.round(PICKER_IMG_PX * (219 / 256));
  const height = imgH + (units - 1) * STACK_STEP_PX;
  return html`<span
    slot="start"
    style=${`position:relative;display:block;width:${PICKER_IMG_PX}px;height:${height}px;flex:none;align-self:center;`}
  >
    ${Array.from({ length: units }, (_, i) => img(i * STACK_STEP_PX, i + 1))}
  </span>`;
}

/** The single source of the cluster tower art (the hero's render). */
export const CLUSTER_TOWER_IMAGE: string = DEVICE_IMAGES.dgxSpark;

/**
 * The shared row renderer: a `ha-combo-box-item` with the graphic in the
 * `start` slot (the `ha-user-picker` avatar pattern), headline + optional
 * supporting text. Fed to `ha-generic-picker`'s `.rowRenderer`.
 */
export function pickerRowRenderer(item: JoltPickerItem): TemplateResult {
  return html`<ha-combo-box-item>
    ${pickerGraphic(item)}
    <span slot="headline">${item.primary}</span>
    ${item.secondary
      ? html`<span slot="supporting-text">${item.secondary}</span>`
      : nothing}
  </ha-combo-box-item>`;
}

/**
 * The closed-field renderer: same graphic beside the label, so the
 * collapsed picker reads as the device tile. Unknown ids (deleted device)
 * degrade to the raw value.
 */
export function pickerValueRendererFor(
  items: JoltPickerItem[],
): (value: string) => TemplateResult {
  return (value: string): TemplateResult => {
    const item = items.find((entry) => entry.id === value);
    // The field wraps the renderer's output in its own `ha-combo-box-item`
    // — the same anatomy as a row: `start` slot + `headline` slot. The
    // item's flex/gap layout owns the alignment; no margins of ours.
    if (item === undefined) {
      return html`<span slot="headline">${value}</span>`;
    }
    return html`${pickerGraphic(item)}
      <span slot="headline">${item.primary}</span>`;
  };
}
