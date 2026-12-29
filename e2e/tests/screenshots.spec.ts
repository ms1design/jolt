/**
 * Documentation screenshot generator — the studio session behind
 * `scripts/screenshots.sh`.
 *
 * One test, one page, two theme passes (light + dark). Per pass:
 *
 *  1. boot the SPA, resolve the live fleet from the registry (hero device,
 *     second device, cluster + members) — the same via-link logic the
 *     editors use, so the shots always match what users see;
 *  2. card stage: mount `jolt-device-card` / `jolt-cluster-card` variants
 *     (every hero style × bare / collapsed sections / expanded charts or
 *     panels, section isolation, degraded banner, gallery composite) into
 *     a padded stage inside `home-assistant`'s shadow root and
 *     element-screenshot them — the palette inherits from the live theme,
 *     so `emulateMedia` picks the variant;
 *  3. editor stage: both visual editors, closed and with the identity
 *     image-picker dropdown open (viewport clip — the dropdown renders in
 *     an overlay above the holder);
 *  4. UI chrome: the device page, the entry Options dialog and the
 *     config-flow dialog, framed as real HA screenshots.
 *
 * Everything lands in `docs/assets/screens/` as `<shot>-<light|dark>@2x.png`.
 * The set is data — add a shot by adding a manifest entry, never by
 * copying the loop. Stale PNGs not in the manifest are removed after a
 * successful run and every manifest entry is required to exist.
 *
 * Preflight: the served card bundle must match `frontend/dist` and the
 * stack manifest's cache-busting URL — stale bundles or stale resource
 * versions fail fast instead of silently shooting an old card.
 */
import { createHash } from "node:crypto";
import {
  mkdirSync,
  readFileSync,
  readdirSync,
  statSync,
  unlinkSync,
  existsSync,
} from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import { loadStack, type StackInfo } from "../helpers/stack";
import { useDeepWalk } from "../helpers/shadow";

const OUT_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "..",
  "..",
  "docs",
  "assets",
  "screens",
);

test.setTimeout(1_800_000);

// ══ the shot manifest ═════════════════════════════════════════════════
// Card configs use the canonical keys (docs/cards-configuration.md). The
// gallery is the only composite. `degraded` patches a member's
// agent_connected binary sensor off to light the banner up.

interface CardShot {
  name: string;
  kind: "device" | "cluster" | "gallery";
  config?: Record<string, unknown>;
  degraded?: boolean;
  /** which fleet device the card binds (hero by default) */
  device?: "hero" | "second" | "spark";
  /** sections to force-open for the shot (charts live inside) */
  expand?: string[];
  /** post-mount interaction captured in the shot (chart tooltip) */
  interact?: "tooltip";
}

/* ── Full catalog manifest (kept for future screenshot catalog runs) ──
const HERO_STYLES = ["chips", "circles", "bars", "none"] as const;
const CHART_SECTIONS = [
  "temperature",
  "clocks",
  "power",
  "engines",
  "fan",
  "inference",
  "costs",
] as const;
const CLUSTER_PANEL_KEYS = [
  "members",
  "power",
  "clocks",
  "temperature",
  "fan",
  "inference",
  "diagnostics",
] as const;

const ALL_CHARTS: Record<string, true> = Object.fromEntries(
  CHART_SECTIONS.map((section) => [section, true]),
);

const CHARTED_SECS = new Set<string>(CHART_SECTIONS);
const ISOLATION_SECTIONS = [
  "temperature",
  "clocks",
  "power",
  "engines",
  "fan",
  "inference",
  "costs",
  "network",
  "diagnostics",
];
const isolationEntries: CardShot[] = ISOLATION_SECTIONS.map((s) => ({
  name: `device-orin-${s}`,
  kind: "device" as const,
  device: "second" as const,
  config: {
    stats: "circles",
    header: "left",
    ...(CHARTED_SECS.has(s)
      ? { charts: { [s]: true } as Record<string, unknown> }
      : {}),
  },
  expand: [s],
}));

const deviceHeroEntries: CardShot[] = HERO_STYLES.flatMap((style) => [
  { name: `device-hero-${style}`, kind: "device" as const, config: { stats: style } },
  {
    name: `device-hero-only-${style}`,
    kind: "device" as const,
    config: { stats: style, sections: [] },
  },
  {
    name: `device-charts-${style}`,
    kind: "device" as const,
    config: { stats: style, charts: ALL_CHARTS },
    expand: [...CHART_SECTIONS],
  },
]);

const clusterHeroEntries: CardShot[] = HERO_STYLES.flatMap((style) => [
  { name: `cluster-hero-${style}`, kind: "cluster" as const, config: { stats: style } },
  {
    name: `cluster-hero-only-${style}`,
    kind: "cluster" as const,
    config: { stats: style, sections: [] },
  },
  {
    name: `cluster-panels-${style}`,
    kind: "cluster" as const,
    config: { stats: style },
    expand: [...CLUSTER_PANEL_KEYS],
  },
]);

const clusterSectionEntries: CardShot[] = CLUSTER_PANEL_KEYS.map((section) => ({
  name: `cluster-section-${section}`,
  kind: "cluster" as const,
  config: { stats: "chips" },
  expand: [section],
}));
*/
const CLUSTER_PANEL_KEYS = [
  "members",
  "power",
  "clocks",
  "temperature",
  "fan",
  "inference",
  "diagnostics",
] as const;

