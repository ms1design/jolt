/**
 * Shared card chrome for `jolt-device-card` / `jolt-cluster-card` — the
 * Lovelace lifecycle both cards must honor identically, kept in ONE
 * place: the reactive trio (`hass` / config / menu-open), the editor
 * `config-changed` intake, paired listener hygiene, the kebab
 * outside-dismiss, the finite coercion, the collapse persistence and the
 * hero-density derivation. The subclasses contribute only their domain
 * logic plus the two typed hooks (`cardType`, `panelScope`).
 */

import { LitElement } from "lit";
import { cardStyles, densityFromHero, panelPref, resolveHero, setPanelPref } from "./card-ui";
import type { CardVariant, HeroStatsStyle } from "./const";
import { parseFiniteNumber } from "./format";
import type { ConfigChangedDetail, HassLike } from "./types";

/** The config surface the shared chrome reads — both card configs carry
 * it structurally; the generic keeps each card's full shape intact. */
export interface JoltCardConfigShell {
  type?: string;
  stats?: HeroStatsStyle;
  variant?: CardVariant;
  compact?: boolean;
}

export abstract class JoltCardBase<
  TConfig extends JoltCardConfigShell,
> extends LitElement {
  static override properties = {
    _hass: { attribute: false },
    _config: { state: true },
    _menuOpen: { state: true },
  };

  static override styles = [cardStyles];

  protected _hass: HassLike | undefined;
  protected _config: TConfig;
  protected _menuOpen = false;

  protected constructor(defaults: TConfig) {
    super();
    this._config = { ...defaults };
  }

  /** The lovelace config type written when the incoming config omits it. */
  protected abstract get cardType(): string;

  /** The registry id the panel-collapse state keys on (device | cluster). */
  protected abstract get panelScope(): string | undefined;

  set hass(hass: HassLike) {
    this._hass = hass;
  }

  get hass(): HassLike | undefined {
    return this._hass;
  }

  /** Lovelace: store config (never throws on partial configs). */
  setConfig(config: TConfig): void {
    const next = { ...config } as TConfig;
    if (next.type === undefined) next.type = this.cardType;
    this._config = next;
    this.requestUpdate();
  }

  get config(): TConfig {
    return this._config;
  }

  /**
   * Editor `config-changed`: the detail is `{ config }` — the same shape
   * HA's shell consumes (`_handleUIConfigChanged` / `_handleCardChanged`).
   * Named handler + paired removal so reconnections never stack listeners.
   */
  private _onConfigChanged = (event: Event): void => {
    const { config } = (
      event as CustomEvent<ConfigChangedDetail<TConfig>>
    ).detail ?? {};
    if (config !== undefined) this.setConfig(config);
  };

  override connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener("config-changed", this._onConfigChanged);
    document.addEventListener("pointerdown", this._onDocPointerDown);
  }

  override disconnectedCallback(): void {
    super.disconnectedCallback();
    this.removeEventListener("config-changed", this._onConfigChanged);
    document.removeEventListener("pointerdown", this._onDocPointerDown);
  }

  /** Outside-dismiss for the kebab menu: any pointerdown whose composed
   * path misses both the menu and its button closes it. No-op while
   * closed; the arrow property keeps the listener bind-free. */
  private _onDocPointerDown = (event: PointerEvent): void => {
    if (!this._menuOpen) return;
    const path = event.composedPath();
    const menu = this.renderRoot.querySelector(".menu");
    const btn = this.renderRoot.querySelector(".menu-btn");
    if ((menu !== null && path.includes(menu)) || (btn !== null && path.includes(btn))) return;
    this._menuOpen = false;
  };

  protected _toggleMenu(): void {
    this._menuOpen = !this._menuOpen;
  }

  protected _finite(entity: { state: string } | undefined): number | null {
    if (entity === undefined) return null;
    return parseFiniteNumber(entity.state);
  }

  /** Collapsible persistence: the restored open-state and the write
   * through, keyed `jolt-card:<scope>:<section>` (the card's registry id). */
  protected _panelState(key: string): {
    open?: boolean;
    onToggle: (open: boolean) => void;
  } {
    return {
      open: panelPref(this.panelScope, key) ?? undefined,
      onToggle: (open: boolean) =>
        setPanelPref(this.panelScope, key, open),
    };
  }

  /**
   * Native HA more-info dispatch: opens the entity's more-info view.
   * No-op when the entity id is undefined — never guess a target.
   */
  protected _moreInfo(entityId: string | undefined): void {
    if (entityId === undefined) return;
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        detail: { entityId },
        bubbles: true,
        composed: true,
      }),
    );
  }

  /** HA-router navigation: a device's registry page (SPA-aware). */
  protected _devicePage(deviceId: string): void {
    window.history.pushState(
      null,
      "",
      `/config/devices/device/${deviceId}`,
    );
    window.dispatchEvent(new CustomEvent("location-changed"));
  }

  /** Hero style — the density single-source (circles render real rings
   * through the shared `renderHero`). */
  protected get _heroStyle(): "none" | "bars" | "circles" | "chips" {
    return resolveHero(this._config);
  }

  protected get _variant() {
    return densityFromHero(this._heroStyle);
  }
}
