/**
 * `jolt-device-card` — per-host Lovelace dashboard card for the Jetson /
 * DGX Spark monitoring integration.
 *
 * Visual language: HA-PC-control-card (reference) — token-bridged theme
 * vars, rounded-square hero icon, dot + label status, mono numerics. Three
 * density variants (`variant: compact | chip | detailed`; the legacy
 * `tile`/`feature` names read `compact`/`detailed` and `compact: true`
 * reads `compact`):
 *
 * - `compact` — hero row only.
 * - `chip` (default) — hero + inline uptime + mini-stat chips.
 * - `detailed` — hero + metric bars.
 *
 * Everything beyond the hero lives in collapsed-by-default `<details>`
 * sections (temperature / clocks & power / fan / network / diagnostics —
 * rendered only while the backing entities exist, hideable via
 * `panels.{key: false}`); each section header carries an icon, the title
 * and a live summary, row labels are the entities' friendly names minus
 * the device-name prefix. The kebab menu (right of the title) is the only
 * control surface: device page, cache, power actions — the former
 * bottom button row and the fan slider are gone. Offline devices keep
 * stats but lose controls; missing entities collapse their section — the
 * card never errors.
 *
 * Data source is entities-only (`hass.devices` → registry-bound roles);
 * no custom websocket API. Board hero renders: NVIDIA jetson-ai-lab (MIT);
 * icons own line-art — attribution lives in NOTICE.
 */

import { html, type TemplateResult, nothing } from "lit";
import { unsafeHTML } from "lit/directives/unsafe-html.js";
import {
  CARD_TAG,
  CARD_TYPE,
  CPU_EMA_ALPHA,
  DEVICE_PANEL_KEYS,
  DEVICE_POWER_BAR_W,
  DEVICE_TEMP_BAR_C,
  EDITOR_TAG,
  GAUGE_KEYS,
  type ChartSectionKey,
} from "./const";
import "./editor";
import type { JoltDeviceCardEditor } from "./editor";
import {
  dataPanel,
  dataRow,
  ICONS,
  clockOptionLabel,
  heroMediaLink,
  heroNameLink,
  iconBox,
  imageBox,
  kebabButton,
  kebabMenu,
  densityFromHero,
  renderHero,
  resolveHeader,
  sectionChart,
  sectionVisible,
  trimSectionLabel,
  heroStatKeys,
  inferenceIcon,
  inferenceServerView,
  TIPS,
  type GaugeSpec,
} from "./card-ui";
import { JoltCardBase } from "./card-base";
import {
  CHART_DENSITY_POINTS,
  fetchHistory,
  normalizeChart,
  normalizeDensity,
  resolveChart,
  type ChartPoint,
} from "./charts";
import { deviceImage } from "./device-images";
import { dropEma, emaSample } from "./smoothing";
import {
  fmtCompact,
  fmtDuration,
  fmtFixed,
  fmtMemory,
  fmtMoney,
  fmtPercent,
  fmtTemp,
  fmtWatts,
  modelDisplayName,
  numAttr,
  parseFiniteNumber,
  truncate,
} from "./format";
import {
  clusterDevices,
  deviceOfEntity,
  inferencePhaseTotal,
  jetsonDevices,
  resolveDevice,
  type ResolvedDevice,
} from "./ha-data";
import { RegistryBindingController } from "./registry-binding";
import type {
  CustomCardDescriptor,
  HaState,
  HassLike,
  JoltDeviceCardConfig,
} from "./types";

export class JoltDeviceCard extends JoltCardBase<JoltDeviceCardConfig> {
  constructor() {
    super({ type: CARD_TYPE });
  }

  /** Entity-registry lifecycle: fetch-once-per-connection, race-safe. */
  private _registry = new RegistryBindingController(this, () => this._hass);
  /** Chart cache: entity → (points, fetched-at). Throttle: 5 min. */
  private _chartCache = new Map<string, { points: ChartPoint[]; at: number }>();
  private _chartInFlight = new Set<string>();
  /** One warn per bad chart override (renders repeat; noise must not). */
  private _chartWarned = new Set<string>();
  /** Per-instance svg id namespace (gradient defs are document-global). */
  private readonly _uid = Math.random().toString(36).slice(2, 8);

  protected override get cardType(): string {
    return CARD_TYPE;
  }

  /** Collapse keys hang off the device registry id. */
  protected override get panelScope(): string | undefined {
    return this._config.device;
  }

  getCardSize(): number {
    const density = densityFromHero(this._heroStyle);
    return { compact: 2, chip: 4, detailed: 6 }[density];
  }

  /** GUI-editor discovery (lovelace custom-card convention). */
  static async getConfigElement(): Promise<JoltDeviceCardEditor> {
    return document.createElement(EDITOR_TAG) as JoltDeviceCardEditor;
  }

  /** Stub for "Add card": first Jetson device if detectable — cluster
   * devices excluded (they belong to the cluster card's stub). */
  static getStubConfig(hass?: HassLike): JoltDeviceCardConfig {
    const config: JoltDeviceCardConfig = { type: CARD_TYPE };
    if (hass !== undefined) {
      const clusters = new Set(clusterDevices(hass).map((device) => device.id));
      const [first] = jetsonDevices(hass).filter(
        (device) => !clusters.has(device.id),
      );
      if (first !== undefined) config.device = first.id;
    }
    return config;
  }

  private _resolved(): ResolvedDevice | null {
    if (this._hass === undefined || this._config.device === undefined) {
      return null;
    }
    return resolveDevice(
      this._hass,
      this._config.device,
      this._registry.registry,
    );
  }

  /** Availability: offline devices keep stats but lose controls. */
  private _offline(resolved: ResolvedDevice): boolean {
    return resolved.online === false;
  }

  private _call(
    domain: string,
    service: string,
    data: Record<string, unknown>,
  ): void {
    void this._hass?.callService(domain, service, data);
  }

  private _onPowerModeChange(event: Event): void {
    const resolved = this._resolved();
    if (resolved?.powerMode === undefined) return;
    const select = event.target as HTMLSelectElement;
    this._call("select", "select_option", {
      entity_id: resolved.powerMode.entity_id,
      option: select.value,
    });
  }

  private _onGpuClockChange(event: Event): void {
    const resolved = this._resolved();
    if (resolved?.gpuClockSelect === undefined) return;
    const select = event.target as HTMLSelectElement;
    this._call("select", "select_option", {
      entity_id: resolved.gpuClockSelect.entity_id,
      option: select.value,
    });
  }

  private _onFanPresetChange(event: Event): void {
    const resolved = this._resolved();
    if (resolved?.fan === undefined) return;
    const select = event.target as HTMLSelectElement;
    this._call("fan", "set_preset_mode", {
      entity_id: resolved.fan.entity_id,
      preset_mode: select.value,
    });
  }

  private _onSwitchToggle(entity: HaState, event: Event): void {
    const on = (event.target as HTMLInputElement).checked;
    this._call("switch", on ? "turn_on" : "turn_off", {
      entity_id: entity.entity_id,
    });
  }

  private _press(entityId: string | undefined): void {
    if (entityId === undefined) return;
    this._call("button", "press", { entity_id: entityId });
  }

  /**
   * Hero stats with data behind them — the resolver's availability
   * intersection keeps the data-gating (a listed stat without a backing
   * entity hides); the config solely owns membership and ORDER.
   */
  private _heroAvailable(resolved: ResolvedDevice): string[] {
    return [
      resolved.cpu !== undefined ? "cpu" : null,
      resolved.gpu !== undefined ? "gpu" : null,
      resolved.memory !== undefined ? "memory" : null,
      resolved.power !== undefined ? "power" : null,
      resolved.fanSpeed !== undefined || resolved.fan !== undefined
        ? "fan"
        : null,
      resolved.gpuTemperature !== undefined ? "gpu_temp" : null,
      resolved.cpuTemperature !== undefined ? "cpu_temp" : null,
      inferencePhaseTotal(resolved.inferenceServers, "prefill") !== null
        ? "prefill"
        : null,
      inferencePhaseTotal(resolved.inferenceServers, "decode") !== null
        ? "decode"
        : null,
    ].filter((key): key is string => key !== null);
  }

