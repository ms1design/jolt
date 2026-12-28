import { expect, test, type Page } from "@playwright/test";
import { haState, haStates, loadStack } from "../helpers/stack";
import {
  CLUSTER_CARD_TAG,
  CLUSTER_CARD_TYPE,
  DEVICE_CARD_TAG,
  DEVICE_CARD_TYPE,
  useDeepWalk,
  type DeepWalkWindow,
} from "../helpers/shadow";

/**
 * UI suite — the "backend truth / frontend truth" split from the
 * research: REST for data assertions, Playwright for rendering.
 *
 * The dashboard under test is the validation surface prepare.py generates:
 * ONE NATIVE-CARD VIEW PER JETSON DEVICE (every registry entity on a native
 * HA card exactly once — domain→card mapping in prepare `_device_cards`)
 * PLUS one extra "Custom cards" view rendering BOTH custom card types with
 * real registry data (device-bound `custom:jolt-device-card` per device;
 * `custom:jolt-cluster-card` gated on a cluster device existing in the
 * registry). The native views stay the exactly-once validation surface;
 * the custom-card suite + picker-preview regression live in card.spec.
 *
 * Data note: in a generic Linux container the agent's SPARK provider serves
 * real host telemetry from /proc (cpu/memory/temperature), and the gpu
 * section is legitimately null (no nvidia-smi) — assertions are
 * presence/structure/binding, never hardcoded stub values.
 */
const stack = loadStack();
const DASHBOARD_PATH = new URL(stack.dashboardUrl).pathname.replace(/^\/+|\/+$/g, "");

/** Mirror of prepare.py `CUSTOM_VIEW_TITLE` (the custom-cards view). */
const CUSTOM_VIEW_TITLE = "Custom cards";

interface EntityRegistryEntry {
  entity_id: string;
  device_id?: string | null;
  platform?: string;
  unique_id?: string;
  /** Integration-disabled entities carry no runtime state. */
  disabled_by?: string | null;
}

interface DeviceRegistryEntry {
  id: string;
  name?: string | null;
  name_by_user?: string | null;
}

interface ViewConfig {
  path?: string;
  title?: string;
  cards?: Array<Record<string, unknown>>;
}

interface Snapshot {
  devices: DeviceRegistryEntry[];
  entities: EntityRegistryEntry[];
  views: ViewConfig[];
}

async function snapshot(page: Page): Promise<Snapshot> {
  // The SPA mounts `home-assistant` (with `.hass`) only after boot+auth;
  // every later probe depends on it.
  await page.waitForFunction(
    () => Boolean(document.querySelector("home-assistant")),
    null,
    { timeout: 30_000 },
  );
  return page.evaluate(async (urlPath: string) => {
    const hass = (document.querySelector("home-assistant") as unknown as {
      hass?: {
        callWS(msg: Record<string, unknown>): Promise<unknown>;
      };
    })?.hass;
    if (!hass) throw new Error("home-assistant shell not mounted");
    const [devices, entities, lovelace] = (await Promise.all([
      hass.callWS({ type: "config/device_registry/list" }),
      hass.callWS({ type: "config/entity_registry/list" }),
      hass.callWS({ type: "lovelace/config", url_path: urlPath }),
    ])) as [
      DeviceRegistryEntry[],
      EntityRegistryEntry[],
      { views?: ViewConfig[] },
    ];
    return { devices, entities, views: lovelace?.views ?? [] };
  }, DASHBOARD_PATH);
}

/** Devices hosting ≥1 jetson-platform registry entity, keyed by id. */
function jetsonDevices(snap: Snapshot): Map<string, EntityRegistryEntry[]> {
  const byDevice = new Map<string, EntityRegistryEntry[]>();
  for (const entity of snap.entities) {
    if ((entity.platform !== "jolt" && entity.platform !== "jetson") ||
        !entity.device_id)
      continue;
    const bucket = byDevice.get(entity.device_id) ?? [];
    bucket.push(entity);
    byDevice.set(entity.device_id, bucket);
  }
  return byDevice;
}

function deviceTitle(snap: Snapshot, deviceId: string): string {
  const device = snap.devices.find((d) => d.id === deviceId);
  return (
    device?.name_by_user ||
    device?.name ||
    deviceId
  );
}