const CARD_SHOTS: CardShot[] = [
  // Docs-only set (README.md + docs/*.md). Catalog-only shots are kept
  // commented below for future catalog runs.
  // ...deviceHeroEntries,
  // {
  //   name: "device-focus-power",
  //   kind: "device",
  //   config: { stats: "chips", sections: ["power"], charts: { power: true } },
  //   expand: ["power"],
  // },
  // {
  //   name: "device-focus-inference",
  //   kind: "device",
  //   config: {
  //     stats: "chips",
  //     sections: ["inference", "costs"],
  //     charts: { inference: true, costs: true },
  //   },
  //   expand: ["inference", "costs"],
  // },
  // {
  //   name: "device-chart-tooltip",
  //   kind: "device",
  //   config: { stats: "chips", sections: ["temperature"], charts: { temperature: true } },
  //   expand: ["temperature"],
  //   interact: "tooltip",
  // },
  // {
  //   name: "device-header-center",
  //   kind: "device",
  //   config: { stats: "circles", header: "center", sections: [] },
  // },
  // ...isolationEntries,
  // docs/README.md: device-orin-power (Power section isolated on the Orin)
  {
    name: "device-orin-power",
    kind: "device",
    device: "second",
    config: { stats: "circles", header: "left", charts: { power: true } },
    expand: ["power"],
  },
  // docs/README.md + docs/token-economics.md: device-spark-costs
  {
    name: "device-spark-costs",
    kind: "device",
    device: "spark",
    config: {
      stats: "circles",
      header: "left",
      sections: ["costs"],
      charts: { costs: true },
    },
    expand: ["costs"],
  },
  // ...clusterHeroEntries,
  // ...clusterSectionEntries,
  // {
  //   name: "cluster-degraded",
  //   kind: "cluster",
  //   config: { stats: "chips" },
  //   degraded: true,
  // },
  // { name: "gallery", kind: "gallery" },
  // {
  //   name: "cluster-header-left",
  //   kind: "cluster",
  //   config: { stats: "circles", sections: [] },
  // },
  // docs/README.md: cluster-panels-circles (all cluster panels expanded)
  {
    name: "cluster-panels-circles",
    kind: "cluster",
    config: { stats: "circles" },
    expand: [...CLUSTER_PANEL_KEYS],
  },
  // docs/cards-configuration.md: bare cluster (none / bars) + centered header
  {
    name: "cluster-hero-only-none",
    kind: "cluster",
    config: { stats: "none", sections: [] },
  },
  {
    name: "cluster-hero-only-bars",
    kind: "cluster",
    config: { stats: "bars", sections: [] },
  },
  {
    name: "cluster-header-center",
    kind: "cluster",
    config: { stats: "circles", header: "center", sections: [] },
  },
];

const OPTIONS_SECTIONS = [
  // "Telemetry",
  // "Controls",
  "Inference services",
  // "Agent updates",
  // "Cluster",
  // "Advanced",
] as const;
const optionsKey = (section: string): string =>
  section.toLowerCase().replace(/[^a-z]+/g, "-").replace(/^-|-$/g, "");
const UI_SHOT_NAMES = [
  "device-page",
  // "options-collapsed",
  ...OPTIONS_SECTIONS.map((section) => `options-${optionsKey(section)}`),
  "flow-config",
  // "controls",
] as const;

interface FleetShape {
  hero: { id: string; name: string };
  second: { id: string; name: string };
  spark: { id: string; name: string };
  cluster: { id: string; name: string };
  memberAgentEntity: string;
}

// ══ the in-page studio ════════════════════════════════════════════════