  /** Temperature gauge title — states the per-device scale or the fallback. */
  private _tempTitle(
    base: string,
    scaleC: number | null,
    socFallback = false,
  ): string {
    const scale =
      scaleC === null
        ? `the ${DEVICE_TEMP_BAR_C} °C fallback (no thermal limit reported)`
        : `this device's ${scaleC} °C thermal limit`;
    return `${socFallback ? TIPS.socTemp : base} — scaled to ${scale}`;
  }

  /** The hero fan reading: duty + RPM from the fan_speed sensor when a
   * board still serves one, else from the native fan entity's
   * `percentage` / `rpm` attributes (DGX Spark read-only fans). Boards
   * without duty degrade to the raw RPM readout. */
  private _fanHero(resolved: ResolvedDevice): {
    rpm: number | null;
    label: string;
    fraction: number | null;
  } {
    const fan = resolved.fan;
    const rpm =
      resolved.fanSpeed !== undefined
        ? this._finite(resolved.fanSpeed)
        : numAttr(fan?.attributes ?? {}, "rpm");
    const percent =
      resolved.fanSpeed !== undefined
        ? numAttr(resolved.fanSpeed.attributes, "pwm_percent")
        : numAttr(fan?.attributes ?? {}, "percentage");
    return {
      rpm,
      // duty first (the fan's own unit), RPM the honest fallback
      label:
        percent !== null
          ? fmtPercent(percent)
          : rpm !== null
            ? `${Math.round(rpm)} RPM`
            : "—",
      fraction: percent === null ? null : percent / 100,
    };
  }

  /**
   * The power-bar denominator — the board's `max_power_w` envelope
   * attr (per-power-mode budget or module TDP; emitted by the
   * integration on the power entity) when present, finite and positive;
   * the legacy 60 W scale otherwise. Absent attr ⇒ a byte-identical
   * legacy render; the bars pin at full beyond the envelope either way.
   */
  private _powerEnvelope(resolved: ResolvedDevice): number {
    const declared =
      resolved.power === undefined
        ? null
        : numAttr(resolved.power.attributes, "max_power_w");
    return declared !== null && declared > 0
      ? declared
      : DEVICE_POWER_BAR_W;
  }

  /**
    * Row label: the entity's friendly name minus the device-name prefix
    * (derived — never a hardcoded list). Falls back to the entity id tail.
    */
  private _label(state: HaState, resolved: ResolvedDevice): string {
    const friendly = state.attributes["friendly_name"];
    const deviceName = resolved.device?.name_by_user || resolved.device?.name;
    if (typeof friendly === "string" && friendly !== "") {
      if (typeof deviceName === "string" && friendly.startsWith(deviceName)) {
        const rest = friendly.slice(deviceName.length).trim();
        if (rest !== "") return rest;
      }
      return friendly;
    }
    return state.entity_id.split(".")[1] ?? state.entity_id;
  }

  /** Kebab menu: Device Page ┊ Clear Cache ┊ power trio. Shared
   * `kebabMenu` body; existence-gated groups, joined by separators. */
  private _menu(resolved: ResolvedDevice): unknown {
    if (!this._menuOpen) return nothing;
    const press =
      (entityId: string | undefined) => () => this._press(entityId);
    return kebabMenu(
      [
        [
          {
            icon: ICONS.devices,
            label: "Device Page",
            action: () => this._devicePage(resolved.deviceId),
          },
        ],
        resolved.dropCache !== undefined
          ? [
              {
                icon: ICONS.cache,
                label: "Clear Cache",
                action: press(resolved.dropCache?.entity_id),
              },
            ]
          : [],
        [
          resolved.shutdown !== undefined
            ? {
                icon: ICONS.power,
                label: "Shutdown",
                action: press(resolved.shutdown?.entity_id),
              }
            : null,
          resolved.suspend !== undefined
            ? {
                icon: ICONS.powerSleep,
                label: "Suspend",
                action: press(resolved.suspend?.entity_id),
              }
            : null,
          resolved.restart !== undefined
            ? {
                icon: ICONS.restart,
                label: "Restart",
                action: press(resolved.restart?.entity_id),
              }
            : null,
        ].filter((entry): entry is NonNullable<typeof entry> => entry !== null),
      ],
      () => {
        this._menuOpen = false;
      },
    );
  }

  /** Status dot + label; the uptime rides in every variant (header rule). */
  private _status(resolved: ResolvedDevice): unknown {
    const cls =
      resolved.online === true
        ? "live"
        : resolved.online === false
          ? "alert"
          : "idle";
    const text =
      resolved.online === true
        ? "online"
        : resolved.online === false
          ? "offline"
          : "unknown";
    const uptime = fmtDuration(this._finite(resolved.uptime));
    // Live region text stays separate from the focusable activation controls
    // beside it so status announcements are never polluted by controls.
    const liveText = `${text}${uptime !== null ? ` · uptime ${uptime}` : ""}`;
    return html`<div class="status">
      <span class="sr-only" role="status">${liveText}</span>
      ${resolved.agentConnected !== undefined
        ? html`<button
            type="button"
            class="status-activate"
            data-entity-id=${resolved.agentConnected.entity_id}
            aria-label=${`Agent connection status: ${text} — open details`}
            @click=${() => this._moreInfo(resolved.agentConnected?.entity_id)}
          >
            <span class="dot ${cls}" aria-hidden="true"></span>${text}
          </button>`
        : html`<span class="dot ${cls}" aria-hidden="true"></span>${text}`}
      ${uptime !== null
        ? html`<span class="sep" aria-hidden="true">·</span>
            ${resolved.uptime !== undefined
              ? html`<button
                  type="button"
                  class="status-activate mono"
                  data-entity-id=${resolved.uptime.entity_id}
                  aria-label=${`Uptime ${uptime} — open details`}
                  @click=${() => this._moreInfo(resolved.uptime?.entity_id)}
                >
                  uptime ${uptime}
                </button>`
              : html`<span class="mono">uptime ${uptime}</span>`}`
        : nothing}
    </div>`;
  }

  /**
   * The DISPLAYED CPU % — the raw entity state through the
   * entity-keyed EMA (smoothing.ts). Display-only: states/history stay
   * raw; the seed-on-first-sample rule keeps single renders exact.
   */
  private _cpuPercent(resolved: ResolvedDevice): number | null {
    const key = `${resolved.deviceId}:cpu`;
    if (resolved.cpu === undefined) {
      // Entity gone entirely: the chain must not outlive it — the
      // device-scoped key is clearable, an entity-id key is not.
      dropEma(key);
      return null;
    }
    return emaSample(key, this._finite(resolved.cpu), CPU_EMA_ALPHA);
  }

  private _memoryFraction(resolved: ResolvedDevice): number | null {
    if (resolved.memory === undefined) return null;
    const percent = numAttr(resolved.memory.attributes, "percent");
    if (percent !== null) return percent / 100;
    const used = this._finite(resolved.memory);
    const total = numAttr(resolved.memory.attributes, "total_gib");
    if (used === null || total === null || total <= 0) return null;
    return used / total;
  }