/**
 * Mirror of prepare.py `_is_cluster_entity` (and the frontend `clusterSuffix`
 * resolver): cluster-device entities carry `cluster-<uuid4>-<suffix>`
 * unique ids — the positional check is the shared "cluster exists" truth.
 */
function isClusterEntity(entity: EntityRegistryEntry): boolean {
  const uniqueId = entity.unique_id ?? "";
  if (!uniqueId.startsWith("cluster-")) return false;
  const rest = uniqueId.slice("cluster-".length);
  return rest.length > 36 && rest[36] === "-";
}

/** Mirror of prepare.py `_gauge_worthy` (the card-generation rule). */
function gaugeWorthy(state: { attributes?: Record<string, unknown> } | undefined): boolean {
  const attrs = state?.attributes ?? {};
  const unit = String(attrs["unit_of_measurement"] ?? "");
  return (
    unit === "%" ||
    attrs["device_class"] === "temperature" ||
    unit === "°C" ||
    unit === "°F"
  );
}

/** Every entity id referenced by one view's card configs. */
function viewEntities(view: ViewConfig): string[] {
  const ids: string[] = [];
  for (const card of view.cards ?? []) {
    if (typeof card["entity"] === "string") ids.push(card["entity"]);
    if (Array.isArray(card["entities"])) {
      for (const id of card["entities"] as unknown[]) {
        if (typeof id === "string") ids.push(id);
      }
    }
  }
  return ids;
}

/**
 * The view (and its lovelace tab index) owning one device's cards: among
 * the title matches — the dev fleet duplicates friendly names across
 * same-model hosts — the one whose configured entities are exactly this
 * device's. Tab order mirrors view order, so the index disambiguates the
 * duplicate-tab click.
 */
function viewForDevice(
  snap: Snapshot,
  title: string,
  entities: EntityRegistryEntry[],
): { view?: ViewConfig; index: number } {
  // enabled-only: the generated views carry renderable entities
  const expected = new Set(
    entities.filter((e) => !e.disabled_by).map((e) => e.entity_id),
  );
  const views = snap.views ?? [];
  const matching = views.filter((v) => v.title === title);
  const view = matching.find((v) => {
    const ids = viewEntities(v as ViewConfig);
    return ids.length === expected.size && ids.every((id) => expected.has(id));
  });
  const resolved = view ?? matching[0];
  // nth() indexes within the name-matched locator subset — the position
  // among the title-sharing views, not the global view index.
  return { view: resolved, index: Math.max(matching.indexOf(resolved), 0) };
}

interface ProbeCard {
  /** Inner card element tag, e.g. `hui-gauge-card`. */
  inner: string;
  /** Card config as seen by the rendered wrapper (the lovelace truth). */
  config: Record<string, unknown>;
}

interface ViewProbe {
  cards: ProbeCard[];
  errorCards: number;
}

/**
 * Walk every shadow root and collect the rendered lovelace cards: the
 * `hui-card` wrapper carries `.config`; the inner element carries the tag.
 * Uses the shared shadow walker (pinned on the page by `useDeepWalk`).
 */
function probeRenderedView(page: Page): Promise<ViewProbe> {
  return page.evaluate(() => {
    const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
    if (!deepWalk) throw new Error("shadow walker not installed");
    const wrappers: Map<Element, Record<string, unknown>> = new Map();
    const innerByWrapper = new Map<Element, string[]>();
    let errorCards = 0;
    deepWalk(document, (el) => {
      const tag = el.tagName.toLowerCase();
      if (tag === "hui-card") {
        wrappers.set(el, ((el as unknown as { config?: Record<string, unknown> }).config ??
          {}) as Record<string, unknown>);
      } else if (tag === "hui-error-card") {
        // HA 2026.12 hydrates gauge cards with an empty-message
        // severity="warning" hui-error-card on tab navigation (clear on
        // direct load; the gauges render). Only hard errors gate the view.
        const severity = el.getAttribute("severity");
        if (severity !== "warning") errorCards++;
      } else if (tag.startsWith("hui-") && tag.endsWith("-card")) {
        const wrapper = (el as unknown as { closest(sel: string): Element | null }).closest(
          "hui-card",
        );
        if (wrapper) {
          const list = innerByWrapper.get(wrapper) ?? [];
          list.push(tag);
          innerByWrapper.set(wrapper, list);
        }
      }
    });
    const cards: ProbeCard[] = [];
    for (const [wrapper, config] of wrappers) {
      const inners = innerByWrapper.get(wrapper) ?? [];
      cards.push({
        inner: inners[0] ?? "none",
        config,
      });
    }
    return { cards, errorCards };
  });
}