/** Serialized wholesale into the page — no module-scope references. */
function installStudio(): void {
  const w = window as unknown as { __shot?: unknown };
  if (w.__shot) return;

  const sleep = (ms: number): Promise<void> =>
    new Promise((r) => setTimeout(r, ms));

  const hassOf = (): Record<string, unknown> | undefined =>
    (
      document.querySelector("home-assistant") as unknown as {
        hass?: Record<string, unknown>;
      }
    )?.hass;

  const rootOf = (): ParentNode =>
    (document.querySelector("home-assistant") as HTMLElement)?.shadowRoot ??
    document.body;

  const stage = (): HTMLDivElement => {
    rootOf().querySelector("#shot-editor")?.remove();
    document.body.querySelector("#shot-body")?.remove();
    let holder = rootOf().querySelector<HTMLDivElement>("#shot-stage");
    if (!holder) {
      holder = document.createElement("div");
      holder.id = "shot-stage";
      rootOf().appendChild(holder);
    }
    holder.innerHTML = "";
    return holder;
  };

  const editorStage = (): HTMLDivElement => {
    // a clean canvas: card stages (shadow + body) never ghost behind the
    // editor, and the holder is a square opaque slab — no page bleeds
    rootOf().querySelector("#shot-stage")?.remove();
    document.body.querySelector("#shot-body")?.remove();
    let holder = rootOf().querySelector<HTMLDivElement>("#shot-editor");
    if (!holder) {
      holder = document.createElement("div");
      holder.id = "shot-editor";
      holder.style.cssText =
        "position:fixed;left:40px;top:64px;width:470px;z-index:9999;" +
        "background:var(--card-background-color,#fff);padding:16px;" +
        "box-shadow:0 18px 50px rgb(0 0 0 / 25%);";
      rootOf().appendChild(holder);
    }
    holder.style.paddingBottom = "16px";
    holder.innerHTML = "";
    return holder;
  };

  /** Body-level transparent stage for the isolated card shots: the app
   * is hidden outright (the card needs only its `hass` prop, no Lit
   * context), so with `omitBackground` the PNG carries just the card —
   * rounded corners over true transparency. */
  const bodyStage = (): HTMLDivElement => {
    // never let a previous theme's editor overlay ghost into the shot
    rootOf().querySelector("#shot-editor")?.remove();
    let holder = document.body.querySelector<HTMLDivElement>("#shot-body");
    if (!holder) {
      holder = document.createElement("div");
      holder.id = "shot-body";
      holder.style.cssText =
        "position:fixed;left:0;top:0;z-index:100000;background:transparent;";
      document.body.appendChild(holder);
    }
    holder.innerHTML = "";
    return holder;
  };

  let fleet: {
    hero: { id: string; name: string };
    second: { id: string; name: string };
    spark: { id: string; name: string };
    cluster: { id: string; name: string };
    memberAgentEntity: string;
  } | null = null;

  const studio = {
    /** Drop caches — the next `boot()` re-resolves for the new theme. */
    reset(): void {
      fleet = null;
    },

    /** Wait for the SPA + populated states; resolve the fleet once. */
    async boot(): Promise<void> {
      for (let i = 0; i < 200; i++) {
        const states = hassOf()?.states as Record<string, unknown> | undefined;
        if (states && Object.keys(states).length > 5) break;
        await sleep(100);
      }
      const hass = hassOf() as {
        callWS: (m: Record<string, unknown>) => Promise<unknown>;
      };
      if (!hass?.callWS) throw new Error("hass never populated");
      if (fleet) return;

      const [devices, entities] = (await Promise.all([
        hass.callWS({ type: "config/device_registry/list" }),
        hass.callWS({ type: "config/entity_registry/list" }),
      ])) as [
        Array<Record<string, unknown> & { id: string }>,
        Array<{ entity_id: string; device_id?: string; platform?: string }>,
      ];
      const nameOf = (d: Record<string, unknown>): string =>
        (d.name_by_user as string) || (d.name as string) || String(d.id);
      const joltIds = new Set(
        entities
          .filter(
            (e) =>
              (e.platform === "jolt" || e.platform === "jetson") && e.device_id,
          )
          .map((e) => e.device_id as string),
      );
      const joltDevices = devices.filter((d) => joltIds.has(d.id));
      // via-links: members point at the cluster hub (the editors' rule).
      const viaCount = new Map<string, number>();
      for (const d of joltDevices) {
        const via = d.via_device_id as string | undefined;
        if (via && joltIds.has(via) && via !== d.id)
          viaCount.set(via, (viaCount.get(via) ?? 0) + 1);
      }
      let clusterId: string | null = null;
      let best = 0;
      for (const [id, n] of viaCount) {
        if (n > best) {
          best = n;
          clusterId = id;
        }
      }
      const members = joltDevices.filter(
        (d) => (d.via_device_id as string | undefined) === clusterId,
      );
      const singles = joltDevices.filter(
        (d) => d.id !== clusterId && !members.includes(d),
      );
      const pick = (re: RegExp): Record<string, unknown> | undefined =>
        singles.find(
          (d) =>
            re.test(String(d.model ?? "")) || re.test(nameOf(d)),
        );
      const hero = pick(/thor/i) ?? singles[0];
      // the section-isolation board: the AGX Orin Alpha by name, with
      // graceful fallbacks for pre-rename fleets
      const secondCand =
        pick(/alpha/i) ?? pick(/agx orin/i) ?? pick(/orin/i);
      const second =
        secondCand && secondCand.id !== hero?.id
          ? secondCand
          : (singles.find((d) => d.id !== hero?.id) ?? hero);
      // DGX Spark member for the Spark-specific isolation shot — prefer the
      // member carrying an inference server (its costs panel has live rows and
      // a chart), falling back to any Spark-labelled device.
      const sparkCand =
        members.find((d) =>
          entities.some(
            (e) =>
              e.device_id === d.id &&
              typeof e.entity_id === "string" &&
              e.entity_id.includes("_llm_"),
          ),
        ) ??
        members.find(
          (d) =>
            /spark/i.test(String(d.model ?? "")) || /spark/i.test(nameOf(d)),
        ) ??
        pick(/spark/i);
      const spark = sparkCand ?? hero;
      const degradedSensor = entities.find(
        (e) =>
          e.device_id === clusterId &&
          e.entity_id.endsWith("_degraded"),
      );
      fleet = {
        hero: { id: String(hero?.id), name: nameOf(hero ?? {}) },
        second: { id: String(second?.id), name: nameOf(second ?? {}) },
        spark: { id: String(spark?.id), name: nameOf(spark ?? {}) },
        cluster: {
          id: String(clusterId ?? hero?.id),
          name: clusterId
            ? nameOf(joltDevices.find((d) => d.id === clusterId) ?? {})
            : nameOf(hero ?? {}),
        },
        // the cluster's own availability truth (ha-data: `degraded` sensor)
        memberAgentEntity: degradedSensor?.entity_id ?? "",
      };
    },

    fleet(): typeof fleet {
      return fleet;
    },

    /** Hide / restore the whole app (body-stage shots paint alone). */
    async chrome(visible: boolean): Promise<void> {
      const ha = document.querySelector("home-assistant") as HTMLElement;
      if (ha) ha.style.visibility = visible ? "" : "hidden";
      // every shell that could paint behind the card — the png corners
      // must be alpha-0, not theme grey
      for (const el of [document.documentElement, document.body]) {
        el.style.background = visible ? "" : "transparent";
      }
      if (!visible) await sleep(120);
    },

    /** Options-flow sections: `null` collapses everything, a heading
     * expands exactly that panel (`ha-expansion-panel[heading]` under
     * dialog-data-entry-flow). */
    async optionsSection(open: string | null): Promise<number> {
      const panels: Array<HTMLElement & { open?: boolean }> = [];
      const walk = (root: ParentNode): void => {
        for (const el of Array.from(root.querySelectorAll("*"))) {
          if (el.tagName === "HA-EXPANSION-PANEL")
            panels.push(el as HTMLElement & Record<string, unknown>);
          const sr = (el as HTMLElement).shadowRoot;
          if (sr) walk(sr);
        }
      };
      const dlg = document.querySelector("home-assistant")?.shadowRoot?.querySelector(
        "dialog-data-entry-flow",
      );
      if (!dlg) return 0;
      walk(dlg);
      // the flow form lives in the dialog's own shadow root — the walk
      // above only descends into children's shadows
      if (dlg.shadowRoot) walk(dlg.shadowRoot);
      for (const p of panels) {
        const heading = (
          p.querySelector<HTMLElement>("[slot=header]")?.textContent ?? ""
        ).trim();
        // 2026 panel = Web-Awesome wrapper: state is the `expanded` prop
        const want = open === null ? false : heading === open;
        if ("expanded" in p) (p as { expanded?: boolean }).expanded = want;
        else if (want) p.setAttribute("expanded", "");
        else p.removeAttribute("expanded");
      }
      await sleep(700);
      return panels.length;
    },

    /** Panel-collapse prefs (`jolt-card:<device>:<section> = open`) —
     * set before the mount, wiped after the shot. */
    setPanelPrefs(keys: string[]): void {
      for (const k of keys) {
        try {
          localStorage.setItem(k, "open");
        } catch {
          /* storage unavailable — sections stay collapsed */
        }
      }
    },

    clearPanelPrefs(keys: string[]): void {
      for (const k of keys) {
        try {
          localStorage.removeItem(k);
        } catch {
          /* ignore */
        }
      }
    },

    /** Mount card(s) for one shot; waits for paint + fonts. */
    async mountCardShot(input: {
      kind: string;
      device?: string;
      config?: Record<string, unknown>;
      degraded?: boolean;
      cardUrl: string;
      stageCss: string;
    }): Promise<void> {
      const holder = input.kind === "gallery" ? stage() : bodyStage();
      if (input.kind === "gallery") {
        holder.setAttribute("style", input.stageCss);
        holder.style.gridTemplateColumns = "560px 560px";
        // two 560px columns + gutter + padding — never clip the right
        // column to a fixed stage width
        holder.style.width = "fit-content";
      } else {
        holder.style.width = "560px";
      }
      await import(new URL(input.cardUrl, location.href).href);

      const mount = async (
        tag: string,
        config: Record<string, unknown>,
        patchEntity?: string,
      ): Promise<HTMLElement> => {
        const el = document.createElement(tag) as HTMLElement & {
          setConfig: (c: Record<string, unknown>) => void;
          hass: unknown;
          updateComplete?: Promise<unknown>;
        };
        let cardHass: unknown = hassOf();
        if (patchEntity) {
          const live = hassOf() as {
            states: Record<
              string,
              { state: string; attributes: Record<string, unknown> }
            >;
          };
          const st = live.states?.[patchEntity];
          if (st)
            cardHass = {
              ...live,
              states: {
                ...live.states,
                [patchEntity]: {
                  ...st,
                  state: "on",
                  attributes: { ...st.attributes },
                },
              },
            };
        }
        el.setConfig(config);
        el.hass = cardHass;
        holder.appendChild(el);
        for (let i = 0; i < 100; i++) {
          await el.updateComplete?.catch(() => undefined);
          if (el.shadowRoot?.querySelector("ha-card")) break;
          await sleep(50);
        }
        return el;
      };

      // the shot's device: hero by default, `second` for the Orin roster,
      // `spark` for the DGX Spark costs-only shot
      const deviceId =
        input.device === "second"
          ? fleet!.second.id
          : input.device === "spark"
            ? fleet!.spark.id
            : fleet!.hero.id;
      const device = (over: Record<string, unknown>, id: string = deviceId) =>
        mount(`jolt-device-card`, { type: "custom:jolt-device-card", device: id, ...over });
      const cluster = (over: Record<string, unknown>) =>
        mount(`jolt-cluster-card`, {
          type: "custom:jolt-cluster-card",
          cluster: fleet!.cluster.id,
          ...over,
        }, input.degraded ? fleet!.memberAgentEntity || undefined : undefined);

      if (input.kind === "gallery") {
        await device({ stats: "chips" }, fleet!.hero.id);
        await cluster({ stats: "chips" });
        await device({ stats: "circles" }, fleet!.second.id);
        await device({ stats: "bars" }, fleet!.hero.id);
      } else if (input.kind === "cluster") {
        await cluster(input.config ?? {});
      } else {
        await device(input.config ?? {});
      }
      try {
        await document.fonts.ready;
      } catch {
        /* font API absent — nothing to wait for */
      }
      // Charts are polled for in `shootCard` (recorder history size and
      // browser parse time vary); this is just the paint settle.
      await sleep(450);
    },

    /** Mount an editor; `open` also pops the identity picker dropdown. */
    async mountEditor(input: { kind: string; open: boolean }): Promise<void> {
      const holder = editorStage();
      await import(
        new URL(
          (window as unknown as { __shotCardUrl: string }).__shotCardUrl,
          location.href,
        ).href
      );
      const editor = document.createElement(
        input.kind === "device"
          ? `jolt-device-card-editor`
          : `jolt-cluster-card-editor`,
      ) as HTMLElement & {
        hass: unknown;
        setConfig: (c: Record<string, unknown>) => void;
        updateComplete?: Promise<unknown>;
      };
      editor.hass = hassOf();
      editor.setConfig(
        input.kind === "device"
          ? { type: "custom:jolt-device-card", device: fleet!.hero.id }
          : { type: "custom:jolt-cluster-card", cluster: fleet!.cluster.id },
      );
      holder.appendChild(editor);
      for (let i = 0; i < 60; i++) {
        await editor.updateComplete?.catch(() => undefined);
        if (editor.shadowRoot?.querySelector("ha-form, ha-generic-picker")) break;
        await sleep(100);
      }
      await sleep(600);
      if (input.open) {
        const picker = editor.shadowRoot?.querySelector(`ha-generic-picker`);
        const field = picker?.shadowRoot?.querySelector(`ha-picker-field`);
        const btn = (field?.shadowRoot?.querySelector(
          `button`,
        ) ?? picker) as HTMLElement | undefined;
        btn?.dispatchEvent(
          new MouseEvent(`click`, { bubbles: true, composed: true }),
        );
        await sleep(900);
        // swallow the dropdown: grow the holder's padding so the overlay
        // list paints on OUR canvas, never on the page behind
        let maxBottom = 0;
        const walk = (root: ParentNode): void => {
          for (const el of Array.from(root.querySelectorAll("*"))) {
            if (el.tagName === "HA-COMBO-BOX-ITEM") {
              const r = el.getBoundingClientRect();
              if (r.height > 0) maxBottom = Math.max(maxBottom, r.bottom);
            }
            const sr = (el as HTMLElement).shadowRoot;
            if (sr) walk(sr);
          }
        };
        walk(editor.shadowRoot ?? document);
        walk(document);
        const holderRect = holder.getBoundingClientRect();
        const need = maxBottom - holderRect.bottom + 24;
        if (need > 0) holder.style.paddingBottom = `${16 + Math.ceil(need)}px`;
        await sleep(150);
      }
    },
  };
  w.__shot = studio;
}

