/**
 * `jolt-cluster-card` — DGX Spark cluster summary card.
 *
 * Visual language: HA-PC-control-card (see card-ui.ts) — same token bridge,
 * hero, and density variants as the device card (`compact | chip |
 * detailed`, default `chip`; legacy variant names resolve through the
 * same ladder).
 *
 * Layout: hero (cluster title, members-online status, aggregate mini-stats /
 * metric bars for the cluster aggregates) / degraded banner (click-through
 * to an offline member — the fleet-safety surface, always visible) /
 * collapsed-by-default panels (members — the roster with per-member link
 * detail) / kebab menu. The
 * cluster exposes no controls beyond the menu; there is no actions row.
 * Missing entities collapse their section — the card never errors.
 *
 * Data source is entities-only: the cluster device's entities (stable
 * `cluster-<uuid>-<suffix>` unique ids, cluster.py) + member devices via
 * `via_device_id`). No custom websocket API.
 */

import { html, nothing, type TemplateResult } from "lit";
import { unsafeHTML } from "lit/directives/unsafe-html.js";
import {
  CLUSTER_CARD_TAG,
  CLUSTER_CARD_TYPE,
  CLUSTER_EDITOR_TAG,
  CLUSTER_GAUGE_KEYS,
  CLUSTER_POWER_BAR_W,
  DEVICE_TEMP_BAR_C,
} from "./const";
import "./cluster-editor";
import type { JoltClusterCardEditor } from "./cluster-editor";
import {
  TIPS,
  densityFromHero,
  dataPanel,
  dataRow,
  kebabButton,
  kebabMenu,
  clockOptionLabel,
  heroMediaLink,
  heroNameLink,
  heroStatKeys,
  ICONS,
  iconBox,
  inferenceIcon,
  inferenceServerView,
  renderHero,
  type GaugeSpec,
  resolveHeader,
  sectionVisible,
  stackBox,
} from "./card-ui";
import { JoltCardBase } from "./card-base";
import { DEVICE_IMAGES } from "./device-images";
import {
  fmtMemory,
  fmtPercent,
  fmtTemp,
  fmtWatts,
  numAttr,
  parseFiniteNumber,
  truncate,
} from "./format";
import {
  clusterDevices,
  inferencePhaseTotal,
  resolveCluster,
  type InferenceServer,
  type ResolvedCluster,
  type ResolvedMember,
} from "./ha-data";
import { RegistryBindingController } from "./registry-binding";
import type {
  CustomCardDescriptor,
  HaState,
  HassLike,
  JoltClusterCardConfig,
} from "./types";

/** Attr shape of the cluster per-member entities (interconnect,
 * members-data-rate): keyed by entry title, hostname inside. */
interface MemberAttrEntry {
  hostname?: string;
  state?: string;
  speed_mbps?: number;
  gib_s?: number;
  links?: Array<Record<string, unknown>>;
}

/**
 * Staged member-to-attr join: unique hostname, hostname hits narrowed by
 * title prefix, then a UNIQUE title prefix (legacy agents serve no
 * hostname). Ambiguous shapes degrade to undefined -- never a
 * cross-assigned row (CR review: byHost last-wins).
 */
function joinMemberAttr<T extends MemberAttrEntry>(
  attrs: Record<string, T>,
  member: { title: string; hostname?: string },
): T | undefined {
  const entries = Object.entries(attrs);
  const hostHits =
    member.hostname !== undefined
      ? entries.filter(([, detail]) => detail.hostname === member.hostname)
      : [];
  if (hostHits.length === 1) return hostHits[0]![1];
  if (hostHits.length > 1) {
    const narrowed = hostHits.filter(([key]) => key.startsWith(member.title));
    if (narrowed.length === 1) return narrowed[0]![1];
  }
  const prefixHits = entries.filter(([key]) => key.startsWith(member.title));
  return prefixHits.length === 1 ? prefixHits[0]![1] : undefined;
}

/** Row label for a member: product name (vendor prefix stripped)
 * disambiguated by hostname -- twins share a registry name. */
function memberLabel(member: { title: string; hostname?: string }): string {
  return [member.title.replace(/^NVIDIA\s+/, ""), member.hostname]
    .filter((part): part is string => part !== undefined)
    .join(" \u00b7 ");
}

/** Aggregate row with an optional sub-line (range/source note); clickable
 * to the backing aggregate entity's more-info view. */
function clusterAggregateRow(
  label: string,
  value: string,
  sub: string | null,
  entity: HaState,
  title: string,
  ariaLabel: string,
  onOpen: () => void,
): TemplateResult {
  return html`<button
    type="button"
    class="row"
    title=${title}
    data-entity-id=${entity.entity_id}
    aria-label=${ariaLabel}
    @click=${onOpen}
  >
    <span class="rcol">
      <span class="rlabel">${label}</span>
      ${sub === null ? nothing : html`<span class="sub">${sub}</span>`}
    </span>
    <span class="rval mono">${value}</span>
  </button>`;
}

export class JoltClusterCard extends JoltCardBase<JoltClusterCardConfig> {
  constructor() {
    super({ type: CLUSTER_CARD_TYPE });
  }

  /** Entity-registry lifecycle: fetch-once-per-connection, race-safe. */
  private _registry = new RegistryBindingController(this, () => this._hass);

  protected override get cardType(): string {
    return CLUSTER_CARD_TYPE;
  }

  /** Collapse keys hang off the CLUSTER device id. */
  protected override get panelScope(): string | undefined {
    return this._config.cluster;
  }

