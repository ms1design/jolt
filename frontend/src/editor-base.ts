/**
 * Shared editor shell for the jolt card editors (`editor.ts`,
 * `cluster-editor.ts`) — the ha-form wiring both must honor identically:
 * the reactive pair (`hass` / config), the draft contract, `config-changed`
 * dispatch, the lazy `ha-form` upgrade and the render shell. The
 * subclasses contribute schema, the config⇄form-data projection
 * (`formData` / `configFromForm`) and their helper copy.
 *
 * The draft asymmetry fix: BOTH editors now retain the form's emitted
 * state across re-renders (the device editor's contract, generalized) —
 * hidden sub-fields survive reveal-toggle re-renders. The cluster's
 * `configFromForm` normalizes the retained draft where its write arm
 * transforms a value (the member→cluster resolution), keeping the form
 * display identical to the re-derivation it replaces.
 */

import { html, LitElement, nothing } from "lit";
import type { PropertyValues } from "lit";
import { editorStyles } from "./card-ui";
import { computeLabel } from "./editor-common";
import type { ConfigChangedDetail, HaFormSchemaEntry, HassLike } from "./types";

export abstract class JoltEditorBase<
  TConfig extends { type?: string },
  TData extends object,
> extends LitElement {
  static override styles = [editorStyles];

  static override properties = {
    hass: { attribute: false },
    _config: { state: true },
  };

  protected _hass: HassLike | undefined;
  protected _config: TConfig;
  private readonly defaults: TConfig;

  /**
   * The form's emitted state, retained across re-renders. A NEW external
   * config (`setConfig`) re-seeds it; self-inflicted (value-changed)
   * re-renders do NOT — the form owns its visible values, so hidden
   * fields (the device editor's chart entity/hours) keep their values
   * while a reveal toggle flips.
   */
  protected _draft: TData | undefined;

  protected constructor(defaults: TConfig) {
    super();
    this.defaults = defaults;
    this._config = { ...defaults };
  }

  set hass(hass: HassLike) {
    this._hass = hass;
    this.requestUpdate();
  }

  get hass(): HassLike | undefined {
    return this._hass;
  }

  /** Lovelace calls this with the (already normalized) card config. */
  setConfig(config: TConfig): void {
    this._config = { ...this.defaults, ...config };
    this._draft = undefined;
    this.requestUpdate();
  }

  get config(): TConfig {
    return this._config;
  }

  /**
   * Dispatch the standard `config-changed` event upward.
   *
   * The detail is `{ config }` — HA's shell reads `event.detail.config`
   * (`_handleUIConfigChanged` / `_handleCardChanged`); a bare-config detail
   * makes `Object.keys(undefined)` throw on every GUI edit.
   */
  protected _fireChange(patch: Partial<TConfig>): void {
    const config = { ...this._config, ...patch } as TConfig;
    this._config = config;
    // The schema is data-derived (chart reveal) — a form change can
    // reshape it, so the host re-renders with its own new config.
    this.requestUpdate();
    this.dispatchEvent(
      new CustomEvent<ConfigChangedDetail<TConfig>>(
        "config-changed",
        {
          detail: { config },
          bubbles: true,
          composed: true,
        },
      ),
    );
  }

  override firstUpdated(changedProperties: PropertyValues): void {
    super.firstUpdated(changedProperties);
    // Lazy-loaded global: upgrade through the real accessors when the
    // definition lands (never — outside the dialog — stays pending).
    void customElements
      .whenDefined("ha-form")
      .then(() => this.requestUpdate());
  }

  /** config → form data (the load arm; canonical shapes resolved). */
  protected abstract formData(): TData;

  /** The schema, cached by whatever reshapes it (device: device+charts;
   * cluster: the resolved option set). */
  protected abstract _schemaFor(): readonly HaFormSchemaEntry[];

  /** Per-editor helper copy (field-specific hints) — a pure function of
   * the schema entry; held as a field so the render binding needs no
   * `.bind`. */
  protected abstract computeHelper: (
    schema: { name?: string },
  ) => string | undefined;

  /**
   * The form data → config patch (the write arm; canonical shapes only).
   * Runs BEFORE `_fireChange` — legacy-key strips and the `this._config`
   * reseed happen here. May refine `this._draft` (the cluster writes the
   * resolved cluster id back into it).
   */
  protected abstract configFromForm(data: TData): Partial<TConfig>;

  /** ha-form `value-changed` → `config-changed` {config}. The form's
   * emitted state IS the new draft — the round-trip keeps hidden fields
   * verbatim and the re-render's `.data` push becomes a value-identical
   * no-op for the form. */
  private _onFormValueChanged(event: Event): void {
    const data = (event as CustomEvent<{ value?: TData }>).detail?.value;
    if (data === undefined) return;
    this._draft = data;
    this._fireChange(this.configFromForm(data));
  }

  override render() {
    return html`
      ${this.identityRow()}
      <ha-form
        .schema=${this._schemaFor()}
        .data=${(this._draft ??= this.formData())}
        .hass=${this._hass}
        .computeLabel=${computeLabel}
        .computeHelper=${this.computeHelper}
        @value-changed=${this._onFormValueChanged}
      ></ha-form>
    `;
  }

  /**
   * The row rendered above the form: the editors' identity picker (device /
   * cluster). Lives OUTSIDE the ha-form — the native select selector cannot
   * carry the row graphics (see image-picker.ts) — and owns its value
   * through `_fireChange` directly; the form patches never clobber it (the
   * identity key is absent from the form data).
   */
  protected identityRow(): unknown {
    return nothing;
  }
}