// ══ the session ═══════════════════════════════════════════════════════

function studioOf(page: Page) {
  return {
    call<T>(fn: string, arg?: unknown): Promise<T> {
      return page.evaluate((payload) => {
        const s = (window as unknown as {
          __shot?: Record<string, (...a: unknown[]) => unknown>;
        }).__shot;
        if (!s) throw new Error(`studio not installed (fn=${payload.fn})`);
        return s[payload.fn]?.(payload.arg) as T;
      }, { fn, arg }) as Promise<T>;
    },
  };
}

async function bootStudio(page: Page, theme: "light" | "dark", stack: StackInfo) {
  await page.emulateMedia({ colorScheme: theme });
  try {
    await page.goto(`${stack.hassUrl}/jetson-e2e`);
  } catch {
    await page.waitForTimeout(500);
    await page.goto(`${stack.hassUrl}/jetson-e2e`);
  }
  await page.waitForFunction(
    () => Boolean(document.querySelector("home-assistant")),
    null,
    { timeout: 30_000 },
  );
  await useDeepWalk(page);
  await page.evaluate(installStudio);
  await page.evaluate((url: string) => {
    (window as unknown as { __shotCardUrl: string }).__shotCardUrl = url;
  }, stack.cardResourceUrl);
  await studioOf(page).call("boot");
  return studioOf(page).call<FleetShape>("fleet") as Promise<FleetShape>;
}