  getCardSize(): number {
    const density = densityFromHero(this._heroStyle);
    return { compact: 2, chip: 4, detailed: 5 }[density];
  }

  /** GUI-editor discovery (lovelace custom-card convention). */
  static async getConfigElement(): Promise<JoltClusterCardEditor> {
    return document.createElement(CLUSTER_EDITOR_TAG) as JoltClusterCardEditor;
  }

  /** Stub for "Add card": first cluster device if detectable. */
  static getStubConfig(hass?: HassLike): JoltClusterCardConfig {
    const config: JoltClusterCardConfig = { type: CLUSTER_CARD_TYPE };
    if (hass !== undefined) {
      // Sync stub-pick runs on `hass.entities` only (the WS registry is
      // async — see registry-binding.ts); the editor's picker covers the rest.
      const [first] = clusterDevices(hass);
      if (first !== undefined) config.cluster = first.id;
    }
    return config;
  }

  private _resolved(): ResolvedCluster | null {
    if (this._hass === undefined || this._config.cluster === undefined) {
      return null;
    }
    return resolveCluster(
      this._hass,
      this._config.cluster,
      this._registry.registry,
    );
  }

  /**
   * The cluster power entity matching the displayed value: the finite
   * `power` aggregate wins, else the finite `gpuPower` fallback.
   */
  private _displayedPowerEntity(
    resolved: ResolvedCluster,
  ): ResolvedCluster["power"] {
    if (this._finite(resolved.power) !== null) return resolved.power;
    if (this._finite(resolved.gpuPower) !== null) return resolved.gpuPower;
    return resolved.power ?? resolved.gpuPower;
  }

  /**
   * Aggregates with data behind them — the resolver's availability
   * intersection keeps the data-gating; the config owns membership+ORDER.
   */
  private _heroAvailable(resolved: ResolvedCluster): string[] {
    const servers = resolved.members.flatMap(
      (member) => member.inferenceServers ?? [],
    );
    return [
      resolved.cpu !== undefined ? "cpu" : null,
      resolved.gpu !== undefined ? "gpu" : null,
      resolved.memory !== undefined ? "memory" : null,
      (resolved.power !== undefined || resolved.gpuPower !== undefined) ? "power" : null,
      resolved.fanPercent !== undefined || resolved.fanRpm !== undefined
        ? "fan"
        : null,
      resolved.gpuTemperature !== undefined ? "gpu_temp" : null,
      resolved.cpuTemperature !== undefined ? "cpu_temp" : null,
      inferencePhaseTotal(servers, "prefill") !== null ? "prefill" : null,
      inferencePhaseTotal(servers, "decode") !== null ? "decode" : null,
    ].filter((key): key is string => key !== null);
  }

  /** Cluster temperature bar ceiling from the aggregate's own limit attrs. */
  private _tempScale(entity: {
    attributes: Record<string, unknown>;
  }): { scale: number; declared: boolean } {
    let scale: number | null = null;
    for (const key of ["max_temp_c", "crit_temp_c"]) {
      const value = parseFiniteNumber(entity.attributes[key]);
      if (value !== null && value > 0 && (scale === null || value > scale)) {
        scale = value;
      }
    }
    return { scale: scale ?? DEVICE_TEMP_BAR_C, declared: scale !== null };
  }

  /** Aggregate carries a usable reading: finite state or finite min/max
   * attrs — the data gate for the temperature/fan panels. */
  private _hasNumericData(entity: HaState | undefined): boolean {
    if (entity === undefined) return false;
    return (
      this._finite(entity) !== null ||
      numAttr(entity.attributes, "min") !== null ||
      numAttr(entity.attributes, "max") !== null
    );
  }

  /** Member min–max range from the aggregate attrs (`fmtTemp` /
   * `fmtPercent` / RPM helper applied to the max endpoint). */
  private _range(
    entity: HaState | undefined,
    formatMax: (value: number | null) => string,
  ): string | null {
    if (entity === undefined) return null;
    const min = numAttr(entity.attributes, "min");
    const max = numAttr(entity.attributes, "max");
    if (min === null || max === null) return null;
    return `${Math.round(min)}\u2013${formatMax(max)}`;
  }

  /** RPM display helper — integer RPM or em dash. */
  private _fmtRpm(value: number | null): string {
    return value === null ? "\u2014" : `${Math.round(value)} RPM`;
  }