const INNER_TAG_BY_TYPE: Record<string, string> = {
  gauge: "hui-gauge-card",
  entities: "hui-entities-card",
  tile: "hui-tile-card",
};

test.describe("jetson dev stack", () => {
  test("integration entry exists and is loaded", async () => {
    // Unfiltered list + client-side domain filter: immune to the
    // jetson->jolt rename and honest about the dev fleet (the stack
    // provisions one entry per simulated host — >=1, every one loaded).
    const res = await fetch(`${stack.hassUrl}/api/config/config_entries/entry`, {
      headers: { Authorization: `Bearer ${stack.llat}` },
    });
    expect(res.ok).toBeTruthy();
    const all = (await res.json()) as Array<{
      entry_id: string;
      domain: string;
      state: string;
      title: string;
    }>;
    const entries = all.filter((entry) => ["jolt", "jetson"].includes(entry.domain));
    expect(
      entries.length,
      "the integration has at least one config entry",
    ).toBeGreaterThanOrEqual(1);
    for (const entry of entries) {
      expect(entry.state, `${entry.title} loaded`).toBe("loaded");
    }
  });

  test("jetson sensors are present with live agent values", async () => {
    const states = await haStates(stack);
    const byEntity = new Map(states.map((s) => [s.entity_id, s]));
    // The resolved roles come from the entity registry via prepare.py.
    expect(stack.entityIds.cpu, "prepare resolved a cpu entity").toBeTruthy();
    const cpu = byEntity.get(stack.entityIds.cpu);
    expect(cpu, "cpu entity has a state").toBeTruthy();
    expect(
      Number.isFinite(Number(cpu?.state)),
      "cpu state is numeric",
    ).toBeTruthy();
    // The connectivity signal is on while the agent serves.
    const connected = byEntity.get(stack.entityIds.agentConnected);
    expect(connected?.state).toBe("on");
    // Telemetry family from the agent's snapshot must have landed.
    const suffixes = ["_cpu_utilization", "_memory_used", "_temperature_"];
    for (const suffix of suffixes) {
      expect(
        states.some((s) => s.entity_id.includes(suffix)),
        `entity *${suffix}* missing`,
      ).toBeTruthy();
    }
  });

  test("update entity is visible", async () => {
    expect(
      stack.entityIds.update,
      "prepare resolved the update entity",
    ).toBeTruthy();
    const update = await haState(stack, stack.entityIds.update);
    expect(update.entity_id.startsWith("update.")).toBeTruthy();
    // installed_version tracks the live agent identity; "unknown" before the
    // first manifest poll is fine — the entity must simply exist.
    expect(update.state).toBeTruthy();
  });

  test("dashboard exposes the card resource and one view per jetson device", async ({
    page,
  }) => {
    // The custom-card bundle stays a registered, servable resource
    // (production parity) even though this dashboard is native-card-only.
    const moduleRes = page.waitForResponse(
      (r) => r.url().includes(stack.cardResourceUrl) && r.status() === 200,
      { timeout: 30_000 },
    );
    await page.goto(stack.dashboardUrl);
    await moduleRes;

    const snap = await snapshot(page);
    const devices = jetsonDevices(snap);
    expect(devices.size, "at least the jetson device").toBeGreaterThanOrEqual(1);

    // Exactly one view per jetson device, titled with the device name —
    // cluster/secondary devices included by the same registry rule — plus
    // the single "Custom cards" view (the custom-card surface); nothing
    // else.
    const expectedTitles = [
      ...[...devices.keys()].map((id) => deviceTitle(snap, id)),
      CUSTOM_VIEW_TITLE,
    ].sort();
    const viewTitles = (snap.views ?? []).map((v) => v.title ?? "").sort();
    expect(viewTitles, "device views + custom-cards view, none extra").toEqual(
      expectedTitles,
    );
    // Slug-safe unique paths.
    const paths = (snap.views ?? []).map((v) => v.path ?? "");
    expect(paths.every((p) => /^[a-z0-9-]+$/.test(p))).toBe(true);
    expect(new Set(paths).size, "paths unique").toBe(paths.length);
  });

  test("every registry entity renders exactly once on its device view", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => consoleErrors.push(`pageerror: ${error}`));

    // the rendered-view probe walks shadow roots (shared walker)
    await useDeepWalk(page);
    await page.goto(stack.dashboardUrl);
    const snap = await snapshot(page);
    const devices = jetsonDevices(snap);

    for (const [deviceId, entities] of devices) {
      const title = deviceTitle(snap, deviceId);
      const { view, index } = viewForDevice(snap, title, entities);
      expect(view, `view exists for ${title}`).toBeTruthy();

      // Coverage + exactly-once + no foreign entities, from the STORED
      // config. Integration-disabled entities (`disabled_by`) have no
      // runtime state — the card config skips them and lovelace renders
      // them as "Entity not found" — so the enabled set is the contract.
      const enabled = entities.filter((e) => !e.disabled_by);
      const expected = enabled.map((e) => e.entity_id).sort();
      const configured = viewEntities(view as ViewConfig).sort();
      expect(configured, `config coverage for ${title}`).toEqual(expected);

      // Render proof: navigate to the view, expect exactly the configured
      // cards, correct inner element per type, zero error cards.
      if ((snap.views ?? []).length > 1) {
        await page
          .getByRole("tab", { name: title })
          .nth(index)
          .click();
      }
      await expect(page.locator("hui-card")).toHaveCount(
        (view?.cards ?? []).length,
        { timeout: 15_000 },
      );

      // The render settles asynchronously (transient "Configuration
      // warning" placeholders clear once the conditional cards hydrate) —
      // poll the zero-error gate, then take the settled probe.
      let probe: Awaited<ReturnType<typeof probeRenderedView>> | undefined;
      await expect(async () => {
        probe = await probeRenderedView(page);
        expect(probe.errorCards, `zero hui-error-card on "${title}"`).toBe(0);
      }).toPass({ timeout: 15_000 });
      probe = probe as Exclude<typeof probe, undefined>;
      expect(probe.cards.length).toBe((view?.cards ?? []).length);

      const configuredEntities = new Set(expected);
      const renderedEntities: string[] = [];
      for (const card of probe.cards) {
        const type = String(card.config["type"] ?? "");
        expect(
          INNER_TAG_BY_TYPE[type],
          `inner element for ${type} cards`,
        ).toBe(card.inner);
        if (typeof card.config["entity"] === "string") {
          renderedEntities.push(card.config["entity"]);
        }
        if (Array.isArray(card.config["entities"])) {
          for (const id of card.config["entities"] as unknown[]) {
            if (typeof id === "string") renderedEntities.push(id);
          }
        }
      }
      renderedEntities.sort();
      expect(renderedEntities, `DOM coverage for ${title}`).toEqual(
        [...configuredEntities].sort(),
      );
    }
    expect(
      consoleErrors,
      `console clean across all views (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("custom cards view renders the custom cards with real registry data", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => consoleErrors.push(`pageerror: ${error}`));

    await page.goto(stack.dashboardUrl);
    const snap = await snapshot(page);
    const devices = jetsonDevices(snap);
    expect(devices.size, "at least the jetson device").toBeGreaterThanOrEqual(1);

    const customView = (snap.views ?? []).find(
      (v) => v.title === CUSTOM_VIEW_TITLE,
    );
    expect(customView, "the custom-cards view exists").toBeTruthy();

    // Cluster gating (prepare-side truth): cluster devices host
    // `cluster-<uuid>-…` entities; the cluster card exists iff they do.
    const clusterDeviceIds = new Set(
      snap.entities
        .filter(
          (e) =>
            (e.platform === "jolt" || e.platform === "jetson") &&
              e.device_id &&
              isClusterEntity(e),
        )
        .map((e) => String(e.device_id)),
    );

    // Stored config: one device card per jetson device (bound via
    // `device:`) + one cluster card per cluster device — nothing else.
    const configured = customView?.cards ?? [];
    const deviceCards = configured.filter(
      (c) => c["type"] === DEVICE_CARD_TYPE,
    );
    const clusterCards = configured.filter(
      (c) => c["type"] === CLUSTER_CARD_TYPE,
    );
    expect(deviceCards).toHaveLength(devices.size);
    expect(clusterCards).toHaveLength(clusterDeviceIds.size);
    for (const card of deviceCards) {
      expect(
        devices.has(String(card["device"])),
        "device card bound to a registry device",
      ).toBe(true);
    }
    for (const card of clusterCards) {
      expect(clusterDeviceIds.has(String(card["cluster"]))).toBe(true);
    }

    // Render proof: navigate to the view — the custom elements mount (the
    // lovelace wrapper resolved them from the registered resource; a
    // missing element would surface as hui-error-card), bind the live
    // hass, and show their device titles.
    if ((snap.views ?? []).length > 1) {
      await page.getByRole("tab", { name: CUSTOM_VIEW_TITLE }).click();
    }
    await expect(page.locator(DEVICE_CARD_TAG)).toHaveCount(
      devices.size,
      { timeout: 15_000 },
    );
    await expect(page.locator("hui-error-card")).toHaveCount(0);
    if (clusterDeviceIds.size > 0) {
      await expect(page.locator(CLUSTER_CARD_TAG)).toHaveCount(
        clusterDeviceIds.size,
      );
    } else {
      await expect(page.locator(CLUSTER_CARD_TAG)).toHaveCount(0);
    }

    // Real registry data: each device card's hero shows its device title
    // (the bound device resolved from the registry, not the placeholder).
    const renderedTitles = await page
      .locator("jolt-device-card")
      .evaluateAll((els) =>
        els.map(
          (el) =>
            el.shadowRoot?.querySelector(".name")?.textContent?.trim() ?? "",
        ),
      );
    const expectedTitles = [...devices.keys()]
      .map((id) => deviceTitle(snap, id))
      .sort();
    expect([...renderedTitles].sort()).toEqual(expectedTitles);

    expect(
      consoleErrors.filter((error) =>
        /Custom element (not found|doesn't exist)/i.test(error),
      ),
      `no custom-element resolution errors (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("device gauges bind the percent/temperature sensors", async ({
    page,
  }) => {
    const states = await haStates(stack);
    const byEntity = new Map(states.map((s) => [s.entity_id, s]));

    await page.goto(stack.dashboardUrl);
    const snap = await snapshot(page);
    const devices = jetsonDevices(snap);

    for (const [deviceId, entities] of devices) {
      const title = deviceTitle(snap, deviceId);
      const { view, index } = viewForDevice(snap, title, entities);
      const gaugeEntities = entities
        .filter(
          (e) =>
            e.entity_id.startsWith("sensor.") &&
            gaugeWorthy(byEntity.get(e.entity_id)),
        )
        .map((e) => e.entity_id)
        .sort();
      const configuredGauges = (view?.cards ?? [])
        .filter((c) => c["type"] === "gauge")
        .map((c) => c["entity"] as string)
        .sort();
      // The generation rule (unit %/temperature → gauge) held at prepare time.
      expect(configuredGauges, `gauge set on "${title}"`).toEqual(gaugeEntities);
      if (configuredGauges.length === 0) continue;

      if ((snap.views ?? []).length > 1) {
        await page
          .getByRole("tab", { name: title })
          .nth(index)
          .click();
      }
      await expect(page.locator("hui-gauge-card")).toHaveCount(
        configuredGauges.length,
        { timeout: 15_000 },
      );

      for (const entity of configuredGauges) {
        const state = byEntity.get(entity);
        expect(state, `state for ${entity}`).toBeTruthy();
        const rawState = String(state?.state ?? "");
        // An unavailable entity's gauge renders the HA 2026.12 warning
        // placeholder — no name/value nodes to assert. The binding proof
        // below needs a numeric state; availability is the live agent's
        // concern, covered by the connectivity assertions upstream.
        if (!Number.isFinite(Number(rawState))) continue;
        const friendly = String(
          state?.attributes["friendly_name"] ?? entity,
        );
        // Playwright locators pierce open shadow roots; the gauge card shows
        // the entity name, and its value node renders a number.
        const card = page.locator("hui-gauge-card", { hasText: friendly });
        await expect(card, `gauge visible for ${entity}`).toBeVisible();
        const valueText = await card.evaluate(
          (el) =>
            (
              (
                el as unknown as {
                  shadowRoot?: ShadowRoot | null;
                }
              ).shadowRoot?.querySelector("ha-gauge") as unknown as {
                shadowRoot?: { textContent?: string } | null;
              }
            )?.shadowRoot?.textContent,
        );
        expect(
          valueText ?? "",
          `gauge renders a numeric value for ${entity}`,
        ).toMatch(/\d/);
      }
    }
  });
});