function configuredChartSections(config?: Record<string, unknown>): string[] {
  const charts = config?.charts;
  if (charts === null || typeof charts !== "object") return [];
  return Object.entries(charts as Record<string, unknown>)
    .filter(([, value]) => {
      if (value === false || value === null || value === undefined) return false;
      if (typeof value === "object" && !Array.isArray(value)) {
        return (value as { enabled?: unknown }).enabled !== false;
      }
      return true;
    })
    .map(([section]) => section);
}

/** Poll until every configured section chart has settled into a rendered
 * sparkline line or the honest `no history` state (fail loudly if the
 * chart never resolves at all). */
async function waitForCharts(
  page: Page,
  shot: CardShot,
  chartSections: string[],
): Promise<void> {
  if (shot.kind === "gallery" || chartSections.length === 0) return;
  const tag =
    shot.kind === "cluster" ? `jolt-cluster-card` : `jolt-device-card`;
  for (const section of chartSections) {
    // A section whose entities are absent (e.g. opt-in engine/codec detail
    // rows disabled by default) renders no panel at all — skip its chart
    // instead of failing the whole studio run.
    const panel = page.locator(
      `#shot-body ${tag} [data-panel="${section}"]`,
    );
    if ((await panel.count()) === 0) {
      console.log(
        `[screenshots] ${shot.name}: section ${section} absent (no entities) — chart skipped`,
      );
      continue;
    }
    const chart = page.locator(
      `#shot-body ${tag} .section-chart[data-section-chart="${section}"]`,
    );
    // The panel exists but its chart may legitimately be absent when the
    // default chart entity has no measured state (e.g. an idle inference
    // server); skip the readout check in that case.
    if ((await chart.count()) === 0) {
      console.log(
        `[screenshots] ${shot.name}: chart ${section} absent (no measured entity) — skipped`,
      );
      continue;
    }
    const settled = chart.locator("svg path.chart-line, .chart-empty");
    await expect(
      settled,
      `${shot.name}: chart ${section} settled`,
    ).toHaveCount(1, { timeout: 60_000 });
    const line = await chart.locator("svg path.chart-line").count();
    const empty = await chart.locator(".chart-empty").count();
    if (line !== 1 || empty !== 0) {
      if (line === 0 && empty === 1) {
        console.log(
          `[screenshots] ${shot.name}: chart ${section} rendered "no history" (live fixture has <2 points)`,
        );
      } else {
        throw new Error(
          `${shot.name}: chart ${section} rendered unexpectedly (line=${line}, empty=${empty})`,
        );
      }
    }
  }
  // let Lit paint the SVG paths before the screenshot
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
}