  /** True when any member's per-member CPU temperature entry came from the
   * SoC fallback zone (`source: "soc"`) — label the aggregate honestly. */
  private _cpuTemperatureSoc(entity: HaState | undefined): boolean {
    const raw = entity?.attributes["per_member"];
    if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
      return false;
    }
    for (const detail of Object.values(raw as Record<string, unknown>)) {
      if (
        detail !== null &&
        typeof detail === "object" &&
        (detail as { source?: unknown }).source === "soc"
      ) {
        return true;
      }
    }
    return false;
  }

  /**
   * The cluster power denominator — the SUM of the members'
   * `max_power_w` envelope attrs (each board's mode budget / TDP).
   * Members without the attr contribute nothing; NO member carrying it
   * ⇒ the legacy 240 W scale. The member walk reuses the cluster
   * resolution's own per-member `resolveDevice` pass (`member.power`) —
   * never a second resolution.
   */
  private _powerEnvelope(resolved: ResolvedCluster): number {
    let total = 0;
    for (const member of resolved.members) {
      const declared =
        member.power === undefined
          ? null
          : numAttr(member.power.attributes, "max_power_w");
      if (declared !== null && declared > 0) total += declared;
    }
    return total > 0 ? total : CLUSTER_POWER_BAR_W;
  }

  /**
   * The members the cluster counts as offline: `online === false` (their
   * own agent_connected) OR named in the members_online `offline` attr —
   * the integration's truth carrier, which also catches members
   * whose agent state is merely `unavailable`.
   */
  private _offlineMembers(resolved: ResolvedCluster): ResolvedMember[] {
    const raw = resolved.membersOnline?.attributes["offline"];
    const titles = new Set(
      Array.isArray(raw)
        ? raw.filter((value): value is string => typeof value === "string")
        : [],
    );
    return resolved.members.filter(
      (member) => member.online === false || titles.has(member.title),
    );
  }

  /**
   * Kebab menu: Device Page ┊ Clear Cache ┊ power trio. Clear Cache fans
   * the drop-cache press out over every member that serves the button
   * (the device card's per-host action, cluster-wide); hidden until at
   * least one member exposes it. Shared `kebabMenu` body — every entry
   * iconified, device-card parity.
   */
  private _menu(resolved: ResolvedCluster): unknown {
    if (!this._menuOpen) return nothing;
    const press = (entityId: string | undefined): void => {
      if (entityId === undefined) return;
      void this._hass?.callService("button", "press", { entity_id: entityId });
    };
    const cacheMembers = resolved.members.filter(
      (member) => member.dropCache !== undefined,
    );
    return kebabMenu(
      [
        [
          {
            icon: ICONS.devices,
            label: "Device Page",
            action: () => this._devicePage(resolved.clusterDeviceId),
          },
        ],
        cacheMembers.length > 0
          ? [
              {
                icon: ICONS.cache,
                label: "Clear Cache",
                action: () => {
                  for (const member of cacheMembers) {
                    press(member.dropCache?.entity_id);
                  }
                },
              },
            ]
          : [],
        [
          resolved.shutdown !== undefined
            ? {
                icon: ICONS.power,
                label: "Shutdown",
                action: () => press(resolved.shutdown?.entity_id),
              }
            : null,
          resolved.suspend !== undefined
            ? {
                icon: ICONS.powerSleep,
                label: "Suspend",
                action: () => press(resolved.suspend?.entity_id),
              }
            : null,
          resolved.restart !== undefined
            ? {
                icon: ICONS.restart,
                label: "Restart",
                action: () => press(resolved.restart?.entity_id),
              }
            : null,
        ].filter((entry): entry is NonNullable<typeof entry> => entry !== null),
      ],
      () => {
        this._menuOpen = false;
      },
    );
  }

  /** Status dot + members-available text: `N/TOTAL active` — the
   * members_online sensor is the availability truth; member counts pad. */
  private _status(resolved: ResolvedCluster): unknown {
    const degraded = resolved.degraded?.state === "on";
    const cls = resolved.membersOnline === undefined ? "idle" : degraded ? "alert" : "live";
    const sensor = resolved.membersOnline?.state;
    const text =
      /^\d+\/\d+$/.test(sensor ?? "")
        ? `${sensor} active`
        : resolved.members.length > 0
          ? `${
              resolved.members.filter((member) => member.online === true).length
            }/${resolved.members.length} active`
          : "—";
    const membersOnline = resolved.membersOnline;
    return html`<div class="status">
      <span class="sr-only" role="status">${text}</span>
      ${membersOnline !== undefined
        ? html`<button
            type="button"
            class="status-activate"
            data-entity-id=${membersOnline.entity_id}
            aria-label=${`Members online: ${text} — open details`}
            @click=${() => this._moreInfo(membersOnline.entity_id)}
          >
            <span class="dot ${cls}" aria-hidden="true"></span>${text}
          </button>`
        : html`<span class="dot ${cls}" aria-hidden="true"></span>${text}`}
    </div>`;
  }

  /** Degraded banner: any member offline → click-through to it. */
  private _banner(resolved: ResolvedCluster): unknown {
    if (resolved.degraded?.state !== "on") return nothing;
    const offline = this._offlineMembers(resolved);
    const titles = offline.map((member) => truncate(member.title, 24));
    const text =
      titles.length > 0
        ? `${titles.length} offline: ${titles.join(", ")}`
        : "cluster degraded";
    const anchor = offline.find(
      (member) => member.moreInfoEntity !== undefined,
    )?.moreInfoEntity;
    return html`<div class="banner">
      <span class="sr-only" role="status">⚠ ${text}</span>
      <button
        type="button"
        ?disabled=${anchor === undefined}
        data-entity-id=${anchor ?? nothing}
        title=${anchor === undefined ? "" : "Open the offline member"}
        aria-label=${`Open offline member details: ⚠ ${text}`}
        @click=${() => this._moreInfo(anchor)}
      >
        ⚠ ${text}
      </button>
    </div>`;
  }

  /**
   * One hero gauge's value+fraction -- the CARD-specific part of the
   * hero ladder; chips/bars/circles rendering is the shared `renderHero`.
   * Memory varies by density: the GiB pair reads on rows/chips, the
   * ring carries the percent only (device-card circles contract).
   */
  private _gauge(
    key: string,
    resolved: ResolvedCluster,
    hero: "chips" | "bars" | "circles",
  ): GaugeSpec | undefined {
    switch (key) {
      case "cpu": {
        const entity = resolved.cpu;
        if (entity === undefined) return undefined;
        const cpu = this._finite(entity);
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
        const used = this._finite(entity);
        const total = numAttr(entity.attributes, "total_gib");
        const percent = numAttr(entity.attributes, "percent");
        const fraction =
          percent !== null
            ? percent / 100
            : used !== null && total !== null && total > 0
              ? used / total
              : null;
        return {
          key,
          label: "RAM",
          value:
            hero === "circles"
              ? fmtPercent(fraction === null ? null : fraction * 100)
              : fmtMemory(used, total),
          fraction,
          title: TIPS.memory,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "fan": {
        const percent = this._finite(resolved.fanPercent);
        const rpm = this._finite(resolved.fanRpm);
        const entity =
          percent !== null
            ? resolved.fanPercent
            : rpm !== null
              ? resolved.fanRpm
              : (resolved.fanPercent ?? resolved.fanRpm);
        if (entity === undefined) return undefined;
        return {
          key,
          label: "FAN",
          value:
            percent !== null
              ? fmtPercent(percent)
              : rpm !== null
                ? this._fmtRpm(rpm)
                : "—",
          fraction: percent === null ? null : percent / 100,
          title:
            percent !== null
              ? "Cluster fan duty median across live members"
              : rpm !== null
                ? "Cluster fan RPM median across live members"
                : "Cluster fan aggregate is unavailable",
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "gpu_temp":
      case "cpu_temp": {
        const entity =
          key === "gpu_temp" ? resolved.gpuTemperature : resolved.cpuTemperature;
        if (entity === undefined) return undefined;
        const temp = this._finite(entity);
        const { scale, declared } = this._tempScale(entity);
        const label = key === "gpu_temp" ? "GPU TEMP" : "CPU TEMP";
        return {
          key,
          label,
          value: fmtTemp(temp),
          fraction:
            temp === null
              ? null
              : Math.max(0, Math.min(1, temp / scale)),
          title: `${key === "gpu_temp" ? TIPS.gpuTemp : TIPS.cpuTemp} — cluster aggregate, scaled to ${declared ? `${scale} °C aggregate limit` : `the ${DEVICE_TEMP_BAR_C} °C fallback (no limit reported)`}`,
          entityId: entity.entity_id,
          onClick: () => this._moreInfo(entity.entity_id),
        };
      }
      case "prefill":
      case "decode": {
        const servers = resolved.members.flatMap(
          (member) => member.inferenceServers ?? [],
        );
        const total = inferencePhaseTotal(servers, key);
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
        const watts =
          this._finite(resolved.power) ?? this._finite(resolved.gpuPower);
        if (watts === undefined) return undefined;
        const entity = this._displayedPowerEntity(resolved);
        // Bar scale: the SUM of member max_power_w envelopes when any
        // member declares one, the legacy 240 W scale otherwise; pins
        // at full beyond, the text keeps the exact sum.
        return {
          key: "power",
          label: "PWR",
          value: fmtWatts(watts),
          fraction: watts === null ? null : watts / this._powerEnvelope(resolved),
          title: "Summed onboard module/GPU power across member devices (not wall power)",
          entityId: entity?.entity_id,
          onClick: () => this._moreInfo(entity?.entity_id),
        };
      }
    }
  }

  /** The hero ladder body for the configured gauges -- one spec build,
   * shared renderer (chips / bars / real circles). */
  private _heroBody(resolved: ResolvedCluster, hero: "chips" | "bars" | "circles"): unknown {
    const specs = heroStatKeys(
      this._config.gauges,
      CLUSTER_GAUGE_KEYS,
      this._heroAvailable(resolved),
    )
      .map((key) => this._gauge(key, resolved, hero))
      .filter((spec): spec is GaugeSpec => spec !== undefined);
    return renderHero(specs, hero);
  }

  /** One member's GPU-clock row → `select.select_option` on THAT member's
   * entity; the same fire-and-forget path as the device card. */
  private _onMemberClockChange(member: ResolvedMember, event: Event): void {
    if (member.gpuClock === undefined) return;
    const option = (event.target as HTMLSelectElement).value;
    void this._hass?.callService("select", "select_option", {
      entity_id: member.gpuClock.entity_id,
      option,
    });
  }

  /** Collapsible panels: the merged Members roster (per-member link
   * detail as the row sub-line — the former Members + Interconnect pair),
   * aggregate power, per-member clock limits. Visibility is the shared
   * `sectionVisible` — canonical `sections` list, legacy `panels` map.
   * The merged panel answers to BOTH keys on either shape (the
   * interconnect key lives on for pre-merge configs). */
  private _panels(resolved: ResolvedCluster): unknown {
    const visible = (key: string): boolean => sectionVisible(key, this._config);
    // Canonical `sections` lists are allowlists — either key shows the
    // merged panel. Legacy `panels` maps default absent keys ON, so the
    // interconnect arm needs an explicit `true` (a plain `{members:
    // false}` still hides; `{members: false, interconnect: true}` keeps
    // the surface — CR review nitpick).
    const membersVisible = Array.isArray(this._config.sections)
      ? visible("members") || visible("interconnect")
      : visible("members") || this._config.panels?.interconnect === true;
    const panels: unknown[] = [];
    if (resolved.members.length > 0 && membersVisible) {
      const offlineIds = new Set(
        this._offlineMembers(resolved).map((member) => member.deviceId),
      );
      // Per-member link detail from the interconnect entity attrs (keyed
      // by member title, cluster.py) — members without an entry render
      // the honest no-data sub, never a fabricated link.
      const attrs = resolved.interconnect
        ? ((resolved.interconnect.attributes ?? {}) as Record<string, MemberAttrEntry>)
        : {};
      const rows = resolved.members.map((member) => {
        const offline = offlineIds.has(member.deviceId);
        const detail = joinMemberAttr(attrs, member);
        const up = detail?.state === "up";
        const links = Array.isArray(detail?.links) ? detail!.links! : [];
        const first = links[0] ?? {};
        const port =
          typeof first.ib_device === "string"
            ? first.ib_device
            : undefined;
        const fw = typeof first.fw_ver === "string" ? first.fw_ver : undefined;
        const speed =
          typeof detail?.speed_mbps === "number" ? detail.speed_mbps : undefined;
        const sub =
          port !== undefined || fw !== undefined
            ? [port, fw !== undefined ? `fw ${fw}` : null]
                .filter((part): part is string => part !== null)
                .join(" · ")
            : links.length > 0
              ? "link details pending agent upgrade"
              : "no link data";
        const dot = offline
          ? "alert"
          : member.online === true || up
            ? "live"
            : "idle";
        const label = memberLabel(member);
        const value =
          speed !== undefined ? `${Math.round(speed / 1000)} Gb` : up ? "link?" : "\u2014";
        const body = html`<span class="rcol">
            <span class="rlabel">${label}</span>
            <span class="sub">${sub}</span>
          </span>
          <span class="rval mono">${value}</span>`;
        const title =
          detail !== undefined
            ? "Fabric link state from the agent's read-only sysfs probe; opens this member's details"
            : "Cluster member status; opens this member's details";
        return member.moreInfoEntity !== undefined
          ? html`<button
              type="button"
              class="row"
              title=${title}
              data-member=${member.deviceId}
              data-entity-id=${member.moreInfoEntity}
              @click=${() => this._moreInfo(member.moreInfoEntity)}
            >
              <span class=${`dot ${dot}`} aria-hidden="true"></span>${body}
            </button>`
          : html`<div class="row" title=${title} data-member=${member.deviceId}>
              <span class=${`dot ${dot}`} aria-hidden="true"></span>${body}
            </div>`;
      });
      panels.push(
        dataPanel(
          "members",
          ICONS.devices,
          "Members",
          `${resolved.members.length} devices`,
          html`${rows}`,
          undefined,
          this._panelState("members").open,
          this._panelState("members").onToggle,
        ),
      );
    }
    const gpuWatts = this._finite(resolved.gpuPower);
    const cpuWatts = this._finite(resolved.cpuPower);
    const panelWatts = this._finite(resolved.power) ?? gpuWatts;
    const powerEntity = this._displayedPowerEntity(resolved);
    // Onboard module/GPU total leads; GPU/CPU rails ride as rows where members
    // serve them (jetson) — the DGX Spark renders the total only. No
    // displayed aggregate entity ⇒ no inert "Total power —" row: the
    // panel collapses unless a rail row has data to show.
    const powerRows: TemplateResult[] = [];
    if (powerEntity !== undefined) {
      powerRows.push(
        dataRow(
          "Total power",
          fmtWatts(panelWatts),
          () => this._moreInfo(powerEntity.entity_id),
          undefined,
          "Summed onboard module/GPU power across member devices (not wall power) — opens the displayed aggregate power entity",
          powerEntity.entity_id,
          "Open onboard power aggregate details",
        ),
      );
    }
    // Rail rows render only when the aggregate carries a number — an
    // unknown/unavailable sum (DGX Spark: no rail telemetry) hides the
    // row entirely, never a "GPU power —" placeholder.
    if (gpuWatts !== null && resolved.gpuPower !== undefined) {
      const entity = resolved.gpuPower;
      powerRows.push(
        dataRow(
          "GPU power",
          fmtWatts(gpuWatts),
          () => this._moreInfo(entity.entity_id),
          undefined,
          "Aggregate GPU-rail power across member devices — opens the gpu_power aggregate",
          entity.entity_id,
          "Open GPU power aggregate details",
        ),
      );
    }
    if (cpuWatts !== null && resolved.cpuPower !== undefined) {
      const entity = resolved.cpuPower;
      powerRows.push(
        dataRow(
          "CPU power",
          fmtWatts(cpuWatts),
          () => this._moreInfo(entity.entity_id),
          undefined,
          "Aggregate CPU-rail power across member devices — opens the cpu_power aggregate",
          entity.entity_id,
          "Open CPU power aggregate details",
        ),
      );
    }
    if (powerRows.length > 0 && visible("power")) {
      const powerSummary = fmtWatts(panelWatts);
      const summaryTarget =
        powerEntity === undefined
          ? undefined
          : {
              entityId: powerEntity.entity_id,
              title:
                "Summed onboard module/GPU power across member devices (not wall power) — opens the displayed aggregate power entity",
              ariaLabel: `Open onboard power aggregate details: ${powerSummary}`,
              onClick: () => this._moreInfo(powerEntity.entity_id),
            };
      panels.push(
        dataPanel(
          "power",
          ICONS.power,
          "Power",
          powerSummary,
          powerRows.length > 1 ? powerRows : powerRows[0],
          undefined,
          this._panelState("power").open,
          this._panelState("power").onToggle,
          summaryTarget,
        ),
      );
    }
    // Per-member GPU clock limits — one row per member that resolves the
    // `gpu_clock` select (same member walk as the roster; no second pass).
    // The row dot mirrors the members panel's availability; a known-offline
    // member's select disables (house rule: offline loses controls).
    const clockMembers = resolved.members.filter(
      (member) => member.gpuClock !== undefined,
    );
    if (clockMembers.length > 0 && visible("clocks")) {
      const offlineIds = new Set(
        this._offlineMembers(resolved).map((member) => member.deviceId),
      );
      // Capped = pinned to a preset rung; `default` (the mode cap) rides
      // along uncapped.
      const capped = clockMembers.filter(
        (member) => member.gpuClock!.state !== "default",
      ).length;
      const rows = clockMembers.map((member) => {
        const dot =
          offlineIds.has(member.deviceId)
            ? "alert"
            : member.online === true
              ? "live"
              : "idle";
        const clockOptions =
          (member.gpuClock!.attributes["options"] as string[] | undefined) ?? [];
        // CR3: name · host -- twins share a registry name; memberLabel().
        const label = memberLabel(member);
        const entity = member.gpuClock;
        return html`<div class="row" title=${TIPS.gpuClock}>
          <span class="dot ${dot}" aria-hidden="true"></span>
          <button
            type="button"
            class="rlabel"
            data-entity-id=${entity?.entity_id ?? nothing}
            aria-label=${`Open details for ${label} GPU clock limit`}
            @click=${() => this._moreInfo(entity?.entity_id)}
          >${label}</button>
          <select
            class="inline-select"
            aria-label=${`${label} GPU clock limit`}
            ?disabled=${member.online === false}
            @change=${(event: Event) =>
              this._onMemberClockChange(member, event)}
          >
            ${clockOptions.map(
              (option) =>
                html`<option
                  value=${option}
                  ?selected=${option === entity?.state}
                >
                  ${truncate(clockOptionLabel(option), 24)}
                </option>`,
            )}
          </select>
        </div>`;
      });
      panels.push(
        dataPanel(
          "clocks",
          ICONS.clock,
          "Clocks",
          capped > 0 ? `${capped} capped` : "—",
          html`${rows}`,
          undefined,
          this._panelState("clocks").open,
          this._panelState("clocks").onToggle,
        ),
      );
    }
    const temperature = this._temperaturePanel(resolved);
    if (temperature !== nothing) {
      panels.push(temperature);
    }
    const fan = this._fanPanel(resolved);
    if (fan !== nothing) {
      panels.push(fan);
    }
    // Inference — the union of the members' detected LLM servers (same
    // per-member resolution as the device card), one row per server with
    // member attribution in the sub line. Rows sort by member then the
    // member's resolved server order (kind, port).
    const inference = this._inference(resolved);
    if (inference !== nothing) {
      panels.push(inference);
    }
    const dataRateEntity = resolved.membersDataRate;
    if (dataRateEntity !== undefined && visible("diagnostics")) {
      // Per-member fabric throughput -- the joined attr value verbatim
      // (GiB/s, the entity's unit); members without data rate honest.
      const rates = (dataRateEntity.attributes ?? {}) as Record<
        string,
        MemberAttrEntry
      >;
      const rows = resolved.members.map((member) => {
        const detail = joinMemberAttr(rates, member);
        const rate = detail?.gib_s;
        return dataRow(
          memberLabel(member),
          rate !== undefined && rate !== null ? `${rate} GiB/s` : "\u2014",
          () => this._moreInfo(dataRateEntity.entity_id),
          undefined,
          "Per-member fabric throughput from the members_data_rate aggregate — opens the aggregate entity (state is the slowest link)",
          dataRateEntity.entity_id,
          `Open members_data_rate aggregate details for ${memberLabel(member)}`,
        );
      });
      const summary = truncate(dataRateEntity.state, 24);
      panels.push(
        dataPanel(
          "diagnostics",
          ICONS.activity,
          "Diagnostics",
          summary,
          html`${rows}`,
          undefined,
          this._panelState("diagnostics").open,
          this._panelState("diagnostics").onToggle,
          {
            entityId: dataRateEntity.entity_id,
            title:
              "Per-member fabric throughput aggregate; the entity state is the slowest link — opens the members_data_rate entity",
            ariaLabel: `Open members_data_rate details: ${summary}`,
            onClick: () => this._moreInfo(dataRateEntity.entity_id),
          },
        ),
      );
    }
    return panels.length > 0 ? html`${panels}` : nothing;
  }

  /** The Temperature panel — cluster GPU/CPU/max temperature medians with
   * min–max member ranges; each row opens its aggregate entity. Data-gated
   * on a finite reading; CPU rows label the SoC fallback honestly. */
  private _temperaturePanel(resolved: ResolvedCluster): unknown {
    if (!sectionVisible("temperature", this._config)) return nothing;
    const gpu = resolved.gpuTemperature;
    const cpu = resolved.cpuTemperature;
    const max = resolved.maxTemperature;
    const entities = [gpu, cpu, max].filter(
      (entity): entity is HaState => entity !== undefined,
    );
    if (entities.length === 0) return nothing;
    if (entities.every((entity) => !this._hasNumericData(entity))) {
      return nothing;
    }
    const rows: TemplateResult[] = [];
    if (gpu !== undefined) {
      const value = fmtTemp(this._finite(gpu));
      rows.push(
        clusterAggregateRow(
          "GPU temperature",
          value,
          this._range(gpu, fmtTemp),
          gpu,
          "Cluster GPU temperature median across live members — opens the gpu_temperature aggregate",
          `Open GPU temperature aggregate details: ${value}`,
          () => this._moreInfo(gpu.entity_id),
        ),
      );
    }
    if (cpu !== undefined) {
      const soc = this._cpuTemperatureSoc(cpu);
      const value = fmtTemp(this._finite(cpu));
      const range = this._range(cpu, fmtTemp);
      const sub =
        soc && range !== null
          ? `${range} \u00b7 SoC source`
          : soc
            ? "SoC source"
            : range;
      rows.push(
        clusterAggregateRow(
          soc ? "CPU/SoC temperature" : "CPU temperature",
          value,
          sub,
          cpu,
          soc
            ? `${TIPS.socTemp} — opens the cpu_temperature aggregate`
            : "Cluster CPU temperature median across live members — opens the cpu_temperature aggregate",
          `Open ${soc ? "CPU/SoC" : "CPU"} temperature aggregate details: ${value}`,
          () => this._moreInfo(cpu.entity_id),
        ),
      );
    }
    if (max !== undefined) {
      const value = fmtTemp(this._finite(max));
      rows.push(
        clusterAggregateRow(
          "Max temperature",
          value,
          this._range(max, fmtTemp),
          max,
          "Hottest zone reading across live members — opens the max_temperature aggregate",
          `Open max temperature aggregate details: ${value}`,
          () => this._moreInfo(max.entity_id),
        ),
      );
    }
    const summaryEntity = max ?? gpu ?? cpu;
    const summary = fmtTemp(this._finite(summaryEntity));
    return dataPanel(
      "temperature",
      ICONS.thermometer,
      "Temperature",
      summary,
      html`${rows}`,
      undefined,
      this._panelState("temperature").open,
      this._panelState("temperature").onToggle,
      summaryEntity === undefined
        ? undefined
        : {
            entityId: summaryEntity.entity_id,
            title:
              "Cluster temperature aggregate — opens the displayed aggregate entity",
            ariaLabel: `Open temperature aggregate details: ${summary}`,
            onClick: () => this._moreInfo(summaryEntity.entity_id),
          },
    );
  }

  /** The Fan panel — median RPM and duty percentage with min–max member
   * ranges; summary is the duty median when present, else RPM. */
  private _fanPanel(resolved: ResolvedCluster): unknown {
    if (!sectionVisible("fan", this._config)) return nothing;
    const rpmEntity = resolved.fanRpm;
    const percentEntity = resolved.fanPercent;
    const entities = [rpmEntity, percentEntity].filter(
      (entity): entity is HaState => entity !== undefined,
    );
    if (entities.length === 0) return nothing;
    if (entities.every((entity) => !this._hasNumericData(entity))) {
      return nothing;
    }
    const rows: TemplateResult[] = [];
    if (rpmEntity !== undefined) {
      const value = this._fmtRpm(this._finite(rpmEntity));
      rows.push(
        clusterAggregateRow(
          "Fan RPM",
          value,
          this._range(rpmEntity, (max) => this._fmtRpm(max)),
          rpmEntity,
          "Cluster fan RPM median across live members — opens the fan_rpm aggregate",
          `Open fan RPM aggregate details: ${value}`,
          () => this._moreInfo(rpmEntity.entity_id),
        ),
      );
    }
    if (percentEntity !== undefined) {
      const value = fmtPercent(this._finite(percentEntity));
      rows.push(
        clusterAggregateRow(
          "Fan duty",
          value,
          this._range(percentEntity, fmtPercent),
          percentEntity,
          "Cluster fan duty median across live members — opens the fan_percent aggregate",
          `Open fan duty aggregate details: ${value}`,
          () => this._moreInfo(percentEntity.entity_id),
        ),
      );
    }
    // Duty median leads; RPM is the honest fallback when no duty value.
    const percentValue = this._finite(percentEntity);
    const rpmValue = this._finite(rpmEntity);
    const summaryEntity =
      percentEntity !== undefined && percentValue !== null
        ? percentEntity
        : rpmEntity !== undefined && rpmValue !== null
          ? rpmEntity
          : (percentEntity ?? rpmEntity);
    const summary =
      summaryEntity === percentEntity && percentEntity !== undefined
        ? fmtPercent(percentValue)
        : this._fmtRpm(rpmValue);
    return dataPanel(
      "fan",
      ICONS.fan,
      "Fan & Cooling",
      summary,
      html`${rows}`,
      undefined,
      this._panelState("fan").open,
      this._panelState("fan").onToggle,
      summaryEntity === undefined
        ? undefined
        : {
            entityId: summaryEntity.entity_id,
            title:
              "Cluster fan aggregate — opens the displayed aggregate entity",
            ariaLabel: `Open fan aggregate details: ${summary}`,
            onClick: () => this._moreInfo(summaryEntity.entity_id),
          },
    );
  }

  /** The Inference panel — aggregated member LLM servers. Missing on
   * every member ⇒ nothing (no empty panel). */
  private _inference(resolved: ResolvedCluster): unknown {
    if (!sectionVisible("inference", this._config)) return nothing;
    const entries: Array<{ member: ResolvedMember; server: InferenceServer }> = [];
    for (const member of resolved.members) {
      for (const server of member.inferenceServers ?? []) {
        entries.push({ member, server });
      }
    }
    if (entries.length === 0) return nothing;
    const state = this._panelState("inference");
    const rows = entries.map(({ member, server }) => {
      const view = inferenceServerView(server);
      const subParts = [memberLabel(member), view.subText].filter(
        (part): part is string => part !== null && part !== "",
      );
      const sub = html`<span class="sub">
          ${subParts.join(" \u00b7 ")}${view.priced
            ? html`<span class="priced" title="pricing known">
                \u00b7\u00a0priced
              </span>`
            : nothing}
        </span>`;
      return html`<button
        type="button"
        class="row inf-row"
        data-server="${server.kind}:${server.port}"
        data-member=${member.deviceId}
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
      `${entries.length} server${entries.length === 1 ? "" : "s"}`,
      html`${rows}`,
      undefined,
      state.open,
      state.onToggle,
    );
  }

  /**
   * The `.head` contents. Left = the classic row; center = the stacked
   * column (media / name / members line [/chip strip]) with the kebab
   * absolute top-right.
   */
  private _head(resolved: ResolvedCluster, variant: string): unknown {
    const hero = this._heroStyle;
    // Hero plate toggle — shared contract with the device card.
    const plate = this._config.image_plate === true;
    const bare = !plate;
    const titleText = this._config.name ?? resolved.title;
    const deviceId = resolved.clusterDeviceId;
    const onOpen = (id: string): void => this._devicePage(id);
    if (resolveHeader(this._config) === "center") {
      const media = heroMediaLink(
        deviceId,
        titleText,
        resolved.members.length > 0
          ? stackBox(
              DEVICE_IMAGES.dgxSpark,
              resolved.members.length,
              true,
              bare,
              true,
            )
          : iconBox(ICONS.devices, false, bare),
        onOpen,
      );
      return html`<div class="head center">
        <div class="hero-col" data-hero-media>${media}</div>
        ${heroNameLink(deviceId, titleText, truncate(titleText), onOpen, true)}
        <div data-hero-meta>${this._status(resolved)}</div>
        ${hero === "chips" ? this._heroBody(resolved, "chips") : nothing}
        ${kebabButton(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(resolved)}
      </div>`;
    }
    const media = heroMediaLink(
      deviceId,
      titleText,
      resolved.members.length > 0
        ? // Stacked hero: one Spark render per member
          // (capped) — falls back to the line-art with no members.
          stackBox(DEVICE_IMAGES.dgxSpark, resolved.members.length, true, bare)
        : iconBox(ICONS.devices, variant === "chip", bare),
      onOpen,
    );
    return html`<div class="head">
        ${media}
        <div class="meta">
          ${heroNameLink(deviceId, titleText, truncate(titleText), onOpen)}
          ${this._status(resolved)}
        </div>
        ${hero === "chips" ? this._heroBody(resolved, "chips") : nothing}
        ${kebabButton(() => this._toggleMenu(), this._menuOpen)}
        ${this._menu(resolved)}
      </div>`;
  }

  override render(): unknown {
    const variant = this._variant;
    if (this._config.cluster === undefined || this._config.cluster === "") {
      return html`<ha-card class=${`card ${variant}`}>
        <div class="placeholder">
          Configure the Jetson cluster card: pick a cluster device in the
          editor.
        </div>
      </ha-card>`;
    }
    const resolved = this._resolved();
    if (resolved === null) {
      return html`<ha-card class=${`card ${variant}`}>
        <div class="placeholder">
          Cluster “${truncate(this._config.cluster)}” not found.
        </div>
      </ha-card>`;
    }
    const degraded = resolved.degraded?.state === "on";
    const stateCls = degraded ? "is-offline" : resolved.membersOnline !== undefined ? "is-on" : "";
    const accentStyle =
      this._config.accent === undefined || this._config.accent === ""
        ? nothing
        : `--jolt-accent: ${this._config.accent}`;
    return html`<ha-card
      class=${`card ${variant} ${stateCls}${this._menuOpen ? " menu-open" : ""}`}
      data-variant=${variant}
      data-header=${resolveHeader(this._config)}
      style=${accentStyle === nothing ? "" : accentStyle}
    >
      ${this._head(resolved, variant)}
      ${
        this._heroStyle === "bars" || this._heroStyle === "circles"
          ? this._heroBody(resolved, this._heroStyle)
          : nothing
      }
      ${this._banner(resolved)}
      ${this._panels(resolved)}
    </ha-card>`;
  }
}

customElements.define(CLUSTER_CARD_TAG, JoltClusterCard);

/**
 * HACS / lovelace auto-offer registration.
 *
 * The descriptor `type` is the BARE tag (`jolt-cluster-card`), NOT the
 * `custom:`-prefixed config type: the HA card picker prepends the prefix
 * itself, so a pre-prefixed descriptor double-prefixes and the picker
 * preview dies on `customElements.whenDefined("custom:…")` — permanent
 * spinner + "Custom element not found" (see types.ts). `preview: true`
 * makes the picker mount the live stub-config card.
 */
if (typeof window !== "undefined") {
  const descriptor: CustomCardDescriptor = {
    type: CLUSTER_CARD_TAG,
    name: "Jolt Cluster Card",
    description: "DGX Spark cluster summary for the Jetson integration",
    preview: true,
  };
  window.customCards = window.customCards ?? [];
  if (!window.customCards.some((card) => card.type === descriptor.type)) {
    window.customCards.push(descriptor);
  }
}

declare global {
  interface Window {
    customCards?: CustomCardDescriptor[];
  }
  interface HTMLElementTagNameMap {
    "jolt-cluster-card": JoltClusterCard;
  }
}