  /**
   * One hero gauge's value+fraction — the CARD-specific part of the hero
   * ladder; chips/bars/circles rendering is the shared `renderHero`.
   * Memory varies by density: the chip keeps the raw percentage the
   * entity reports (never a GiB pair), the bar the GiB pair, the ring
   * the fraction as percent (device-card circles contract).
   */
  private _gauge(
    key: string,
    resolved: ResolvedDevice,
    hero: "chips" | "bars" | "circles",
  ): GaugeSpec | undefined {
    switch (key) {
      case "cpu": {
        const entity = resolved.cpu;
        if (entity === undefined) return undefined;
        const cpu = this._cpuPercent(resolved);
        return {
          key,
          label: "CPU",
          value: fmtPercent(cpu),
          fraction: cpu === null ? null : cpu / 100,
          title: TIPS.cpu,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "gpu": {
        const entity = resolved.gpu;
        if (entity === undefined) return undefined;
        const gpu = this._finite(entity);
        return {
          key,
          label: "GPU",
          value: fmtPercent(gpu),
          fraction: gpu === null ? null : gpu / 100,
          title: TIPS.gpu,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "memory": {
        const entity = resolved.memory;
        if (entity === undefined) return undefined;
        const fraction = this._memoryFraction(resolved);
        const value =
          hero === "bars"
            ? fmtMemory(
                this._finite(entity),
                numAttr(entity.attributes, "total_gib"),
              )
            : hero === "chips"
              ? // the percentage the entity reports — never a GiB pair
                fmtPercent(numAttr(entity.attributes, "percent"))
              : fmtPercent(fraction === null ? null : fraction * 100);
        return {
          key,
          label: "MEMORY",
          value,
          fraction,
          title: TIPS.memory,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "fan": {
        const entity = resolved.fanSpeed ?? resolved.fan;
        if (entity === undefined) return undefined;
        const { label, fraction } = this._fanHero(resolved);
        return {
          key,
          label: "FAN",
          value: label,
          fraction,
          title: TIPS.fanRpm,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "gpu_temp": {
        const entity = resolved.gpuTemperature;
        if (entity === undefined) return undefined;
        const temp = this._finite(entity);
        const scale = resolved.temperatureScaleC ?? DEVICE_TEMP_BAR_C;
        return {
          key,
          label: "GPU TEMP",
          value: fmtTemp(temp),
          fraction:
            temp === null
              ? null
              : Math.max(0, Math.min(1, temp / scale)),
          title: this._tempTitle(TIPS.gpuTemp, resolved.temperatureScaleC),
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "cpu_temp": {
        const entity = resolved.cpuTemperature;
        if (entity === undefined) return undefined;
        const temp = this._finite(entity);
        const scale = resolved.temperatureScaleC ?? DEVICE_TEMP_BAR_C;
        const socFallback = resolved.cpuTemperatureSource === "soc";
        return {
          key,
          label: socFallback ? "CPU/SoC TEMP" : "CPU TEMP",
          value: fmtTemp(temp),
          fraction:
            temp === null
              ? null
              : Math.max(0, Math.min(1, temp / scale)),
          title: this._tempTitle(
            TIPS.cpuTemp,
            resolved.temperatureScaleC,
            socFallback,
          ),
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "prefill":
      case "decode": {
        const total = inferencePhaseTotal(resolved.inferenceServers, key);
        if (total === null) return undefined;
        return {
          key,
          label: key === "prefill" ? "PREFILL" : "DECODE",
          value: `${total.toFixed(1)} tok/s`,
          fraction: null,
          title: key === "prefill" ? TIPS.prefill : TIPS.decode,
        };
      }
      default: {
        const entity = resolved.power;
        if (entity === undefined) return undefined;
        const watts = this._finite(entity);
        // Bar scale: the board's max_power_w envelope when declared,
        // the legacy 60 W scale otherwise; pins at full beyond.
        return {
          key: "power",
          label: "PWR",
          value: fmtWatts(watts),
          fraction:
            watts === null ? null : watts / this._powerEnvelope(resolved),
          title: TIPS.power,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
    }
  }

  /** The hero ladder body for the configured gauges — one spec build,
   * shared renderer (chips / bars / real circles). Order-bearing gauges:
   * array config verbatim, legacy map/absent canonical; availability
   * data-gates in the resolver AND per gauge. */
  private _heroBody(
    resolved: ResolvedDevice,
    hero: "chips" | "bars" | "circles",
  ): unknown {
    const specs = heroStatKeys(
      this._config.gauges,
      GAUGE_KEYS,
      this._heroAvailable(resolved),
    )
      .map((key) => this._gauge(key, resolved, hero))
      .filter((spec): spec is GaugeSpec => spec !== undefined);
    return renderHero(specs, hero);
  }

  /**
   * The chart for one section, fetch-scheduled; undefined until data.
   * The config value normalizes through the canonical shape
   * (legacy bool/string included); the cache keys on `entity|hours` so a
   * range edit refetches immediately.
   */
  private _chartFor(
    section: ChartSectionKey,
    resolved: ResolvedDevice,
  ): TemplateResult | undefined {
    if (this._hass === undefined) return undefined;
    const spec = normalizeChart(this._config.charts?.[section]);
    if (spec === null || !spec.enabled) return undefined;
    const rawConfig = this._config.charts?.[section];
    const resolution = resolveChart(
      section,
      spec.entity ?? true,
      resolved,
      (entityId) => deviceOfEntity(this._hass, entityId) === this._config.device,
      (message) => {
        // warn once per section+value — renders repeat, noise must not
        const key = `${section}:${String(rawConfig)}`;
        if (!this._chartWarned.has(key)) {
          this._chartWarned.add(key);
          console.warn(message);
        }
      },
    );
    if (resolution.entityId === null) return undefined;
    const entityId = resolution.entityId;
    const cacheKey = `${entityId}|${spec.hours}`;
    const cached = this._chartCache.get(cacheKey);
    const fresh = cached !== undefined && Date.now() - cached.at < 5 * 60 * 1000;
    if (!fresh && !this._chartInFlight.has(cacheKey)) {
      this._chartInFlight.add(cacheKey);
      void fetchHistory(this._hass, entityId, spec.hours).then((points) => {
        this._chartInFlight.delete(cacheKey);
        // Cache failures too (empty): the throttle must hold on recorder
        // errors, or every render refires the request — an error storm.
        this._chartCache.set(cacheKey, { points: points ?? [], at: Date.now() });
        this.requestUpdate();
      });
    }
    const points = cached?.points ?? [];
    // Unfetched ⇒ empty note suppressed? No: honest-empty only once we
    // know; while in flight render nothing (the rows carry the eye).
    if (cached === undefined) return undefined;
    const state = this._hass.states[entityId];
    const rawUnit = state?.attributes?.["unit_of_measurement"];
    const unit =
      typeof rawUnit === "string" && rawUnit.trim() !== ""
        ? rawUnit.trim()
        : undefined;
    const currency =
      section === "costs" ? this._currencyCode(unit) : undefined;
    return sectionChart(
      section,
      points,
      `jolt-chart-${this._uid}-${section}`,
      CHART_DENSITY_POINTS[normalizeDensity(this._config.chart_density)],
      {
        entityId,
        title: `Section history for ${entityId} — opens this entity`,
        ariaLabel: `Open ${section} chart entity details: ${entityId}`,
        onClick: () => this._moreInfo(entityId),
      },
      { unit, currency },
    );
  }

  /** Median of a numeric list (the temperature section summary). */
  private _median(values: number[]): number | null {
    if (values.length === 0) return null;
    const sorted = [...values].sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 === 1
      ? (sorted[mid] ?? null)
      : ((sorted[mid - 1] ?? 0) + (sorted[mid] ?? 0)) / 2;
  }

  /** CPU frequency (MHz) from the dedicated CPU frequency sensor.
   * Legacy fallback: older integrations exposed per-core kHz under the
   * governor's `frequencies` attribute. */
  private _cpuFreq(resolved: ResolvedDevice): number | null {
    const direct =
      resolved.cpuFrequency !== undefined
        ? this._finite(resolved.cpuFrequency)
        : null;
    if (direct !== null) return direct;
    const raw = resolved.cpuGovernor?.attributes["frequencies"];
    if (raw === undefined || typeof raw !== "object") return null;
    const values = Object.values(raw as Record<string, unknown>)
      .map(parseFiniteNumber)
      .filter((value): value is number => value !== null);
    if (values.length === 0) return null;
    return Math.max(...values) / 1000;
  }

  /** The display-currency code for the economics chips — the hub
   * config's currency first, the sensor's unit string as fallback; the
   * PLACEMENT lives in `fmtMoney`'s table (never a hardcoded $). The
   * values arrive pre-converted; the card only binds the unit. */
  private _currencyCode(uom: string | undefined): string | undefined {
    const fromUom = /\b(EUR|USD|GBP|JPY|PLN|SEK|DKK|NOK|HUF|CZK|RUB|TRY|KRW|ILS|CNY|INR|CHF|AUD|CAD|BRL)\b/.exec(
      uom ?? "",
    )?.[1];
    return this._hass?.config?.currency ?? fromUom;
  }

  /** Footer: FOUR chips, always — width-filling row, unavailable
   * values render a muted en-dash; the title carries a one-line
   * derivation. Hooks `data-inference-footer` / `data-chip` persist. */
  private _inferenceFooter(resolved: ResolvedDevice): unknown {
    const num = (entity: { state: string } | undefined): number | null =>
      this._finite(entity);
    const joules = num(resolved.joulesPerToken);
    const owned = num(resolved.tokenCostLocal);
    const cloud = num(resolved.tokenCostCloud);
    const saved = num(resolved.tokenSavingsTotal);
    const uom = (resolved.tokenCostLocal ?? resolved.tokenCostCloud)
      ?.attributes?.["unit_of_measurement"];
    const currency = this._currencyCode(typeof uom === "string" ? uom : undefined);
    const chip = (
      kind: string,
      icon: string,
      label: string,
      value: string,
      title: string,
      muted: boolean,
      entity: HaState | undefined,
    ): unknown => {
      const body = html`<span class="cicon" aria-hidden="true"
          >${unsafeHTML(icon)}</span
        ><span class="clabel">${label}</span
        ><span class="cval mono ${muted ? "none" : ""}">${value}</span>`;
      if (entity === undefined) {
        return html`<span class="chip" data-chip=${kind} title=${title}>
          ${body}
        </span>`;
      }
      return html`<button
        type="button"
        class="chip"
        data-chip=${kind}
        data-entity-id=${entity.entity_id}
        title=${title}
        @click=${() => this._moreInfo(entity.entity_id)}
      >
        ${body}
      </button>`;
    };
    return html`<div class="inf-footer" data-inference-footer>
      ${chip(
        "joules",
        ICONS.bolt,
        "J/t",
        joules === null ? "\u2013" : fmtFixed(joules, 3),
        "Energy per token: instant onboard power draw \u00f7 token throughput",
        joules === null,
        resolved.joulesPerToken,
      )}
      ${chip(
        "local",
        ICONS.coins,
        "local",
        owned === null ? "\u2013" : fmtMoney(fmtFixed(owned, 3), currency),
        "Marginal energy cost per 1M tokens from your Energy-panel tariff (excludes the idle baseline)",
        owned === null,
        resolved.tokenCostLocal,
      )}
      ${chip(
        "cloud",
        ICONS.cloud,
        "cloud",
        cloud === null ? "\u2013" : fmtMoney(fmtFixed(cloud, 3), currency),
        "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)",
        cloud === null,
        resolved.tokenCostCloud,
      )}
      ${chip(
        "saved",
        ICONS.savings,
        "saved",
        saved === null ? "\u2013" : fmtMoney(fmtFixed(saved, 2), currency),
        "cloud \u2212 local, accrued over served tokens in token_savings_total",
        saved === null,
        resolved.tokenSavingsTotal,
      )}
    </div>`;
  }

  /** The Inference section — one row per tps server, footer under. */
  private _inference(resolved: ResolvedDevice): unknown {
    if (
      resolved.inferenceServers.length === 0 ||
      !sectionVisible("inference", this._config)
    ) {
      return nothing;
    }
    const state = this._panelState("inference");
    const rows = resolved.inferenceServers.map((server) => {
      const view = inferenceServerView(server);
      const sub =
        view.subText === null
          ? nothing
          : html`<span class="sub">
              ${view.subText}${view.priced
                ? html`<span class="priced" title="pricing known">
                    \u00b7\u00a0priced
                  </span>`
                : nothing}
            </span>`;

      return html`<button
        type="button"
        class="row inf-row"
        data-server="${server.kind}:${server.port}"
        data-entity-id=${server.state.entity_id}
        @click=${() => this._moreInfo(server.state.entity_id)}
      >
        <span class="rlabel">
          <span class="dot ${view.dot}" aria-hidden="true"></span>
          <span class="panel-icon">${unsafeHTML(inferenceIcon(server.kind))}</span>
          ${server.kind} · ${server.port}
        </span>
        <span class="rval mono">${view.live ? view.valueText : "—"}</span>
        ${sub}
      </button>`;
    });
    return dataPanel(
      "inference",
      ICONS.server,
      "Inference",
      `${resolved.inferenceServers.length} server${resolved.inferenceServers.length === 1 ? "" : "s"}`,
      html`${rows}${this._inferenceFooter(resolved)}`,
      this._chartFor("inference", resolved),
      state.open,
      state.onToggle,
    );
  }

  /** Device-level token economics — the money rows plus the
   * per-model savings ledger. Existence-gated: any of the six entities;
   * the ledger only when `token_savings_total` carries `per_model`. */
  private _costs(resolved: ResolvedDevice): unknown {
    if (!sectionVisible("costs", this._config)) return nothing;
    const num = (entity: { state: string } | undefined): number | null =>
      this._finite(entity);
    const savings = resolved.tokenSavingsTotal;
    const uom = (resolved.tokenCostLocal ?? resolved.tokenCostCloud)
      ?.attributes?.["unit_of_measurement"];
    const currency = this._currencyCode(typeof uom === "string" ? uom : undefined);
    const money = (entity: { state: string } | undefined, dp: number): string =>
      num(entity) === null
        ? "\u2014"
        : fmtMoney(fmtFixed(num(entity) as number, dp), currency);

    const row = (
      key: string,
      label: string,
      title: string,
      value: string,
      entity: HaState,
    ): unknown => html`<button
      type="button"
      class="row cost-row"
      data-cost-row=${key}
      data-entity-id=${entity.entity_id}
      @click=${() => this._moreInfo(entity.entity_id)}
    >
      <span class="rlabel" title=${title}>${label}</span
      ><span class="rval mono">${value}</span>
    </button>`;

    // rows render only while their entity exists (the house rule); a
    // present-but-unparseable state degrades to the em dash
    const rows: unknown[] = [];
    const pushRow = (
      key: string,
      label: string,
      title: string,
      entity: HaState | undefined,
      render: (finite: number | null) => string,
    ): void => {
      if (entity === undefined) return;
      rows.push(row(key, label, title, render(num(entity)), entity));
    };
    pushRow(
      "local",
      "local",
      "Marginal energy cost per 1M tokens from your Energy-panel price",
      resolved.tokenCostLocal,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 3), currency),
    );
    pushRow(
      "cloud",
      "cloud",
      "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)",
      resolved.tokenCostCloud,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 3), currency),
    );
    pushRow(
      "saved rate",
      "saved rate",
      "cloud minus local per 1M tokens \u2014 the instantaneous savings rate",
      resolved.tokenSavingsRate,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 3), currency),
    );
    pushRow(
      "saved total",
      "saved total",
      "cloud minus local accrued over served tokens; restored across restarts",
      resolved.tokenSavingsTotal,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 2), currency),
    );
    pushRow(
      "spent",
      "spent",
      "Energy money spent while serving tokens",
      resolved.tokenSpendTotal,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 2), currency),
    );
    pushRow(
      "energy",
      "energy",
      "Onboard module/GPU energy integrated from the power draw (not wall power), in kWh",
      resolved.energy,
      (finite) =>
        finite === null ? "\u2014" : `${fmtFixed(finite, 3)} kWh`,
    );
    const addEnergyAttrRow = (
      key: string,
      label: string,
      title: string,
      attrKey: string,
    ): void => {
      const entity = resolved.energy;
      if (entity === undefined) return;
      const raw = entity.attributes?.[attrKey];
      const finite =
        typeof raw === "number" && Number.isFinite(raw) ? raw : null;
      rows.push(
        row(
          key,
          label,
          title,
          finite === null ? "\u2014" : `${fmtFixed(finite, 3)} kWh`,
          entity,
        ),
      );
    };
    addEnergyAttrRow(
      "inference energy",
      "inference energy",
      "Onboard energy integrated while tokens were flowing \u2014 the raw inference share (scrape-window granularity)",
      "inference_kwh",
    );
    addEnergyAttrRow(
      "idle energy",
      "idle energy",
      "Onboard energy integrated while no token flow was attributed \u2014 the raw idle share",
      "idle_kwh",
    );
    pushRow(
      "energy cost",
      "energy cost",
      "Full energy cost at the current tariff, including idle \u2014 not the token-marginal local cost",
      resolved.totalEnergyCost,
      (finite) =>
        finite === null
          ? "\u2014"
          : fmtMoney(fmtFixed(finite, 2), currency),
    );
    pushRow(
      "total usage",
      "total usage",
      "External energy meter total usage in kWh (source entity in the state attributes)",
      resolved.externalEnergy,
      (finite) =>
        finite === null ? "\u2014" : `${fmtFixed(finite, 3)} kWh`,
    );

    // the ledger — attr-driven, no pagination: sorted saved-desc then
    // name, capped at 12 rows with a +N tail
    const perModel = savings?.attributes?.["per_model"];
    const ledgerRows =
      perModel !== null && typeof perModel === "object"
        ? (Object.entries(
            perModel as Record<
              string,
              {
                saved_total?: unknown;
                tokens?: unknown;
                display_name?: unknown;
              }
            >,
          ) as Array<
            [
              string,
              {
                saved_total?: unknown;
                tokens?: unknown;
                display_name?: unknown;
              },
            ]
          >)
        : [];
    const LEDGER_CAP = 12;
    const sorted = ledgerRows
      .map(([name, row]) => ({
        name,
        label: modelDisplayName(name, row.display_name),
        // Only real, finite numbers are accrued totals; null/undefined/
        // non-numbers render as an em dash (never a fake $0.00).
        saved:
          typeof row.saved_total === "number" &&
          Number.isFinite(row.saved_total)
            ? row.saved_total
            : null,
        tokens:
          typeof row.tokens === "number" && Number.isFinite(row.tokens)
            ? row.tokens
            : null,
      }))
      .sort((a, b) => {
        if (a.saved === null && b.saved === null)
          return a.name.localeCompare(b.name);
        if (a.saved === null) return 1;
        if (b.saved === null) return -1;
        return b.saved - a.saved || a.name.localeCompare(b.name);
      });
    const ledger =
      sorted.length === 0
        ? nothing
        : html`<div class="model-ledger" data-model-ledger>
            <div class="ledger-head"><span>model</span><span>tokens</span><span>saved</span></div>
            ${sorted.slice(0, LEDGER_CAP).map(
              (entry) => html`<button
                type="button"
                class="ledger-row"
                data-entity-id=${savings?.entity_id ?? nothing}
                title="Per-model savings from the token_savings_total per_model attribute — opens the token_savings_total entity"
                aria-label=${`Open token_savings_total details for ${entry.label}`}
                @click=${() => this._moreInfo(savings?.entity_id)}
              >
                <span>${truncate(entry.label, 28)}</span
                ><span class="ledger-num"
                  >${entry.tokens === null ? "\u2014" : fmtCompact(entry.tokens)}</span
                ><span class="ledger-num"
                  >${entry.saved === null ? "\u2014" : fmtMoney(fmtFixed(entry.saved, 2), currency)}</span
                >
              </button>`,
            )}
            ${sorted.length > LEDGER_CAP
              ? html`<div class="ledger-more">+${sorted.length - LEDGER_CAP} more</div>`
              : nothing}
          </div>`;

    const any = [
      resolved.tokenCostLocal,
      resolved.tokenCostCloud,
      resolved.tokenSavingsRate,
      resolved.tokenSavingsTotal,
      resolved.tokenSpendTotal,
      resolved.energy,
      resolved.totalEnergyCost,
      resolved.externalEnergy,
    ].some((entity) => entity !== undefined);
    if (!any) return nothing;

    const savingsEntity = resolved.tokenSavingsTotal;
    const costsSummary =
      savingsEntity !== undefined
        ? `Saved ${money(savingsEntity, 2)}`
        : "\u2014";
    const summaryTarget =
      savingsEntity === undefined
        ? undefined
        : {
            entityId: savingsEntity.entity_id,
            title:
              "Cloud minus local accrued over served tokens; restored across restarts — opens the token_savings_total entity",
            ariaLabel: `Open token savings total details: ${costsSummary}`,
            onClick: () => this._moreInfo(savingsEntity.entity_id),
          };
    return dataPanel(
      "costs",
      ICONS.receipt,
      "Costs",
      costsSummary,
      html`${rows}${ledger}`,
      this._chartFor("costs", resolved),
      this._panelState("costs").open,
      this._panelState("costs").onToggle,
      summaryTarget,
    );
  }

  /**
   * Render sections in CONFIG order — the editor list / YAML array
   * leads (only listed sections render, still data-gated);
   * unknown names are skipped, duplicates collapse. WITHOUT the key the
   * canonical order stands.
   */
  private _sectionOrder(): string[] {
    if (Array.isArray(this._config.sections)) {
      return [...new Set(this._config.sections)].filter(
        (key): key is (typeof DEVICE_PANEL_KEYS)[number] =>
          (DEVICE_PANEL_KEYS as readonly string[]).includes(key),
      );
    }
    return [...DEVICE_PANEL_KEYS];
  }

  /** Collapsible sections; each renders only while its entities exist.
   * Visibility: the canonical `sections` list, else the legacy `panels`
   * map (identical rendering for legacy configs). */
  private _sections(resolved: ResolvedDevice): unknown {
    const visible = (key: string): boolean => sectionVisible(key, this._config);
    const offline = this._offline(resolved);
    const byKey = new Map<string, unknown>();

    if (resolved.temperatures.length > 0 && visible("temperature")) {
      const values = resolved.temperatures
        .map((entity) => this._finite(entity))
        .filter((value): value is number => value !== null);
      const summary = fmtTemp(this._median(values));
      const rows = resolved.temperatures.map((entity) =>
        dataRow(
          // the section context makes the leading token noise
          trimSectionLabel(this._label(entity, resolved), "temperature"),
          fmtTemp(this._finite(entity)),
          () => this._moreInfo(entity.entity_id),
          undefined,
          TIPS.temp,
          entity.entity_id,
        ),
      );
      byKey.set(
        "temperature",
        dataPanel(
          "temperature",
          ICONS.thermometer,
          "Temperature",
          summary,
          html`${rows}`,
          this._chartFor("temperature", resolved),
          this._panelState("temperature").open,
          this._panelState("temperature").onToggle,
        ),
      );
    }

    // CPU & GPU CLOCKS: frequencies + the switch they toggle;
    // POWER: everything watt-ish plus the power-mode control.
    const cpuFreq = this._cpuFreq(resolved);
    const gpuFreq =
      resolved.gpuFrequency !== undefined
        ? this._finite(resolved.gpuFrequency)
        : null;
    const clockRows: unknown[] = [];
    if (cpuFreq !== null) {
      const legacyCpu = resolved.cpuFrequency === undefined;
      const entity = resolved.cpuFrequency ?? resolved.cpuGovernor;
      if (entity !== undefined) {
        const title = legacyCpu
          ? "Fastest CPU core frequency from the legacy governor attribute — opens the CPU governor entity"
          : "Fastest CPU core frequency — opens the CPU frequency entity";
        const aria = legacyCpu
          ? "CPU frequency (legacy governor attribute) — opens the CPU governor entity"
          : "CPU frequency sensor — opens the CPU frequency entity";
        clockRows.push(
          dataRow(
            "CPU freq",
            `${Math.round(cpuFreq)} MHz`,
            () => this._moreInfo(entity.entity_id),
            undefined,
            title,
            entity.entity_id,
            aria,
          ),
        );
      }
    }
    if (gpuFreq !== null && resolved.gpuFrequency !== undefined) {
      const entity = resolved.gpuFrequency;
      clockRows.push(
        dataRow(
          "GPU freq",
          `${Math.round(gpuFreq)} MHz`,
          () => this._moreInfo(entity.entity_id),
          undefined,
          "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity",
          entity.entity_id,
        ),
      );
    }
    if (resolved.jetsonClocksSwitch !== undefined) {
      const entity = resolved.jetsonClocksSwitch;
      const on = entity.state === "on";
      const label = this._label(entity, resolved);
      clockRows.push(html`<div class="row" title=${TIPS.jetson}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${entity.entity_id}
          aria-label=${`Open details for ${label}`}
          @click=${() => this._moreInfo(entity.entity_id)}
        >${label}</button>
        <input
          class="toggle"
          type="checkbox"
          role="switch"
          aria-label=${label}
          .checked=${on}
          ?disabled=${offline}
          @change=${(event: Event) => this._onSwitchToggle(entity, event)}
        />
      </div>`);
    }
    if (resolved.gpuClockSelect !== undefined) {
      const entity = resolved.gpuClockSelect;
      // GPU clock limit: the select options are the integration's presets
      // verbatim (ascending MHz rungs, "default" — the power mode's own
      // cap — last); the state is the applied ceiling. Same fire-and-forget
      // path as the mode select.
      const clockOptions =
        (entity.attributes["options"] as string[] | undefined) ??
        [];
      clockRows.push(html`<div class="row" title=${TIPS.gpuClock}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${entity.entity_id}
          aria-label="Open GPU clock limit details"
          @click=${() => this._moreInfo(entity.entity_id)}
        >GPU clock limit</button>
        <select
          class="inline-select"
          aria-label="GPU clock limit"
          ?disabled=${offline}
          @change=${(event: Event) => this._onGpuClockChange(event)}
        >
          ${clockOptions.map(
            (option) =>
              html`<option
                value=${option}
                ?selected=${option === entity.state}
              >
                ${truncate(clockOptionLabel(option), 24)}
              </option>`,
          )}
        </select>
      </div>`);
    }
    const hasClocks =
      cpuFreq !== null ||
      gpuFreq !== null ||
      resolved.jetsonClocksSwitch !== undefined ||
      resolved.gpuClockSelect !== undefined;
    const clocksSummary =
      cpuFreq !== null
        ? `${Math.round(cpuFreq)} MHz`
        : gpuFreq !== null
          ? `${Math.round(gpuFreq)} MHz`
          : "—";
    const cpuFreqEntity = resolved.cpuFrequency ?? resolved.cpuGovernor;
    const clocksSummaryEntity =
      cpuFreq !== null && cpuFreqEntity !== undefined
        ? cpuFreqEntity
        : gpuFreq !== null && resolved.gpuFrequency !== undefined
          ? resolved.gpuFrequency
          : undefined;
    const clocksSummaryIsCpu = cpuFreq !== null && cpuFreqEntity !== undefined;
    const cpuFreqLegacy = resolved.cpuFrequency === undefined;
    if (hasClocks && visible("clocks")) {
      const summaryTarget =
        clocksSummaryEntity === undefined
          ? undefined
          : {
              entityId: clocksSummaryEntity.entity_id,
              title: clocksSummaryIsCpu
                ? cpuFreqLegacy
                  ? "CPU frequency (legacy governor attribute) — opens the CPU governor entity"
                  : "CPU frequency sensor — opens the CPU frequency entity"
                : "GPU frequency as reported by the clock subsystem — opens the GPU frequency entity",
              ariaLabel: clocksSummaryIsCpu
                ? cpuFreqLegacy
                  ? `Open legacy CPU governor frequency details: ${clocksSummary}`
                  : `Open CPU frequency details: ${clocksSummary}`
                : `Open GPU frequency details: ${clocksSummary}`,
              onClick: () => this._moreInfo(clocksSummaryEntity.entity_id),
            };
      byKey.set(
        "clocks",
        dataPanel(
          "clocks",
          ICONS.clock,
          "CPU & GPU clocks",
          clocksSummary,
          html`${clockRows}`,
          this._chartFor("clocks", resolved),
          this._panelState("clocks").open,
          this._panelState("clocks").onToggle,
          summaryTarget,
        ),
      );
    }

    const powerRows: unknown[] = [];
    if (resolved.power !== undefined) {
      const entity = resolved.power;
      powerRows.push(
        dataRow(
          "Power total",
          fmtWatts(this._finite(entity)),
          () => this._moreInfo(entity.entity_id),
          undefined,
          TIPS.power,
          entity.entity_id,
        ),
      );
    }
    for (const rail of resolved.powerRails) {
      powerRows.push(
        dataRow(
          this._label(rail, resolved),
          fmtWatts(this._finite(rail)),
          () => this._moreInfo(rail.entity_id),
          undefined,
          TIPS.rail,
          rail.entity_id,
        ),
      );
    }
    if (resolved.powerMode !== undefined) {
      const entity = resolved.powerMode;
      const options =
        (entity.attributes["options"] as string[] | undefined) ?? [];
      const label = this._label(entity, resolved);
      powerRows.push(html`<div class="row" title=${TIPS.powerMode}>
        <button
          type="button"
          class="rlabel"
          data-entity-id=${entity.entity_id}
          aria-label=${`Open details for ${label}`}
          @click=${() => this._moreInfo(entity.entity_id)}
        >${label}</button>
        <select
          class="inline-select"
          aria-label=${label}
          ?disabled=${offline}
          @change=${(event: Event) => this._onPowerModeChange(event)}
        >
          ${options.map(
            (option) =>
              html`<option value=${option} ?selected=${option === entity.state}>
                ${truncate(option, 24)}
              </option>`,
          )}
        </select>
      </div>`);
    }
    const hasPower =
      resolved.power !== undefined ||
      resolved.powerRails.length > 0 ||
      resolved.powerMode !== undefined;
    const powerSummaryEntity = resolved.powerMode;
    const powerSummary = powerSummaryEntity?.state ?? "—";
    if (hasPower && visible("power")) {
      const summaryTarget =
        powerSummaryEntity === undefined
          ? undefined
          : {
              entityId: powerSummaryEntity.entity_id,
              title: `${TIPS.powerMode} — opens the power mode entity`,
              ariaLabel: `Open power mode details: ${powerSummary}`,
              onClick: () => this._moreInfo(powerSummaryEntity.entity_id),
            };
      byKey.set(
        "power",
        dataPanel(
          "power",
          ICONS.power,
          "Power",
          powerSummary,
          html`${powerRows}`,
          this._chartFor("power", resolved),
          this._panelState("power").open,
          this._panelState("power").onToggle,
          summaryTarget,
        ),
      );
    }

    // Fan & Cooling: percent, rpm, preset dropdown — no slider.
    // jtop boards serve the separate fan_speed sensor for RPM; DGX Spark
    // read-only native fan entities carry percentage + rpm attributes.
    const fanEntities = resolved.fans;
    const primaryFan = resolved.fan;
    const fanPercent = (() => {
      const fromFan = numAttr(primaryFan?.attributes ?? {}, "percentage");
      if (fromFan !== null) return fromFan;
      return numAttr(resolved.fanSpeed?.attributes ?? {}, "pwm_percent");
    })();
    const percentEntity =
      primaryFan !== undefined &&
      numAttr(primaryFan.attributes, "percentage") !== null
        ? primaryFan
        : resolved.fanSpeed;
    const fanRpm =
      resolved.fanSpeed !== undefined
        ? this._finite(resolved.fanSpeed)
        : numAttr(primaryFan?.attributes ?? {}, "rpm");
    const presetOptions =
      (primaryFan?.attributes["preset_modes"] as string[] | undefined) ?? [];
    const preset = primaryFan?.attributes["preset_mode"];
    const hasFan = resolved.fan !== undefined || resolved.fanSpeed !== undefined;
    if (hasFan && visible("fan")) {
      const rows: unknown[] = [];
      if (resolved.fanSpeed !== undefined) {
        if (fanPercent !== null && percentEntity !== undefined) {
          const entity = percentEntity;
          rows.push(
            dataRow(
              this._label(entity, resolved),
              `${Math.round(fanPercent)}%`,
              () => this._moreInfo(entity.entity_id),
              undefined,
              TIPS.fanPercent,
              entity.entity_id,
            ),
          );
        }
        if (fanRpm !== null) {
          const entity = resolved.fanSpeed;
          rows.push(
            dataRow(
              this._label(entity, resolved),
              Number.isFinite(fanRpm) ? `${Math.round(fanRpm)} RPM` : "—",
              () => this._moreInfo(entity.entity_id),
              undefined,
              TIPS.fanRpm,
              entity.entity_id,
            ),
          );
        }
      } else {
        for (const fan of fanEntities) {
          const pct = numAttr(fan.attributes ?? {}, "percentage");
          if (pct !== null) {
            rows.push(
              dataRow(
                this._label(fan, resolved),
                `${Math.round(pct)}%`,
                () => this._moreInfo(fan.entity_id),
                undefined,
                TIPS.fanPercent,
                fan.entity_id,
              ),
            );
          }
          const rpm = numAttr(fan.attributes ?? {}, "rpm");
          if (rpm !== null) {
            rows.push(
              dataRow(
                `${this._label(fan, resolved)} speed`,
                Number.isFinite(rpm) ? `${Math.round(rpm)} RPM` : "—",
                () => this._moreInfo(fan.entity_id),
                undefined,
                TIPS.fanRpm,
                fan.entity_id,
              ),
            );
          }
        }
      }
      if (primaryFan !== undefined && presetOptions.length > 0) {
        const entity = primaryFan;
        rows.push(html`<div class="row" title=${TIPS.fanPreset}>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${entity.entity_id}
            aria-label="Open fan details"
            @click=${() => this._moreInfo(entity.entity_id)}
          >Preset</button>
          <select
            class="inline-select"
            aria-label="Fan preset"
            ?disabled=${offline}
            @change=${(event: Event) => this._onFanPresetChange(event)}
          >
            ${presetOptions.map(
              (option) =>
                html`<option value=${option} ?selected=${option === preset}>
                  ${truncate(option, 24)}
                </option>`,
            )}
          </select>
        </div>`);
      }
      // the preset lives ONLY on the fan entity; read-only Spark fans
      // summarize their duty percentage instead.
      const presetSummary =
        typeof preset === "string" && preset ? preset : null;
      const summary =
        presetSummary ?? (fanPercent !== null ? fmtPercent(fanPercent) : "—");
      const summaryEntity =
        presetSummary !== null
          ? primaryFan
          : fanPercent !== null
            ? percentEntity
            : undefined;
      const summaryTarget =
        summaryEntity === undefined
          ? undefined
          : {
              entityId: summaryEntity.entity_id,
              title:
                presetSummary !== null
                  ? `${TIPS.fanPreset} — opens the fan entity`
                  : `${TIPS.fanPercent} — opens the fan entity reporting it`,
              ariaLabel:
                presetSummary !== null
                  ? `Open fan preset details: ${summary}`
                  : `Open fan duty details: ${summary}`,
              onClick: () => this._moreInfo(summaryEntity.entity_id),
            };
      byKey.set(
        "fan",
        dataPanel(
          "fan",
          ICONS.fan,
          "Fan & Cooling",
          summary,
          html`${rows}`,
          this._chartFor("fan", resolved),
          this._panelState("fan").open,
          this._panelState("fan").onToggle,
          summaryTarget,
        ),
      );
    }

    const inference = this._inference(resolved);
    if (inference !== nothing) {
      byKey.set("inference", inference);
    }

    const costs = this._costs(resolved);
    if (costs !== nothing) {
      byKey.set("costs", costs);
    }

    // Network: hostname / ip / cluster membership.
    const networkRows: unknown[] = [];
    if (resolved.hostname !== undefined) {
      const entity = resolved.hostname;
      networkRows.push(
        dataRow(
          this._label(entity, resolved),
          entity.state,
          () => this._moreInfo(entity.entity_id),
          undefined,
          TIPS.hostname,
          entity.entity_id,
        ),
      );
    }
    if (resolved.ip !== undefined) {
      const entity = resolved.ip;
      networkRows.push(
        dataRow(
          this._label(entity, resolved),
          entity.state,
          () => this._moreInfo(entity.entity_id),
          undefined,
          TIPS.ip,
          entity.entity_id,
        ),
      );
    }
    if (resolved.device?.via_device_id) {
      networkRows.push(dataRow("ConnectX-7", "Yes", undefined, undefined, TIPS.connect));
    }
    const hostnameEntity = resolved.hostname;
    const networkSummary = hostnameEntity?.state ?? "—";
    if (networkRows.length > 0 && visible("network")) {
      const summaryTarget =
        hostnameEntity === undefined
          ? undefined
          : {
              entityId: hostnameEntity.entity_id,
              title: `${TIPS.hostname} — opens the hostname entity`,
              ariaLabel: `Open hostname details: ${networkSummary}`,
              onClick: () => this._moreInfo(hostnameEntity.entity_id),
            };
      byKey.set(
        "network",
        dataPanel(
          "network",
          ICONS.globe,
          "Network",
          networkSummary,
          html`${networkRows}`,
          undefined,
          this._panelState("network").open,
          this._panelState("network").onToggle,
          summaryTarget,
        ),
      );
    }

    // Diagnostics: OS / Jetpack / L4T (existence-gated board fields),
    // then the health probes — throttle flag, OC counters, codec blocks —
    // each row existence-gated like the board fields above.
    const diagnostics: unknown[] = [];
    for (const entity of [resolved.system, resolved.jetpack, resolved.l4t]) {
      if (entity !== undefined) {
        const tip =
          entity === resolved.system
            ? TIPS.system
            : entity === resolved.jetpack
              ? TIPS.jetpack
              : TIPS.l4t;
        diagnostics.push(
          dataRow(
            this._label(entity, resolved),
            entity.state,
            () => this._moreInfo(entity.entity_id),
            undefined,
            tip,
            entity.entity_id,
          ),
        );
      }
    }
    if (resolved.throttleActive !== undefined) {
      const entity = resolved.throttleActive;
      diagnostics.push(
        dataRow(
          this._label(entity, resolved),
          entity.state,
          () => this._moreInfo(entity.entity_id),
          undefined,
          TIPS.throttle,
          entity.entity_id,
        ),
      );
    }
    if (resolved.ocCounters.length > 0) {
      const counters = resolved.ocCounters.map((oc, index) => {
        const label = this._label(oc, resolved)
          .replace(/^oc\s+/, "")
          .replace(/\s+events$/, "");
        const value = parseFiniteNumber(oc.state);
        return html`${index > 0 ? " · " : nothing}<button
          type="button"
          class="oc-seg"
          data-entity-id=${oc.entity_id}
          @click=${() => this._moreInfo(oc.entity_id)}
        >
          ${label} ${value !== null ? fmtCompact(value) : oc.state.trim() !== "" ? oc.state : "—"}
        </button>`;
      });
      diagnostics.push(
        dataRow(
          "oc events",
          html`${counters}`,
          undefined,
          undefined,
          TIPS.ocEvents,
        ),
      );
    }
    const jetpackEntity = resolved.jetpack;
    const diagnosticsSummary =
      jetpackEntity === undefined ? "—" : `Jetpack ${jetpackEntity.state}`;
    if (diagnostics.length > 0 && visible("diagnostics")) {
      const summaryTarget =
        jetpackEntity === undefined
          ? undefined
          : {
              entityId: jetpackEntity.entity_id,
              title: `${TIPS.jetpack} — opens the Jetpack entity`,
              ariaLabel: `Open Jetpack details: ${diagnosticsSummary}`,
              onClick: () => this._moreInfo(jetpackEntity.entity_id),
            };
      byKey.set(
        "diagnostics",
        dataPanel(
          "diagnostics",
          ICONS.activity,
          "Diagnostics",
          // the collapsed chip names the figure — Jetpack <version>
          diagnosticsSummary,
          html`${diagnostics}`,
          undefined,
          this._panelState("diagnostics").open,
          this._panelState("diagnostics").onToggle,
          summaryTarget,
        ),
      );
    }

    // Engines: the silicon blocks this device actually exposes, rendered
    // served-and-MEASURED only — an engine whose kernel exposes no
    // utilization counter (ape/dla/pva/se under a host1x actmon tree
    // that lacks the node; jtop 7.2.2 is frequency-only) states
    // ``unavailable`` forever, and a wall of grey unavailables is
    // scanner noise. The entity stays (honest data, device page keeps
    // the full inventory); the panel curates. Existence-gated like
    // every panel; a device without the engines section has no row.
    const engineRows: unknown[] = [];
    let enginesShown = 0;
    for (const engine of resolved.engines) {
      const value = parseFiniteNumber(engine.state);
      if (value === null) continue;
      enginesShown++;
      const label = this._label(engine, resolved)
        .replace(/^engine\s+/, "")
        .replace(/\s+load$/, "")
        .toUpperCase();
      engineRows.push(
        dataRow(
          label,
          `${value.toFixed(1)} %`,
          () => this._moreInfo(engine.entity_id),
          undefined,
          TIPS.engine,
          engine.entity_id,
        ),
      );
    }
    for (const codec of resolved.codecUtilization) {
      const value = parseFiniteNumber(codec.state);
      if (value === null) continue;
      engineRows.push(
        dataRow(
          this._label(codec, resolved),
          `${value.toFixed(1)} %`,
          () => this._moreInfo(codec.entity_id),
          undefined,
          TIPS.codec,
          codec.entity_id,
        ),
      );
    }
    if (engineRows.length > 0 && visible("engines")) {
      const encoderEntity = resolved.codecUtilization.find((c) =>
        c.entity_id.endsWith("_encoder_utilization"),
      );
      const encoderPct =
        encoderEntity !== undefined
          ? parseFiniteNumber(encoderEntity.state)
          : null;
      const enginesSummary =
        encoderPct !== null
          ? `encoder ${encoderPct.toFixed(0)} %`
          : `${enginesShown} engines`;
      const summaryTarget =
        encoderEntity !== undefined && encoderPct !== null
          ? {
              entityId: encoderEntity.entity_id,
              title: `${TIPS.codec} — opens the encoder utilization entity`,
              ariaLabel: `Open encoder utilization details: ${enginesSummary}`,
              onClick: () => this._moreInfo(encoderEntity.entity_id),
            }
          : undefined;
      byKey.set(
        "engines",
        dataPanel(
          "engines",
          ICONS.chip,
          "Engines",
          enginesSummary,
          html`${engineRows}`,
          this._chartFor("engines", resolved),
          this._panelState("engines").open,
          this._panelState("engines").onToggle,
          summaryTarget,
        ),
      );
    }

    const panels = this._sectionOrder()
      .map((key) => byKey.get(key))
      .filter((node): node is TemplateResult => node !== undefined);
    return panels.length > 0 ? html`${panels}` : nothing;
  }

  /** Hero inner content per variant (the `.head` flex children). */
  private _hero(resolved: ResolvedDevice, variant: string): unknown {
    const hero = this._heroStyle;
    const titleText = this._config.name ?? resolved.title;
    const deviceId = resolved.deviceId;
    const onOpen = (id: string): void => this._devicePage(id);
    const name = heroNameLink(
      deviceId,
      titleText,
      truncate(titleText),
      onOpen,
    );
    const menuBtn = kebabButton(() => this._toggleMenu(), this._menuOpen);
    // Device render when the model matches an asset; the generic device
    // glyph degrades for unmatched models (Orin NX has no render yet).
    // The hero renders BARE by default; the accent plate is opt-in
    // (editor checkbox / `image_plate: true`).
    const plate = this._config.image_plate === true;
    const image = deviceImage(
      resolved.device?.name,
      resolved.device?.model,
      this._config.name,
    );
    const media = heroMediaLink(
      deviceId,
      titleText,
      image
        ? imageBox(image, variant === "chip", !plate)
        : iconBox(ICONS.devices, variant === "chip", !plate),
      onOpen,
    );
    const meta = html`<div class="meta">
      ${name}
      ${this._status(resolved)}
    </div>`;
    // Center header: stacked column — media / name / status
    // [/chip stats]. The chip strip renders HERE only when the variant is
    // chip (its inline row relocated); detailed bars stay in the body,
    // compact has none. Kebab absolute top-right, hooks for tests.
    if (resolveHeader(this._config) === "center") {
      // center chip strip: ONLY the chips hero (bars/circles stay in the
      // body; none has none).
      const centerStats =
        hero === "chips" ? this._heroBody(resolved, "chips") : nothing;
      return html`<div class="hero-col" data-hero-media>${media}</div>
        ${heroNameLink(deviceId, titleText, truncate(titleText), onOpen, true)}
        <div data-hero-meta>${this._status(resolved)}</div>
        ${centerStats}
        ${menuBtn}
        ${this._menu(resolved)}`;
    }
    if (variant === "chip") {
      // the inline strip rides only on the chips hero; circles render the
      // rings below and bars the detailed body (single source per hero)
      const inlineStats = hero === "chips" ? this._heroBody(resolved, "chips") : nothing;
      return html`${media}
        ${meta}
        ${inlineStats}
        ${menuBtn}
        ${this._menu(resolved)}`;
    }
    return html`${media} ${meta} ${menuBtn} ${this._menu(resolved)}`;
  }

  override render(): unknown {
    const variant = this._variant;
    if (this._config.device === undefined || this._config.device === "") {
      return html`<ha-card class=${`card ${variant}`}>
        <div class="placeholder">
          Configure the Jetson device card: pick a device in the editor.
        </div>
      </ha-card>`;
    }
    const resolved = this._resolved();
    if (resolved === null) {
      return html`<ha-card class=${`card ${variant}`}>
        <div class="placeholder">
          Device “${truncate(this._config.device)}” not found.
        </div>
      </ha-card>`;
    }
    const center = resolveHeader(this._config) === "center";
    const headCls = center ? "head center" : "head";
    const stateCls =
      resolved.online === true
        ? "is-on"
        : resolved.online === false
          ? "is-offline"
          : "";
    const accentStyle =
      this._config.accent === undefined || this._config.accent === ""
        ? nothing
        : `--jolt-accent: ${this._config.accent}`;
    return html`<ha-card
      class=${`card ${variant} ${stateCls}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${variant}
      data-stats-style=${this._heroStyle}
      data-header=${resolveHeader(this._config)}
      style=${accentStyle === nothing ? "" : accentStyle}
    >
      <div class=${headCls}>${this._hero(resolved, variant)}</div>
      ${this._heroStyle === "bars" ? this._heroBody(resolved, "bars") : nothing}
      ${
        this._heroStyle === "circles"
          ? this._heroBody(resolved, "circles")
          : nothing
      }
      ${this._sections(resolved)}
    </ha-card>`;
  }
}

customElements.define(CARD_TAG, JoltDeviceCard);

/**
 * HACS / lovelace auto-offer registration.
 *
 * The descriptor `type` is the BARE tag (`jolt-device-card`), NOT the
 * `custom:`-prefixed config type: the HA card picker prepends the prefix
 * itself, so a pre-prefixed descriptor double-prefixes and the picker
 * preview dies on `customElements.whenDefined("custom:…")` — permanent
 * spinner + "Custom element not found" (see types.ts). `preview: true`
 * makes the picker mount the live stub-config card.
 */
if (typeof window !== "undefined") {
  const descriptors: CustomCardDescriptor[] = [
    {
      type: CARD_TAG,
      name: "Jolt Device Card",
      description: "Per-host dashboard for the Jolt integration",
      preview: true,
    },
  ];
  window.customCards = window.customCards ?? [];
  for (const descriptor of descriptors) {
    if (!window.customCards.some((card) => card.type === descriptor.type)) {
      window.customCards.push(descriptor);
    }
  }
}

declare global {
  interface Window {
    customCards?: CustomCardDescriptor[];
  }
  interface HTMLElementTagNameMap {
    "jolt-device-card": JoltDeviceCard;
  }
}