async function shootCard(
  page: Page,
  shot: CardShot,
  theme: "light" | "dark",
  stageCss: string,
  stack: StackInfo,
  fleet: FleetShape,
): Promise<void> {
  const deviceId =
    shot.device === "second"
      ? fleet.second.id
      : shot.device === "spark"
        ? fleet.spark.id
        : fleet.hero.id;
  // collapse prefs hang off the bound scope id (device id for device
  // cards, cluster id for cluster cards — card-base panelScope)
  const scopeId = shot.kind === "cluster" ? fleet.cluster.id : deviceId;
  const panelKeys = (shot.expand ?? []).map(
    (k) => `jolt-card:${scopeId}:${k}`,
  );
  if (panelKeys.length)
    await studioOf(page).call("setPanelPrefs", panelKeys);
  try {
    await studioOf(page).call("mountCardShot", {
      kind: shot.kind,
      device: shot.device ?? "hero",
      config: shot.config ?? {},
      degraded: shot.degraded ?? false,
      cardUrl: stack.cardResourceUrl,
      stageCss,
    });
    await waitForCharts(page, shot, configuredChartSections(shot.config));
    if (shot.interact === "tooltip") {
      const chart = page.locator(
        `#shot-body jolt-device-card .section-chart[data-section-chart="temperature"]`,
      );
      const box = await chart.boundingBox();
      if (!box) throw new Error(`${shot.name}: chart bounding box missing`);
      await page.mouse.move(
        box.x + box.width * 0.6,
        box.y + box.height * 0.5,
      );
      await expect(
        chart.locator(".chart-tooltip"),
        `${shot.name}: chart tooltip visible`,
      ).toBeVisible();
      await expect
        .poll(() => chart.evaluate((el) => el.dataset.chartCursor))
        .not.toBeUndefined();
    }
    if (shot.kind === "gallery") {
      await expect(page.locator("#shot-stage jolt-device-card")).toHaveCount(3);
      await page
        .locator("#shot-stage")
        .screenshot({
          animations: "disabled",
          path: `${OUT_DIR}/${shot.name}-${theme}@2x.png`,
        });
    } else {
      // isolated card: body stage + hidden app + omitted background ⇒ the
      // PNG is the card alone, transparent around the rounded corners
      const tag =
        shot.kind === "cluster" ? `jolt-cluster-card` : `jolt-device-card`;
      await expect(page.locator(`#shot-body ${tag}`)).toHaveCount(1);
      await studioOf(page).call("chrome", false);
      try {
        await page.locator(`#shot-body ${tag}`).screenshot({
          animations: "disabled",
          omitBackground: true,
          path: `${OUT_DIR}/${shot.name}-${theme}@2x.png`,
        });
      } finally {
        await studioOf(page).call("chrome", true);
      }
    }
  } finally {
    if (panelKeys.length)
      await studioOf(page).call("clearPanelPrefs", panelKeys);
  }
}

const EDITOR_SHOTS = [
  { name: "editor-device", kind: "device", open: false },
  { name: "editor-device-picker", kind: "device", open: true },
  { name: "editor-cluster", kind: "cluster", open: false },
  { name: "editor-cluster-picker", kind: "cluster", open: true },
] as const;

async function shootEditors(page: Page, theme: "light" | "dark"): Promise<void> {
  for (const spec of EDITOR_SHOTS) {
    await studioOf(page).call("mountEditor", {
      kind: spec.kind,
      open: spec.open,
    });
    if (spec.open) {
      // the holder grew to swallow the dropdown — element shot, our UI only
      await page
        .locator("#shot-editor")
        .screenshot({
          animations: "disabled",
          path: `${OUT_DIR}/${spec.name}-${theme}@2x.png`,
        });
    } else {
      await page.locator("#shot-editor").screenshot({
        animations: "disabled",
        path: `${OUT_DIR}/${spec.name}-${theme}@2x.png`,
      });
    }
  }
}

/** UI chrome: real pages/dialogs; best-effort guards, never fatal. */
async function shootUI(page: Page, theme: "light" | "dark", fleet: FleetShape): Promise<void> {
  const shot = (name: string): string =>
    `${OUT_DIR}/ui-${name}-${theme}@2x.png`;
  const settle = (ms: number) => page.waitForTimeout(ms);

  // 1 ─ device page (sidebar + header + entities: the honest in-situ shot)
  await page.goto(`/config/devices/device/${fleet.hero.id}`);
  await page.locator("ha-device-page").waitFor({ timeout: 20_000 }).catch(() => undefined);
  await settle(2500);
  await page.screenshot({ path: shot("device-page"), animations: "disabled" });

  // 2 ─ options dialog: all-collapsed, then each section in isolation
  await page.goto("/config/integrations/integration/jolt");
  await settle(3000);
  const configure = page.getByRole("button", { name: /^Configure$/i }).first();
  try {
    await configure.click({ timeout: 20_000 });
    await page
      .locator("dialog-data-entry-flow")
      .waitFor({ timeout: 15_000 })
      .catch(() => undefined);
    await settle(1500);
    // UI navigations created a fresh document - re-pin the studio
    await page.evaluate(installStudio);
    const panels = await studioOf(page).call<number>("optionsSection", null);
    console.log(`[screenshots] options panels=${panels}`);
    if (panels > 0) {
      await settle(400);
      // await page.screenshot({
      //   path: shot("options-collapsed"),
      //   animations: "disabled",
      // });
      for (const name of OPTIONS_SECTIONS) {
        await studioOf(page).call("optionsSection", name);
        await settle(500);
        await page.screenshot({
          path: shot(`options-${optionsKey(name)}`),
          animations: "disabled",
        });
      }
      await studioOf(page).call("optionsSection", null);
      await page.keyboard.press("Escape");
      await settle(500);
      await page.keyboard.press("Escape");
      await settle(600);
    }
  } catch (e) {
    // options dialog never opened — the section shots skip this round;
    // the missing-file assertion at the end fails the run.
    console.warn(`[screenshots] options dialog failed: ${String(e)}`);
  }

  // 3 ─ config flow (Add integration → search → Jolt)
  await page.goto("/config/integrations/dashboard");
  await settle(3000);
  const opened = await page.evaluate(() => {
    const click = (root: ParentNode): boolean => {
      for (const el of Array.from(root.querySelectorAll("*"))) {
        if (
          el.tagName === "HA-BUTTON" &&
          /add integration/i.test((el.textContent ?? "").trim())
        ) {
          const btn = (el as HTMLElement).shadowRoot?.querySelector("button") ??
            (el as HTMLElement);
          btn.dispatchEvent(
            new MouseEvent("click", { bubbles: true, composed: true }),
          );
          return true;
        }
        const sr = (el as HTMLElement).shadowRoot;
        if (sr && click(sr)) return true;
      }
      return false;
    };
    return click(document);
  });
  if (opened) {
    await page
      .locator("dialog-add-integration")
      .waitFor({ timeout: 15_000 })
      .catch(() => undefined);
    await settle(800);
    // scope to the dialog — the dashboard's own search box matches /search/i
    const search = page
      .locator("dialog-add-integration")
      .getByPlaceholder(/search/i)
      .first();
    await search.fill("jolt").catch(() => undefined);
    await settle(1500);
    const row = page
      .locator("dialog-add-integration")
      .getByText("Jolt", { exact: true })
      .first();
    if (await row.isVisible().catch(() => false)) {
      await row.click();
      await page
        .locator("dialog-data-entry-flow")
        .waitFor({ timeout: 15_000 })
        .catch(() => undefined);
      await settle(1500);
      await page.screenshot({ path: shot("flow-config"), animations: "disabled" });
      await page.keyboard.press("Escape");
      await settle(400);
      await page.keyboard.press("Escape");
      await settle(400);
    }
  }

  // 4 ─ controls panel (catalog-only; commented out for the docs-only set):
  // const row = page.getByRole("button", { name: /power/i }).first();
  // await page.goto(`/config/devices/device/${fleet.hero.id}`);
  // await settle(2000);
  // if (await row.isVisible().catch(() => false)) {
  //   await row.click();
  //   await page.locator("ha-dialog").waitFor({ timeout: 15_000 }).catch(() => undefined);
  //   await settle(2500);
  //   await page.screenshot({ path: shot("controls"), animations: "disabled" });
  //   await page.keyboard.press("Escape");
  //   await settle(400);
  // }
}

// ══ the test ══════════════════════════════════════════════════════════
// Stage chrome per theme: padded scene on the secondary background (the
// dashboard canvas color) — the palette inherits from the live theme, the
// drop shadow lifts the cards off it.

const STAGE_CSS = [
  "position:relative;",
  "padding:36px 40px 40px;",
  "border-radius:24px;",
  "background:var(--secondary-background-color, #f2f4f7);",
  "width:1140px;box-sizing:border-box;",
  "display:grid;gap:28px;",
  "box-shadow:0 24px 70px rgb(0 0 0 / 18%);",
].join("");

/** Fail fast if the stack manifest URL, served bundle or local build are
 * out of sync with each other (e.g. a rebuild without prepare). */
async function verifyCardBundle(stack: StackInfo): Promise<void> {
  const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
  const dist = resolve(repoRoot, "frontend", "dist", "jolt-ha-card.js");
  if (!existsSync(dist)) {
    throw new Error(
      "frontend/dist/jolt-ha-card.js missing — run `npm --prefix frontend run build`",
    );
  }
  const pkg = JSON.parse(
    readFileSync(resolve(repoRoot, "frontend", "package.json"), "utf8"),
  ) as { version?: string };
  const distMd5 = createHash("md5").update(readFileSync(dist)).digest("hex");
  const expectedVersion = pkg.version
    ? `${pkg.version}-${distMd5.slice(0, 8)}`
    : distMd5.slice(0, 8);
  const urlVersion = /[?&]v=([^&]+)/.exec(stack.cardResourceUrl)?.[1];
  if (urlVersion !== expectedVersion) {
    throw new Error(
      `card resource version ${urlVersion ?? "(none)"} is stale — the built ` +
        `bundle is ${expectedVersion}; run \`python3 dev/prepare.py\``,
    );
  }
  const res = await fetch(`${stack.hassUrl}${stack.cardResourceUrl}`, {
    headers: { Authorization: `Bearer ${stack.llat}` },
  });
  if (!res.ok) {
    throw new Error(`card resource fetch failed: HTTP ${res.status}`);
  }
  const servedMd5 = createHash("md5")
    .update(Buffer.from(await res.arrayBuffer()))
    .digest("hex");
  if (servedMd5 !== distMd5) {
    throw new Error(
      `served card bundle (${servedMd5}) != built bundle (${distMd5}) — ` +
        `refresh the dev stack / frontend/dist mount`,
    );
  }
}

/** Exact expected PNG set: card manifest + editor + UI shots × 2 themes. */
function expectedShotFiles(): Set<string> {
  const names = new Set<string>([
    ...CARD_SHOTS.map((shot) => shot.name),
    ...EDITOR_SHOTS.map((spec) => spec.name),
  ]);
  for (const name of UI_SHOT_NAMES) names.add(`ui-${name}`);
  const files = new Set<string>();
  for (const name of names) {
    for (const theme of ["light", "dark"] as const) {
      files.add(`${name}-${theme}@2x.png`);
    }
  }
  return files;
}

function sweepScreenshots(expected: Set<string>): void {
  const existing = readdirSync(OUT_DIR).filter((file) =>
    file.endsWith(".png"),
  );
  const extras = existing.filter((file) => !expected.has(file));
  for (const file of extras) unlinkSync(resolve(OUT_DIR, file));
  if (extras.length > 0) {
    console.log(
      `[screenshots] removed ${extras.length} stale PNG(s): ${extras.join(", ")}`,
    );
  }
  const missing = [...expected].filter(
    (file) => !existsSync(resolve(OUT_DIR, file)),
  );
  if (missing.length > 0) {
    throw new Error(`missing screenshots: ${missing.join(", ")}`);
  }
  const empty = [...expected].filter(
    (file) => statSync(resolve(OUT_DIR, file)).size === 0,
  );
  if (empty.length > 0) {
    throw new Error(`empty screenshots: ${empty.join(", ")}`);
  }
}

test("generate the documentation shot set", async ({ page }) => {
  const stack = loadStack();
  await verifyCardBundle(stack);
  mkdirSync(OUT_DIR, { recursive: true });

  for (const theme of ["light", "dark"] as const) {
    if (theme === "dark") await studioOf(page).call("reset").catch(() => undefined);
    const fleet = await bootStudio(page, theme, stack);
    if (!fleet?.hero?.id) throw new Error(`fleet unresolved (${theme})`);

    for (const shot of CARD_SHOTS) {
      await shootCard(page, shot, theme, STAGE_CSS, stack, fleet);
    }
    await shootEditors(page, theme);
    await shootUI(page, theme, fleet);
  }
  sweepScreenshots(expectedShotFiles());
});
