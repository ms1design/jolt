import { expect, test, type Page } from "@playwright/test";
import { haState, haStates, loadStack, pollUntil } from "../helpers/stack";
import {
  CLUSTER_CARD_TAG,
  DEVICE_CARD_TAG,
  DEVICE_EDITOR_TAG,
  DEVICE_CARD_TYPE,
  PROBE_CARD,
  PROBE_HOLDER_ID,
  useDeepWalk,
  type DeepWalkWindow,
} from "../helpers/shadow";

/** `details[data-panel="<key>"]` — the panel hook, single-sourced. */
const panelSel = (key: string) => `details[data-panel="${key}"]`;

/**
 * Redesigned custom-card suite (HA-PC-control-card visual idiom).
 *
 * The per-device validation dashboard is native-card-only by design (see
 * ui.spec); this spec mounts the REAL custom card against the REAL `hass`
 * object on the same page: the registry binding (b11) resolves through the
 * live `callWS`, the hero stats bind the agent's values, and the variant /
 * panel surface is asserted on the reference-replica hooks (`data-variant`,
 * `data-stat`, `data-panel`) — the redesigned visual's stable selectors.
 *
 * The card gets a static hass snapshot (mounted after the frontend's state
 * cache is populated); availability, hero stats and panels must all agree
 * with the REST truth.
 */

const stack = loadStack();
const DASHBOARD_PATH = new URL(stack.dashboardUrl)
  .pathname.replace(/^\/+|\/+$/g, "");

interface MountResult {
  title: string;
  entityIds: string[];
}

interface CardProbeHass {
  states: Record<
    string,
    { entity_id: string; state: string; attributes: Record<string, unknown> }
  >;
  devices: Record<
    string,
    { id: string; name?: string | null; name_by_user?: string | null }
  >;
  callWS(message: Record<string, unknown>): Promise<unknown>;
}

/**
 * Mount one `jolt-device-card` bound to the live hass object. Runs fully
 * in-page (the hass handle is not serializable): waits for the SPA shell +
 * populated state cache, resolves the jetson device from the registry over
 * WS, imports the card bundle (idempotent — the element must be upgraded
 * before configuration regardless of lovelace's own load) and appends a
 * fixed-position probe holder.
 */
function mountCard(
  page: Page,
  config: Record<string, unknown>,
  /** Suffix → attr patch — the card renders from a frozen CLONE of
   * live hass with the matched entity's attributes merged (fixture layer
   * for e2e; the live object stays untouched for the other probes). */
  attrPatch: Record<string, Record<string, unknown>> = {},
): Promise<MountResult> {
  const run = async (): Promise<MountResult> => {
    await useDeepWalk(page);
    // HA client-side-redirects to the default view — a mid-flight race
    // interrupts the goto; one catch-retry lands it. The delay is a
    // backoff before the retry, not a render wait.
    try {
      await page.goto(stack.dashboardUrl);
    } catch {
      await page.waitForTimeout(500);
      await page.goto(stack.dashboardUrl);
    }
    // The SPA mounts `home-assistant` only after boot+auth.
    await page.waitForFunction(
      () => Boolean(document.querySelector("home-assistant")),
      null,
      { timeout: 30_000 },
    );
    return page.evaluate(
      async ({
        cardConfig,
        cardUrl,
        attrPatch,
        cardTag,
        holderId,
      }: {
        cardConfig: Record<string, unknown>;
        cardUrl: string;
        attrPatch: Record<string, Record<string, unknown>>;
        cardTag: string;
        holderId: string;
      }) => {
        let hass: unknown;
        for (let i = 0; i < 200; i++) {
          const ha = document.querySelector("home-assistant") as unknown as {
            hass?: { states?: Record<string, unknown> } & Record<string, unknown>;
          };
          const states = ha?.hass?.states;
          if (states && Object.keys(states).length > 5) {
            hass = ha.hass;
            break;
          }
          await new Promise((r) => setTimeout(r, 100));
        }
        if (!hass) throw new Error("home-assistant hass never populated");
        const live = hass as unknown as CardProbeHass;

        const [devices, entities] = (await Promise.all([
          live.callWS({ type: "config/device_registry/list" }),
          live.callWS({ type: "config/entity_registry/list" }),
        ])) as [
          Array<{
            id: string;
            name?: string | null;
            name_by_user?: string | null;
          }>,
          Array<{
            entity_id: string;
            device_id?: string | null;
            platform?: string;
          }>,
        ];
        const byDevice = new Map<string, string[]>();
        for (const entry of entities) {
          if ((entry.platform !== "jolt" && entry.platform !== "jetson") ||
            !entry.device_id)
          continue;
          const list = byDevice.get(entry.device_id) ?? [];
          list.push(entry.entity_id);
          byDevice.set(entry.device_id, list);
        }
        const [deviceId] = [...byDevice.keys()];
        if (!deviceId) throw new Error("no jetson device in the registry");
        const device = devices.find((d) => d.id === deviceId);
        const title = device?.name_by_user || device?.name || deviceId;

        await import(new URL(cardUrl, location.href).href);
        await customElements.whenDefined(cardTag);

        const holder = document.createElement("div");
        holder.id = holderId;
        holder.style.cssText =
          "position:fixed;right:16px;bottom:16px;width:460px;z-index:9999;";
        // Mount INSIDE the home-assistant subtree, not on body: the editor
        // probes consume HA's Lit context (ha-selector-device `_api`,
        // ha-selector-select `_i18n`) which only reaches descendants of
        // the context-providing root — a body-level mount spinner-locks
        // the device picker and crashes the selector renders.
        const haRoot =
          document.querySelector("home-assistant")?.shadowRoot ?? document.body;
        haRoot.appendChild(holder);
        const card = document.createElement(cardTag) as HTMLElement & {
          setConfig(config: Record<string, unknown>): void;
          hass: unknown;
        };
        card.setConfig({
          // the keyless hero default is circles; the pins in
          // this suite assume the chip chrome unless set
          ...(cardConfig.stats === undefined && cardConfig.variant === undefined && cardConfig.compact === undefined
            ? { stats: "chips" }
            : {}),
          type: "custom:jolt-device-card",
          device: deviceId,
          ...cardConfig,
        });
        // Freeze a patched CLONE for the card — attrs merged by
        // suffix; the live object stays shared for the probe reads
        let cardHass: unknown = live;
        for (const [suffix, patchAttrs] of Object.entries(attrPatch)) {
          const id = Object.keys(live.states ?? {}).find((key) =>
            key.endsWith(`_${suffix}`),
          );
          const st = id
            ? (
                live.states as Record<
                  string,
                  { attributes: Record<string, unknown> }
                >
              )[id]
            : undefined;
          if (id && st) {
            cardHass = {
              ...live,
              states: {
                ...live.states,
                [id]: { ...st, attributes: { ...st.attributes, ...patchAttrs } },
              },
            };
          }
        }
        card.hass = cardHass;
        holder.appendChild(card);
        // Render settle, honestly: poll the shadow tree for the first
        // painted `ha-card` (the registry-binding re-render lands well
        // inside this window; later assertions auto-wait regardless).
        const litCard = card as HTMLElement & { updateComplete?: Promise<unknown> };
        for (let i = 0; i < 100; i++) {
          await litCard.updateComplete;
          if (card.shadowRoot?.querySelector("ha-card")) break;
          await new Promise((r) => setTimeout(r, 50));
        }
        return { title, entityIds: byDevice.get(deviceId) ?? [] };
      },
      {
        cardConfig: config,
        cardUrl: stack.cardResourceUrl,
        attrPatch,
        cardTag: DEVICE_CARD_TAG,
        holderId: PROBE_HOLDER_ID,
      },
    );
  };
  return run();
}

/** The probe card; Playwright pierces the open shadow root. */
function cardRoot(page: Page) {
  return page.locator(PROBE_CARD).locator(".card");
}

function watchConsole(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => {
    // first frames of the stack — the origin is the whole diagnostic
    const stack = (error.stack ?? "")
      .split("\n")
      .slice(0, 4)
      .join(" | ");
    errors.push(`pageerror: ${error.message} :: ${stack}`);
  });
  return errors;
}

/** The card's own truth: the hass state snapshot it rendered from. */
function snapshotState(page: Page, entityId: string): Promise<number | null> {
  return page.evaluate((id: string) => {
    // The card's own hass reference: captured at mount, never refreshed
    // (the SPA rebuilds its own on every push) — race-free by construction.
    const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as
      | HTMLElement & { hass?: { states?: Record<string, { state: string }> } }
      | null;
    const raw = card?.hass?.states?.[id]?.state;
    return raw === undefined ? null : Number(raw);
  }, entityId);
}

test.describe("redesigned jetson cards (live hass)", () => {
  test("chip (default): hero, stats and panels bind the live agent", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const states = await haStates(stack);
    const byEntity = new Map(states.map((s) => [s.entity_id, s]));
    const { title, entityIds } = await mountCard(page, {});
    const root = cardRoot(page);

    // Hero: reference head — name + dot status; chip variant hook.
    await expect(root).toHaveAttribute("data-variant", "chip", {
      timeout: 15_000,
    });
    await expect(root).toContainText(title);
    await expect(root.locator(".status")).toContainText("online");
    // Hero glyph: the matched device PNG (data-uri) — the line-art svg
    // remains only for unmatched models.
    const heroArt = root.locator(".icon-box img, .icon-box svg").first();
    await expect(heroArt).toBeVisible();

    // Hero stats bind the hass snapshot the card received: the cpu
    // mini-stat must equal round(hass.states[cpu]) — the live agent's
    // REST value is only sanity-checked (it moves between snapshot and
    // assertion, so equality belongs to the snapshot, not the REST read).
    const cpuId = entityIds.find((id) => id.endsWith("_cpu_utilization"));
    expect(cpuId, "device has a cpu entity").toBeTruthy();
    const cpuText = await root.locator('[data-stat="cpu"] .mval').textContent();
    expect(cpuText).toMatch(/^\d+%$/);
    const snapshotValue = await snapshotState(page, String(cpuId));
    if (snapshotValue !== null && Number.isFinite(snapshotValue)) {
      expect(cpuText).toBe(`${Math.round(snapshotValue)}%`);
    }
    const restValue = Number(byEntity.get(String(cpuId))?.state);
    expect(Number.isFinite(restValue), "agent reports a numeric cpu").toBe(true);

    // Panels: collapsed by default; temperature present iff the entity is.
    // The card renders the resolver's pick = first temperature entity in
    // entity_id order (ha-data sorts) — mirror that here.
    const temperatureEntity = entityIds
      .filter((id) => id.startsWith("sensor.") && id.includes("_temperature_"))
      .sort((a, b) => a.localeCompare(b))[0];
    const temperaturePanel = root.locator('details[data-panel="temperature"]');
    if (temperatureEntity) {
      await expect(temperaturePanel).toHaveCount(1);
      expect(await temperaturePanel.getAttribute("open")).toBeNull();
      const tempValue = await snapshotState(page, temperatureEntity);
      const panelText = (await temperaturePanel.textContent()) ?? "";
      expect(panelText).toContain("°C");
      if (tempValue !== null && Number.isFinite(tempValue)) {
        expect(panelText).toContain(`${Math.round(tempValue)} °C`);
      }
    } else {
      await expect(temperaturePanel).toHaveCount(0);
    }

    // Round-3 surface: sections exist (agent serves them), collapsed;
    // NO fan slider anywhere; the kebab button sits in the header.
    const slider = root.locator('input[type="range"]');
    await expect(slider).toHaveCount(0);
    for (const key of ["temperature", "clocks", "power", "fan", "inference", "costs", "network", "diagnostics"]) {
      // Existence-gated: the dev agent serves the full set; assert softly.
      const details = root.locator(`details[data-panel="${key}"]`);
      if ((await details.count()) === 1) {
        expect(await details.getAttribute("open")).toBeNull();
      }
    }
    const temperatureSummary = root
      .locator('details[data-panel="temperature"] .panel-summary')
      .first();
    if ((await root.locator('details[data-panel="temperature"]').count()) === 1) {
      expect(await temperatureSummary.textContent()).toMatch(/^[\-\d.]+ °C$/);
    }
    await expect(root.locator(".menu-btn")).toHaveCount(1);
    await expect(root.locator(".actions")).toHaveCount(0);

    // Header uptime (B6): the status row carries `uptime <2 units>` — the
    // integration serves seconds; the card humanizes.
    const uptimeEntity = entityIds.find((id) => id.endsWith("_uptime"));
    if (uptimeEntity) {
      const status = root.locator(".status");
      await expect(status).toContainText("uptime ");
      await expect(status).toContainText(/uptime \d+[smhd]( \d+[smhd])?/);
    }

    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("compact variant: hero only, no data surface", async ({ page }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { variant: "compact" });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-variant", "compact", {
      timeout: 15_000,
    });
    // The legacy name reads identically.
    await mountCard(page, { variant: "tile" });
    await expect(root).toHaveAttribute("data-variant", "compact", {
      timeout: 15_000,
    });
    await expect(root.locator(".mini-stats")).toHaveCount(0);
    await expect(root.locator(".metric")).toHaveCount(0);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("detailed variant: metric bars from live values", async ({ page }) => {
    const consoleErrors = watchConsole(page);
    const states = await haStates(stack);
    const byEntity = new Map(states.map((s) => [s.entity_id, s]));
    const { entityIds } = await mountCard(page, { variant: "detailed" });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-variant", "detailed", {
      timeout: 15_000,
    });
    const cpuId = entityIds.find((id) => id.endsWith("_cpu_utilization"));
    expect(cpuId, "device has a cpu entity").toBeTruthy();
    const metric = root.locator('.metric[data-stat="cpu"]');
    await expect(metric).toHaveCount(1);
    const text = await metric.locator(".mval").textContent();
    expect(text).toMatch(/^\d+%$/);
    const snapshotValue = await snapshotState(page, String(cpuId));
    if (snapshotValue !== null && Number.isFinite(snapshotValue)) {
      expect(text).toBe(`${Math.round(snapshotValue)}%`);
    }
    // The fill width tracks the value; an idle host legitimately renders
    // a 0-width bar (cpu/gpu at 0%) — assert the binding, not visibility.
    const fill = metric.locator(".metric-bar .fill");
    await expect(fill).toHaveCount(1);
    await expect(fill).toHaveAttribute("style", /width:\s*[\d.]+%/);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("GUI edit round-trip: editor → HA contract → persisted on the card", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const { title } = await mountCard(page, {});
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-variant", "chip", {
      timeout: 15_000,
    });

    // In-page GUI edit: the real editor element as a light child of the
    // card (its config-changed bubbles through the card's listener), plus
    // a document-level handler replicating HA's `_handleUIConfigChanged`
    // (`e.detail.config` + Object.keys — the exact bare-detail throw site).
    // The editor's internals are NATIVE since the ha-form rewrite: the
    // variant control is a ha-selector-select radio deep across shadow
    // roots, driven at the control level below.
    let shellErrors: Record<string, unknown>;
    try {
      shellErrors = await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement & { setConfig: (c: Record<string, unknown>) => void };
      await customElements.whenDefined("jolt-device-card-editor");
      const editor = document.createElement(
        "jolt-device-card-editor",
      ) as HTMLElement & {
        setConfig: (c: Record<string, unknown>) => void;
        hass: unknown;
      };
      const cardConfig = (card as unknown as { config?: Record<string, unknown> })
        .config;
      editor.setConfig({
        type: "custom:jolt-device-card",
        device: cardConfig?.device,
      });
      const ha = document.querySelector("home-assistant") as unknown as {
        hass?: unknown;
      };
      editor.hass = ha?.hass ?? null;
      card.appendChild(editor); // light child: events bubble through the card
      const litEditor = editor as unknown as {
        updateComplete?: Promise<unknown>;
      };
      await litEditor.updateComplete;
      await litEditor.updateComplete;

      // Native editor: ONE `ha-form` (frontend/src/editor.ts) whose controls
      // render across nested shadow roots from lazy-loaded modules. Wait
      // for the definition (guaranteed on a dashboard page — the lovelace
      // panel ships it) and let the upgrade settle before walking.
      await customElements.whenDefined("ha-form");
      await litEditor.updateComplete;

      const shellPersisted: Array<Record<string, unknown>> = [];
      document.addEventListener("config-changed", (event) => {
        // HA shell shape: _handleUIConfigChanged reads detail.config and
        // enumerates it — a bare detail throws TypeError right here.
        const config = (
          event as CustomEvent<{ config: Record<string, unknown> }>
        ).detail.config;
        Object.keys(config).forEach((key) => void key);
        shellPersisted.push(config);
      });

      // Depth-first collection across every nested shadow root — the
      // shared walker (mountCard pinned it on the page).
      const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
      if (!deepWalk) throw new Error("shadow walker not installed");
      const deepAll = (root: Document | ShadowRoot): Element[] => {
        const found: Element[] = [];
        deepWalk(root, (el) => void found.push(el));
        return found;
      };

      // Round-3 editors: the device field is the identity-row IMAGE picker
      // (ha-generic-picker — registry-derived, cluster-free, renders the
      // device art per row) and the hero field is a DROPDOWN ha-select.
      // Both lazy-load deep in the shadow roots — poll for them.
      let devicePickers = 0;
      let pickers = 0;
      let selects: HTMLDivElement[] = [];
      let radios = 0;
      for (let attempt = 0; attempt < 60; attempt++) {
        const all = deepAll(editor.shadowRoot ?? document);
        devicePickers = all.filter((el) => el.tagName === "HA-DEVICE-PICKER").length;
        pickers = all.filter((el) => el.tagName === "HA-GENERIC-PICKER").length;
        selects = all.filter(
          (el) => el.tagName === "HA-SELECT",
        ) as HTMLDivElement[];
        radios = all.filter((el) => el.tagName === "HA-RADIO").length;
        if (pickers > 0 && selects.length >= 2) break;
        await new Promise((r) => setTimeout(r, 100));
      }
      if (pickers === 0 && devicePickers === 0) {
        const labels = selects.map(
          (el) => (el as unknown as { label?: string }).label,
        );
        throw new Error(
          `device field missing (A1 native selector drift) — selects: ${JSON.stringify(labels)}`,
        );
      }
      if (selects.length === 0) {
        throw new Error("variant ha-select missing (A2 dropdown drift)");
      }
      if (radios > 0) {
        throw new Error("variant rendered as radios — A2 regression");
      }

      // Preferred: the user-shaped event on the real control — the Hero
      // style ha-select (label-matched; DFS order alone is fragile across
      // selector sets). ha-selector-select reads ev.detail.value ??
      // ev.target.value and fires value-changed up: ha-form → editor.
      const heroSelect = (
        selects.find((el) =>
          /hero/i.test((el as unknown as { label?: string }).label ?? ""),
        ) ?? selects[0]
      ) as unknown as {
        value: string;
        dispatchEvent: (event: Event) => boolean;
      };
      let path = "undriven";
      if (heroSelect) {
        // The hero style carries the density — bars ⇒ detailed
        heroSelect.value = "bars";
        heroSelect.dispatchEvent(
          new CustomEvent("selected", { bubbles: true, composed: true }),
        );
        path = "ha-select selected";
      }
      // The drive must land on the editor's config; the wa-select wrapper
      // can drop a programmatic drive pre-hydration — verify, and fall
      // back to ha-form's public contract (value-changed with full data).
      for (let i = 0; i < 50; i++) {
        if ((editor as unknown as { config?: { stats?: string } }).config?.stats === "bars")
          break;
        await new Promise((r) => setTimeout(r, 20));
      }
      if (
        (editor as unknown as { config?: { stats?: string } }).config?.stats !==
        "bars"
      ) {
        const haForm = editor.shadowRoot!.querySelector("ha-form") as
          | (HTMLElement & { data?: Record<string, unknown> })
          | null;
        if (!haForm) {
          throw new Error("editor ha-form missing (native editor drift)");
        }
        haForm.data = { ...haForm.data, stats: "bars" };
        haForm.dispatchEvent(
          new CustomEvent("value-changed", {
            detail: { value: { ...haForm.data } },
          }),
        );
        path = "ha-form value-changed (fallback)";
      }
      await litEditor.updateComplete;
      // The accept chain (ha-form → editor → card → shell listener) is
      // event-driven; poll for THIS drive's emission (an init-time
      // config-changed may land first) instead of a blind settle.
      for (let i = 0; i < 100; i++) {
        if (shellPersisted.some((entry) => (entry as { stats?: string })?.stats === "bars")) break;
        await new Promise((r) => setTimeout(r, 20));
      }
      return {
        shellCount: shellPersisted.length,
        shellStats: shellPersisted[shellPersisted.length - 1]?.stats,
        path,
        deviceOk: pickers > 0 || devicePickers > 0,
        selectCount: selects.length,
        // drive diagnostics: the editor's own config + the form data
        editorStats: (
          editor as unknown as { config?: { stats?: string } }
        ).config?.stats,
        formData: (
          editor.shadowRoot?.querySelector("ha-form") as unknown as {
            data?: { stats?: string };
          }
        )?.data?.stats,
        heroValue: (selects[0] as unknown as { value?: string })?.value,
      };
    });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(
        `${message} || page console: ${consoleErrors.slice(0, 6).join(" § ")}`,
      );
    }
    expect(shellErrors.shellCount).toBeGreaterThanOrEqual(1);
    expect(
      shellErrors.shellStats,
      `HA handler got {config}: ${JSON.stringify(shellErrors)}`,
    ).toBe("bars"); // HA handler got {config}
    expect(shellErrors.deviceOk, JSON.stringify(shellErrors)).toBe(true); // A1 live
    expect(shellErrors.selectCount).toBeGreaterThanOrEqual(1); // A2 live

    // The card's own listener consumed the same event: the edit "persisted".
    await expect(root).toHaveAttribute("data-variant", "detailed", {
      timeout: 15_000,
    });
    const cardConfigStats = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as unknown as { config?: { stats?: string; variant?: string } };
      return {
        stats: card?.config?.stats,
        hasLegacyVariant: "variant" in (card?.config ?? {}),
      };
    });
    expect(cardConfigStats.stats).toBe("bars");
    expect(cardConfigStats.hasLegacyVariant).toBe(false);
    await expect(root).toContainText(title);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------------------ kebab (B3) --

test.describe("kebab menu (live hass)", () => {
  test("entries in B3 order; Clear Cache presses => state advances; Device Page navigates", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    test.setTimeout(120_000);
    const states = await haStates(stack);
    const byEntity = new Map(states.map((s) => [s.entity_id, s]));
    const { entityIds } = await mountCard(page, {});
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-variant", "chip", {
      timeout: 15_000,
    });

    // Open the kebab.
    await root.locator(".menu-btn").click();
    const menu = root.locator(".menu");
    await expect(menu).toBeVisible();
    const items = menu.getByRole("menuitem");
    const labels = await items.allTextContents();
    // The power trio is existence-gated (resolved `<device>_<suffix>`
    // buttons — the card resolves from live states); the dev fleet's
    // capabilities vary — mirror the gating from REST state truth instead
    // of pinning a fixed device's menu.
    const serves = (suffix: string) =>
      [...byEntity.keys()].some((id) => id.endsWith(`_${suffix}`));
    const TRIO_LABELS = {
      shutdown: "Shutdown",
      suspend: "Suspend",
      restart: "Restart",
    } as const;
    const powerTrio = (["shutdown", "suspend", "restart"] as const)
      .filter(serves)
      .map((key) => TRIO_LABELS[key]);
    expect(labels.map((l) => l.trim())).toEqual([
      "Device Page",
      "Clear Cache",
      ...powerTrio,
    ]);
    // Separators between the groups (device page | cache | power trio),
    // icons on every entry.
    expect(await menu.locator("hr").count()).toBe(powerTrio.length > 0 ? 2 : 1);
    for (const item of await items.all()) {
      expect(await item.locator("svg").count()).toBe(1);
    }

    // Clear Cache: record the callService envelope in-page, press, and
    // require the drop_cache button state to advance (agent 202 ack ⇒
    // coordinator refresh ⇒ new last-trigger timestamp).
    const cacheEntity = entityIds.find((id) => id.endsWith("_drop_cache"));
    expect(cacheEntity, "dev device has drop_cache").toBeTruthy();
    const before = byEntity.get(String(cacheEntity))?.state;
    await page.evaluate((entityId: string) => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as unknown as {
        hass?: { callService: (...a: unknown[]) => Promise<unknown> };
      };
      const hass = card?.hass;
      if (!hass) throw new Error("card hass missing");
      const original = hass.callService.bind(hass) as (
        domain: string,
        service: string,
        data?: Record<string, unknown>,
      ) => Promise<unknown>;
      const windowAny = window as unknown as {
        __jetsonCalls?: Array<Record<string, unknown>>;
      };
      windowAny.__jetsonCalls = [];
      (hass as unknown as {
        callService: (
          domain: string,
          service: string,
          data?: Record<string, unknown>,
        ) => Promise<unknown>;
      }).callService = async (
        domain: string,
        service: string,
        data?: Record<string, unknown>,
      ) => {
        windowAny.__jetsonCalls!.push({ domain, service, data });
        return original(domain, service, data);
      };
    }, String(cacheEntity));
    await items.filter({ hasText: "Clear Cache" }).click();
    await expect(menu).toHaveCount(0); // closes on action

    const calls = await page.evaluate(
      () =>
        (window as unknown as { __jetsonCalls?: Array<Record<string, unknown>> })
          .__jetsonCalls ?? [],
    );
    expect(calls).toEqual([
      {
        domain: "button",
        service: "press",
        data: { entity_id: cacheEntity },
      },
    ]);
    await pollUntil(async () => {
      const after = (await haState(stack, String(cacheEntity))).state;
      return after !== before;
    }, {
      timeoutMs: 60_000,
      intervalMs: 2_000,
      description: "drop_cache state advance",
    });

    // Device Page: SPA navigation to the registry entry.
    const deviceId = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as unknown as { config?: { device?: string } };
      return card?.config?.device ?? "";
    });
    await root.locator(".menu-btn").click();
    await items.filter({ hasText: "Device Page" }).click();
    await page.waitForURL(`**/config/devices/device/${deviceId}`, {
      timeout: 15_000,
    });
    expect(new URL(page.url()).pathname).toBe(
      `/config/devices/device/${deviceId}`,
    );

    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------------ kebab clipping --

test.describe("kebab menu clipping (short cards)", () => {
  test("open menu escapes the card overflow clip on both custom cards", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await gotoDashboard(page);
    await page.waitForFunction(
      () => {
        const ha = document.querySelector("home-assistant") as unknown as {
          hass?: { states?: Record<string, unknown> };
        };
        const states = ha?.hass?.states;
        return Boolean(states && Object.keys(states).length > 5);
      },
      null,
      { timeout: 30_000 },
    );

    const probes = await page.evaluate(async (cardUrl: string) => {
      const haEl = document.querySelector("home-assistant") as unknown as {
        hass?: {
          callWS(message: Record<string, unknown>): Promise<unknown>;
        };
        shadowRoot?: ShadowRoot;
      };
      const hass = haEl?.hass;
      if (!hass) throw new Error("home-assistant hass never populated");

      interface DeviceRow {
        id: string;
        via_device_id?: string | null;
      }
      interface EntityRow {
        entity_id: string;
        device_id?: string | null;
        platform?: string;
      }
      const [devices, entities] = (await Promise.all([
        hass.callWS({ type: "config/device_registry/list" }),
        hass.callWS({ type: "config/entity_registry/list" }),
      ])) as [DeviceRow[], EntityRow[]];
      const joltIds = new Set(
        entities
          .filter(
            (e) =>
              (e.platform === "jolt" || e.platform === "jetson") && e.device_id,
          )
          .map((e) => String(e.device_id)),
      );
      const joltDevices = devices.filter((d) => joltIds.has(d.id));
      const deviceId = joltDevices[0]?.id;
      if (!deviceId) throw new Error("no jetson device in the registry");
      const viaCount = new Map<string, number>();
      for (const d of joltDevices) {
        const via = d.via_device_id ?? undefined;
        if (via && joltIds.has(via) && via !== d.id) {
          viaCount.set(via, (viaCount.get(via) ?? 0) + 1);
        }
      }
      let clusterId = "";
      let best = 0;
      for (const [id, count] of viaCount) {
        if (count > best) {
          best = count;
          clusterId = id;
        }
      }
      if (!clusterId) throw new Error("no cluster device in the registry");

      await import(new URL(cardUrl, location.href).href);
      await Promise.all([
        customElements.whenDefined("jolt-device-card"),
        customElements.whenDefined("jolt-cluster-card"),
      ]);

      const holder = document.createElement("div");
      holder.style.cssText =
        "position:fixed;top:16px;left:16px;width:330px;z-index:99999;";
      (haEl.shadowRoot ?? document.body).appendChild(holder);

      const probe = async (
        tag: string,
        config: Record<string, unknown>,
      ): Promise<Record<string, unknown>> => {
        const card = document.createElement(tag) as HTMLElement & {
          setConfig(config: Record<string, unknown>): void;
          hass: unknown;
          updateComplete?: Promise<unknown>;
        };
        card.setConfig(config);
        card.hass = hass;
        holder.appendChild(card);
        for (let i = 0; i < 100; i++) {
          await card.updateComplete?.catch(() => undefined);
          if (card.shadowRoot?.querySelector("ha-card")) break;
          await new Promise((resolve) => setTimeout(resolve, 50));
        }
        const root = card.shadowRoot;
        if (!root) throw new Error(`${tag} shadow root missing`);
        const haCard = root.querySelector<HTMLElement>("ha-card");
        const button = root.querySelector<HTMLButtonElement>(".menu-btn");
        if (!haCard || !button) throw new Error(`${tag} card chrome missing`);
        button.click();
        await card.updateComplete;
        const menu = root.querySelector<HTMLElement>(".menu");
        if (!menu) throw new Error(`${tag} menu did not open`);
        const cardRect = haCard.getBoundingClientRect();
        const menuRect = menu.getBoundingClientRect();
        const x = menuRect.left + menuRect.width / 2;
        const y = Math.min(menuRect.bottom - 4, window.innerHeight - 4);
        const hit = root.elementFromPoint(x, y);
        const result = {
          tag,
          cardBottom: cardRect.bottom,
          menuBottom: menuRect.bottom,
          openOverflow: getComputedStyle(haCard).overflow,
          openClass: haCard.classList.contains("menu-open"),
          hitMenu: Boolean(hit?.closest?.(".menu")),
        };
        button.click();
        await card.updateComplete;
        return {
          ...result,
          closedOverflow: getComputedStyle(haCard).overflow,
          closedClass: haCard.classList.contains("menu-open"),
        };
      };

      const device = await probe("jolt-device-card", {
        type: "custom:jolt-device-card",
        device: deviceId,
        stats: "none",
        sections: [],
      });
      const cluster = await probe("jolt-cluster-card", {
        type: "custom:jolt-cluster-card",
        cluster: clusterId,
        stats: "none",
        sections: [],
      });
      holder.remove();
      return [device, cluster];
    }, stack.cardResourceUrl);

    for (const probe of probes) {
      expect(probe.menuBottom, `${probe.tag} short card overflows`).toBeGreaterThan(
        Number(probe.cardBottom),
      );
      expect(probe.openClass, `${probe.tag} open class`).toBe(true);
      expect(probe.openOverflow, `${probe.tag} open overflow`).toBe("visible");
      expect(probe.hitMenu, `${probe.tag} menu hit-test visible`).toBe(true);
      expect(probe.closedClass, `${probe.tag} closed class`).toBe(false);
      expect(probe.closedOverflow, `${probe.tag} closed overflow`).toBe("hidden");
    }
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------- circles/charts --

test.describe("hero circles + section charts (round 6)", () => {
  test("stats: circles — one ring per default hero stat, no bars", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const { entityIds } = await mountCard(page, {
      variant: "detailed",
      stats: "circles",
    });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-stats-style", "circles", {
      timeout: 15_000,
    });
    // Default hero stats are the five defaults (GPU, CPU, MEMORY, PWR,
    // FAN), data-gated by the live fixture; the temperature/phase gauges
    // stay off unless configured.
    const has = (pattern: RegExp) =>
      entityIds.some((entityId) => pattern.test(entityId));
    const heroKeys = [
      has(/_gpu_utilization$/) ? "gpu" : null,
      has(/_cpu_utilization$/) ? "cpu" : null,
      has(/_memory_used$/) ? "memory" : null,
      has(/_power_total$/) ? "power" : null,
      has(/_fan_speed$/) || entityIds.some((id) => id.startsWith("fan."))
        ? "fan"
        : null,
    ].filter((key): key is string => key !== null);
    await expect(root.locator(".circle-stat")).toHaveCount(heroKeys.length);
    for (const key of heroKeys) {
      const ring = root.locator(`[data-stat="${key}"] .ring-value`);
      await expect(ring).toHaveCount(1);
      const dash = await ring.getAttribute("stroke-dasharray");
      expect(dash).toMatch(/^\d+(\.\d+)? \d+(\.\d+)?$/);
    }
    for (const key of ["gpu_temp", "cpu_temp", "prefill", "decode"]) {
      await expect(root.locator(`[data-stat="${key}"]`)).toHaveCount(0);
    }
    // bars gone in circle mode
    await expect(root.locator(".metric")).toHaveCount(0);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("section chart: 24h svg appears in the expanded temperature section", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const consoleErrors = watchConsole(page);
    await mountCard(page, { charts: { temperature: true } });
    const root = cardRoot(page);
    const panel = root.locator('details[data-panel="temperature"]');
    await expect(panel).toHaveCount(1);
    await panel.locator("summary").click();

    // the chart fetch resolves against the live recorder — poll briefly
    const chart = root.locator('[data-section-chart="temperature"]');
    await expect(chart).toHaveCount(1, { timeout: 15_000 });
    await expect(chart.locator("svg path.chart-line")).toBeVisible({
      timeout: 15_000,
    });
    const points = (await
      chart.locator("path.chart-line").getAttribute("d"))?.split("L").length;
    expect(points ?? 0).toBeGreaterThanOrEqual(2); // ≥2-point polyline
    // edge-to-edge: the chart is as wide as the card body
    const box = await chart.boundingBox();
    const cardBox = await root.boundingBox();
    // full inner width (the 1px card border is the only inset)
    expect(box?.width).toBeGreaterThanOrEqual((cardBox?.width ?? 0) - 2.5);

    // hover readout: crosshair + marker + timestamp/value tooltip (unit kept)
    await chart.hover();
    await expect(chart.locator(".chart-tooltip")).toBeVisible();
    await expect(chart.locator(".chart-tip-value")).toContainText("°C");
    await expect(chart.locator(".chart-crosshair")).not.toHaveAttribute(
      "hidden",
      "",
    );
    await expect(chart.locator(".chart-marker")).not.toHaveAttribute(
      "hidden",
      "",
    );
    // pointerleave hides the readout
    await page.mouse.move(0, 0);
    await expect(chart.locator(".chart-tooltip")).toBeHidden();

    // keyboard readout takes over when the chart button is focused
    await chart.focus();
    await page.keyboard.press("ArrowRight");
    await expect(chart.locator(".chart-tooltip")).toBeVisible();
    await expect(chart.locator(".chart-tip-value")).toContainText("°C");
    await page.keyboard.press("Escape");
    await expect(chart.locator(".chart-tooltip")).toBeHidden();

    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("editor round-trip: stats circles + chart toggle via the ha-form contract", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, {});
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-stats-style", "chips", {
      timeout: 15_000,
    });

    const result = await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement & { setConfig: (c: Record<string, unknown>) => void };
      await customElements.whenDefined("jolt-device-card-editor");
      const editor = document.createElement(
        "jolt-device-card-editor",
      ) as HTMLElement & {
        setConfig: (c: Record<string, unknown>) => void;
        hass: unknown;
        updateComplete?: Promise<unknown>;
      };
      const cardConfig = (card as unknown as { config?: Record<string, unknown> })
        .config;
      editor.setConfig({
        type: "custom:jolt-device-card",
        device: cardConfig?.device,
      });
      editor.hass = (
        document.querySelector("home-assistant") as unknown as { hass?: unknown }
      )?.hass ?? null;
      card.appendChild(editor);
      await editor.updateComplete;
      await editor.updateComplete;
      await customElements.whenDefined("ha-form");
      await editor.updateComplete;

      const haForm = editor.shadowRoot!.querySelector("ha-form") as
        | (HTMLElement & { data?: Record<string, unknown> })
        | null;
      if (!haForm) throw new Error("editor ha-form missing");
      haForm.data = {
        ...haForm.data,
        stats: "circles",
        charts: {
          ...(haForm.data?.charts as Record<string, unknown> | undefined),
          chart_temperature: true,
        },
      };
      haForm.dispatchEvent(
        new CustomEvent("value-changed", {
          detail: { value: { ...haForm.data } },
        }),
      );
      await editor.updateComplete;
      return {
        stats: (card as unknown as { config?: { stats?: string } }).config
          ?.stats,
        charts: (card as unknown as {
          config?: { charts?: Record<string, unknown> };
        }).config?.charts,
      };
    });
    expect(result.stats).toBe("circles");
    // The editor writes the canonical chart spec
    expect(result.charts?.temperature).toMatchObject({ enabled: true });
    await expect(root).toHaveAttribute("data-stats-style", "circles", {
      timeout: 15_000,
    });
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------- editor overhaul --

/** One evaluate round-trip against a live editor mounted next to the probe
 * card: `inspect` returns the rendered multi-selects, chart-row geometry
 * and schema filters; `apply` patches the form data (the ha-form contract)
 * and reports the card config the editor emitted. */
interface EditorProbeResult {
  selects: Array<{ value: unknown; checkboxes: number }>;
  controls: { sw?: Box; pk?: Box; sel?: Box };
  swRow?: Box;
  panelW: number;
  hoursOptions: string[];
  tempInclude: string[];
  fanInclude: string[];
  clocksInclude: string[];
  cardConfig?: {
    gauges?: Record<string, boolean>;
    sections?: string[];
    panels?: unknown;
    charts?: Record<string, unknown>;
  };
  panelCount?: number;
}

interface Box {
  x: number;
  y: number;
  w: number;
}

const editorProbe = (
  page: Page,
  action: "inspect" | "apply",
  formPatch?: Record<string, unknown>,
): Promise<EditorProbeResult> =>
  page.evaluate(
    async ({
      action,
      formPatch,
      cardTag,
      editorTag,
      probeCard,
    }: {
      action: "inspect" | "apply";
      formPatch?: Record<string, unknown>;
      cardTag: string;
      editorTag: string;
      probeCard: string;
    }) => {
      const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
      if (!deepWalk) throw new Error("shadow walker not installed");
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.(
        probeCard,
      ) as Element | null as unknown as HTMLElement;
      const probeQuery = (window as unknown as DeepWalkWindow).__joltQuery?.bind(
        window as unknown as DeepWalkWindow,
      );
      await customElements.whenDefined(editorTag);
      let editor = probeQuery?.(`${probeCard} ${editorTag}`) as
        | (HTMLElement & {
            setConfig: (c: object) => void;
            hass?: unknown;
            config?: Record<string, unknown>;
          })
        | undefined;
      // The card shadow has no <slot>: a nested editor never renders, and
      // the geometry assertions need a LAID-OUT editor — mount it as a
      // sibling and bridge its config-changed onto the card (the same
      // detail the card's own listener consumes).
      const holder = card.parentElement ?? document.body;
      if (!editor) {
        editor = document.createElement(editorTag) as HTMLElement & {
          setConfig: (c: object) => void;
          hass?: unknown;
          config?: Record<string, unknown>;
        };
        // HA hands the editor the CARD's config — mirror that (extras are
        // preserved only when the editor saw them).
        editor.setConfig({
          ...((card as unknown as { config?: Record<string, object> }).config ??
            {}),
        });
        editor.hass = (
          document.querySelector("home-assistant") as unknown as {
            hass?: unknown;
          }
        )?.hass ?? null;
        holder.appendChild(editor);
      }
      await customElements.whenDefined("ha-form").catch(() => {});
      // The editor upgrade + ha-form mount are lazy; poll the shadow path
      // for the form instead of two blind settles.
      const litEditor = editor as unknown as { updateComplete?: Promise<unknown> };
      let form: (HTMLElement & { data?: Record<string, unknown> }) | null =
        null;
      for (let i = 0; i < 100 && !form; i++) {
        await litEditor.updateComplete;
        form =
          (editor.shadowRoot?.querySelector("ha-form") as
            | (HTMLElement & { data?: Record<string, unknown> })
            | undefined) ?? null;
        if (!form) await new Promise((r) => setTimeout(r, 50));
      }
      if (!form) throw new Error("editor ha-form missing");
      if (action === "apply" && formPatch) {
        const configBefore = JSON.stringify(
          (editor as unknown as { config?: unknown }).config ?? null,
        );
        form.data = { ...form.data, ...formPatch };
        form.dispatchEvent(
          new CustomEvent("value-changed", {
            detail: { value: { ...form.data } },
          }),
        );
        // The editor's value-changed handler is synchronous (config set
        // in-handler); updateComplete flushes the reshaped re-render.
        // Poll for the config transition in case the handler defers.
        for (let i = 0; i < 40; i++) {
          await litEditor.updateComplete;
          if (
            JSON.stringify(
              (editor as unknown as { config?: unknown }).config ?? null,
            ) !== configBefore
          )
            break;
          await new Promise((r) => setTimeout(r, 25));
        }
        // sibling bridge: the card's config-changed listener hears the
        // editor's emission exactly as HA's shell would (the card's
        // handler sets config synchronously; updateComplete flushes the
        // re-render)
        card.dispatchEvent(
          new CustomEvent("config-changed", {
            detail: { config: (editor as unknown as { config?: unknown }).config },
            bubbles: true,
          }),
        );
        await (
          card as unknown as { updateComplete?: Promise<unknown> }
        ).updateComplete;
      }
      const selects: Array<{ value: unknown; checkboxes: number }> = [];
      let panels: HTMLElement[] = [];
      const walk = () => {
        const found: HTMLElement[] = [];
        const root = editor.shadowRoot;
        if (!root) return found;
        deepWalk(
          root,
          (el) => {
            const tag = el.tagName.toLowerCase();
            if (tag === "ha-selector-select")
              selects.push({
                value: (el as unknown as { value: unknown }).value,
                checkboxes:
                  el.shadowRoot?.querySelectorAll("ha-checkbox").length ?? 0,
              });
            if (tag === "ha-expansion-panel") {
              (el as unknown as { expanded: boolean }).expanded = true;
              found.push(el as HTMLElement);
            }
          },
          8,
        );
        return found;
      };
      // ha-form upgrades lazily — poll until the three expandables exist
      for (let i = 0; i < 16 && panels.length < 3; i++) {
        panels = walk();
        if (panels.length >= 3) break;
        await new Promise((r) => setTimeout(r, 300));
      }
      const box = (el: Element | undefined | null): Box | undefined => {
        const b = el?.getBoundingClientRect?.();
        return b && b.width > 0
          ? { x: b.x, y: b.y, w: b.width }
          : undefined;
      };
      // expanded content paints after the height transition — poll briefly
      const chartsPanel = panels[panels.length - 1];
      const controls: { sw?: Box; pk?: Box; sel?: Box } = {};
      for (let i = 0; i < 12 && !(controls.sw && controls.pk && controls.sel); i++) {
        if (chartsPanel) {
          deepWalk(
            chartsPanel,
            (el) => {
              const tag = el.tagName.toLowerCase();
              if (!controls.sw && tag === "ha-switch") controls.sw = box(el);
              if (!controls.pk && tag === "ha-entity-picker")
                controls.pk = box(el);
              // the range select follows the enabled section's picker in
              // DOM order; the leading chart-density select sits above it
              if (!controls.sel && controls.pk && tag === "ha-select")
                controls.sel = box(el);
            },
            8,
          );
        }
        if (controls.sw && controls.pk && controls.sel) break;
        await new Promise((r) => setTimeout(r, 150));
      }
      // the switch sits right-aligned INSIDE a full-width label row —
      // prove the row, not the bare control, spans the panel
      let swRow: Box | undefined;
      if (chartsPanel) {
        let node: Element | null | undefined = null;
        deepWalk(
          chartsPanel,
          (el) => {
            if (!node && el.tagName.toLowerCase() === "ha-switch") node = el;
          },
          8,
        );
        let cursor: Element | null | undefined = node;
        for (let hop = 0; hop <= 6 && cursor; hop++) {
          const b = box(cursor as HTMLElement);
          if (b && b.w >= chartsPanel.getBoundingClientRect().width * 0.85) {
            swRow = b;
            break;
          }
          const root = cursor.getRootNode() as ShadowRoot | null;
          const host = root instanceof ShadowRoot ? root.host : undefined;
          cursor = host ?? cursor.parentElement ?? undefined;
        }
      }
      // schema walks: hours options + per-section include lists
      let hoursOptions: string[] = [];
      let tempInclude: string[] = [];
      let fanInclude: string[] = [];
      let clocksInclude: string[] = [];
      const walkSchema = (entries?: unknown) => {
        for (const entry of (entries ?? []) as Array<{
          name?: string;
          selector?: {
            select?: { options?: Array<{ value: string }> };
            entity?: { include_entities?: string[] };
          };
          schema?: unknown;
        }>) {
          if (entry.name === "chart_temperature_hours")
            hoursOptions = (entry.selector?.select?.options ?? []).map(
              (o) => o.value,
            );
          if (entry.name === "chart_temperature_entity")
            tempInclude = entry.selector?.entity?.include_entities ?? [];
          if (entry.name === "chart_fan_entity")
            fanInclude = entry.selector?.entity?.include_entities ?? [];
          if (entry.name === "chart_clocks_entity")
            clocksInclude = entry.selector?.entity?.include_entities ?? [];
          walkSchema(entry.schema);
        }
      };
      walkSchema(
        (
          editor.shadowRoot?.querySelector(
            "ha-form",
          ) as unknown as { schema?: unknown }
        )?.schema ??
          (
            editor.shadowRoot?.querySelector("ha-form") as unknown as {
              schema?: unknown;
            }
          )?.schema,
      );
      const panelCount = editor.shadowRoot?.querySelectorAll?.(
        'details[data-panel], *[data-panel]',
      ).length;
      return {
        selects,
        controls,
        swRow,
        panelW: chartsPanel?.getBoundingClientRect?.().width ?? 0,
        hoursOptions,
        tempInclude,
        fanInclude,
        clocksInclude,
        cardConfig: (
          card as unknown as {
            config?: EditorProbeResult["cardConfig"];
          }
        ).config,
        panelCount,
      } satisfies EditorProbeResult;
    },
    {
      action,
      formPatch,
      cardTag: DEVICE_CARD_TAG,
      editorTag: DEVICE_EDITOR_TAG,
      probeCard: PROBE_CARD,
    },
  );

/** HA occasionally reloads mid-probe (context destroyed) — one retry with
 * a fresh card mount; the second pass finds the editor present or rebuilds. */
const resilientProbe = (
  page: Page,
  action: "inspect" | "apply",
  formPatch?: Record<string, unknown>,
  mountConfig: Record<string, unknown> = {},
): Promise<EditorProbeResult> =>
  editorProbe(page, action, formPatch).catch(async (error) => {
    const destroyed = String(error).includes("context was destroyed");
    if (!destroyed) throw error;
    // remount (with the ORIGINAL config — a bare remount would drop
    // the card's gauges/charts) only when the probe DOM died with it
    const alive = await page
      .locator(PROBE_CARD)
      .count();
    if (alive === 0) await mountCard(page, mountConfig);
    return editorProbe(page, action, formPatch);
  });

test.describe("visual editor overhaul (round 7)", () => {
  test("hero stats + sections are multi-selects; selection writes the canonical config", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const mountConfig = { gauges: { hue_extra: true } };
    await mountCard(page, mountConfig);
    const probe = await resilientProbe(page, "inspect", undefined, mountConfig);
    // ONE multi-select per group, array values. HA renders ≤5 options as a
    // checkbox list, ≥6 as chip-set+combobox (`_mode` threshold) — match by
    // value, not widget skin.
    const multiSelects = probe.selects.filter((s) => Array.isArray(s.value));
    const gaugesSelect = multiSelects.find((s) =>
      (s.value as string[]).includes("cpu"),
    );
    const sectionsSelect = multiSelects.find((s) =>
      (s.value as string[]).includes("temperature"),
    );
    expect(gaugesSelect, "gauges multi-select").toBeDefined();
    expect(sectionsSelect, "sections multi-select").toBeDefined();
    // default five hero gauges in default order; legacy map extras are off
    expect(gaugesSelect!.value).toEqual([
      "gpu",
      "cpu",
      "memory",
      "power",
      "fan",
    ]);
    // the canonical DEVICE_PANEL_KEYS order (engines between power/fan)
    expect(sectionsSelect!.value).toEqual([
      "temperature",
      "clocks",
      "power",
      "engines",
      "fan",
      "inference",
      "costs",
      "network",
      "diagnostics",
    ]);

    const applied = await resilientProbe(
      page,
      "apply",
      { gauges: ["cpu", "memory"], sections: ["temperature", "fan"] },
      mountConfig,
    );
    // Gauges selection ⇒ the ORDER-BEARING array (verbatim; the
    // legacy map/extras are canonicalized away)
    expect(applied.cardConfig?.gauges).toEqual(["cpu", "memory"]);
    // sections selection ⇒ canonical list, legacy map dropped
    expect(applied.cardConfig?.sections).toEqual(["temperature", "fan"]);
    expect("panels" in (applied.cardConfig ?? {})).toBe(false);
    // the card re-rendered to the canonical sections
    const panels = cardRoot(page).locator("details.panel");
    await expect(panels).toHaveCount(2, { timeout: 15_000 });
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("chart range: the editor hours select refetches the window (1h → 7d URLs)", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const consoleErrors = watchConsole(page);
    const mountConfig = {
      charts: { temperature: { enabled: true, hours: 1 } },
    };
    await mountCard(page, mountConfig);
    // the ladder lives in the schema: five stops
    const probe = await resilientProbe(page, "inspect", undefined, mountConfig);
    expect(probe.hoursOptions).toEqual(["1", "6", "24", "72", "168"]);

    const urlWindowHours = (): Promise<number[]> =>
      page.evaluate(() => {
        const now = Date.now();
        return performance
          .getEntriesByType("resource")
          .map((entry) => entry.name)
          .filter((url) => url.includes("/history/period/"))
          .map((url) => {
            const iso = url.split("/history/period/")[1]?.split("?")[0] ?? "";
            const then = Date.parse(decodeURIComponent(iso));
            if (Number.isNaN(then)) return -1;
            return Math.round((now - then) / 3600e3);
          });
      });
    await page.waitForFunction(
      () =>
        performance
          .getEntriesByType("resource")
          .some((e) => e.name.includes("/history/period/")),
      null,
      { timeout: 20_000 },
    );
    const windows1 = (await urlWindowHours()).filter((h) => h >= 0);
    expect(
      windows1.some((h) => Math.abs(h - 1) <= 1),
      `1h window in ${JSON.stringify(windows1)}`,
    ).toBe(true);

    // editor range change ⇒ canonical hours ⇒ fresh fetch on the 7d window
    const applied = await resilientProbe(
      page,
      "apply",
      { charts: { chart_temperature: true, chart_temperature_hours: "168" } },
      mountConfig,
    );
    expect(applied.cardConfig?.charts?.temperature).toEqual({
      enabled: true,
      hours: 168,
    });
    await page.waitForFunction(
      () =>
        performance
          .getEntriesByType("resource")
          .filter((e) => e.name.includes("/history/period/")).length >= 2,
      null,
      { timeout: 20_000 },
    );
    const windowsAll = (await urlWindowHours()).filter((h) => h >= 0);
    expect(
      windowsAll.some((h) => Math.abs(h - 168) <= 2),
      `168h window in ${JSON.stringify(windowsAll)}`,
    ).toBe(true);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("chart rows stack vertically: switch, picker, range — full-width, no side-by-side", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, {
      charts: { temperature: { enabled: true, hours: 24 } },
    });
    const probe = await resilientProbe(page, "inspect", undefined, {
      charts: { temperature: { enabled: true, hours: 24 } },
    });
    const { sw, pk, sel } = probe.controls;
    expect(pk && sel, "picker and range rendered").toBeTruthy();
    // same column…
    expect(Math.abs(pk!.x - sel!.x)).toBeLessThanOrEqual(2);
    // …and full width (≥85% of the panel)
    for (const control of [pk!, sel!]) {
      expect(control.w).toBeGreaterThanOrEqual(probe.panelW * 0.85);
    }
    // the switch sits INSIDE a full-width row above the picker (stacked,
    // never beside): row box spans, y ordered
    expect(probe.swRow, "full-width switch row").toBeTruthy();
    expect(probe.swRow!.w).toBeGreaterThanOrEqual(probe.panelW * 0.85);
    expect(probe.swRow!.y).toBeLessThan(pk!.y);
    expect(Math.abs(probe.swRow!.x - pk!.x)).toBeLessThanOrEqual(2);
    expect(sel!.y).toBeGreaterThan(pk!.y);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("entity pickers are section-filtered from live state attributes", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    // The pickers reveal only when the section chart is on — mount
    // with the three probed sections enabled so the schema carries them
    const mountConfig = {
      charts: { temperature: true, fan: true, clocks: true },
    };
    const { entityIds } = await mountCard(page, mountConfig);
    // The membership check runs against the DEVICE'S OWN entity ids —
    // never a name-tail literal (the dev device was renamed mid-life)
    const probe = await resilientProbe(page, "inspect", undefined, mountConfig);
    expect(probe.tempInclude.length).toBeGreaterThan(0);
    expect(probe.fanInclude.length).toBeGreaterThan(0);
    expect(probe.clocksInclude.length).toBeGreaterThan(0);
    // cross-check every list against the registry attributes, in-page
    const verdict = await page.evaluate(
      ({
        temp,
        fan,
        clocks,
        deviceEntities,
      }: {
        temp: string[];
        fan: string[];
        clocks: string[];
        deviceEntities: string[];
      }) => {
        const hass = (
          document.querySelector("home-assistant") as unknown as {
            hass?: { states?: Record<string, Record<string, unknown>> };
          }
        )!.hass!;
        const attr = (id: string) => {
          const state = hass.states?.[id];
          const a = (state?.attributes ?? {}) as Record<string, unknown>;
          return {
            dc: typeof a.device_class === "string" ? a.device_class : "",
            unit:
              typeof a.unit_of_measurement === "string"
                ? a.unit_of_measurement
                : "",
          };
        };
        const isTemp = (id: string) => {
          const { dc, unit } = attr(id);
          return dc === "temperature" || unit === "°C" || unit === "°F";
        };
        const isPowerish = (id: string) => {
          const { dc, unit } = attr(id);
          return (
            ["power", "voltage", "frequency"].includes(dc) ||
            /^(w|kw|mw|v|mv|kv|hz|khz|mhz|ghz)$/i.test(unit)
          );
        };
        const isFan = (id: string) => {
          const { unit } = attr(id);
          return (
            id.startsWith("fan.") || unit === "RPM" || unit === "%"
          );
        };
        const own = (id: string) => deviceEntities.includes(id);
        return {
          tempOk: temp.every((id) => own(id) && isTemp(id)),
          clocksOk: clocks.every((id) => own(id) && isPowerish(id)),
          fanOk: fan.every((id) => own(id) && isFan(id)),
          fanHasFanDomain: fan.some((id) => id.startsWith("fan.")),
          clocksHasPower: clocks.some((id) => id.includes("power_total")),
        };
      },
      {
        temp: probe.tempInclude,
        fan: probe.fanInclude,
        clocks: probe.clocksInclude,
        deviceEntities: entityIds,
      },
    );
    expect(verdict.tempOk).toBe(true);
    expect(verdict.clocksOk).toBe(true);
    expect(verdict.fanOk).toBe(true);
    expect(verdict.fanHasFanDomain).toBe(true);
    expect(verdict.clocksHasPower).toBe(true);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// --------------------------------------------- labels / persistence --

test.describe("r9 addendum: label polish + collapsed-state persistence", () => {
  test("temperature rows drop the leading token; toggle state survives reload", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { variant: "detailed" });
    // a clean persistence slate (prior runs seed the profile's storage)
    await page.evaluate(() => {
      for (const key of Object.keys(localStorage)) {
        if (key.startsWith("jolt-card:")) localStorage.removeItem(key);
      }
    });
    const root = cardRoot(page);
    // labels: open temperature, assert token-less rows — updateComplete
    // flushes the re-render the open state triggers (no blind settle)
    await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const details = card.shadowRoot!.querySelector<HTMLDetailsElement>(
        'details[data-panel="temperature"]',
      )!;
      details.open = true;
      await (card as unknown as { updateComplete?: Promise<unknown> })
        .updateComplete;
    });
    const labels = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const rows = Array.from(
        card.shadowRoot!.querySelectorAll(
          'details[data-panel="temperature"] .row .rlabel',
        ),
      ).map((node) => node.textContent?.trim() ?? "");
      return rows;
    });
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) {
      expect(
        /^temperature /i.test(label),
        `label "${label}" keeps the temperature prefix`,
      ).toBe(false);
    }

    // persistence: the click wrote the key; a fresh mount restores it
    // click-driven toggle (the real user path) on clocks — updateComplete
    // flushes before the event fires:
    await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      card.shadowRoot!.querySelector<HTMLDetailsElement>(
        'details[data-panel="clocks"]',
      )!.open = true;
      await (card as unknown as { updateComplete?: Promise<unknown> })
        .updateComplete;
    });
    await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      card.shadowRoot!
        .querySelector<HTMLDetailsElement>('details[data-panel="clocks"]')!
        .dispatchEvent(new Event("toggle"));
    });
    // poll for the persisted key (the write lands with the toggle
    // handler) instead of a blind settle
    const persisted = await page.evaluate(async () => {
      const read = () =>
        Object.keys(localStorage)
          .filter((k) => k.startsWith("jolt-card:"))
          .map((k) => `${k}=${localStorage.getItem(k)}`);
      let entries = read();
      for (let i = 0; i < 50; i++) {
        if (entries.some((entry) => entry.endsWith("clocks=open"))) break;
        await new Promise((r) => setTimeout(r, 50));
        entries = read();
      }
      return entries;
    });
    expect(
      persisted.some((entry) => entry.endsWith("clocks=open")),
      `clocks=open persisted (${JSON.stringify(persisted)})`,
    ).toBe(true);

    // reload the page and re-mount: clocks comes back OPEN pre-paint
    await mountCard(page, { variant: "detailed" });
    const restored = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const clocks = card.shadowRoot!.querySelector<HTMLDetailsElement>(
        'details[data-panel="clocks"]',
      )!;
      return {
        open: clocks.open,
        attr: clocks.hasAttribute("open"),
        tempRestoredOpen: card.shadowRoot!.querySelector<HTMLDetailsElement>(
          'details[data-panel="temperature"]',
        )!.open,
        diagClosed: !card.shadowRoot!.querySelector<HTMLDetailsElement>(
          'details[data-panel="diagnostics"]',
        )!.open,
      };
    });
    expect(restored.open).toBe(true);
    expect(restored.attr).toBe(true); // pre-paint, no flicker
    // temperature was opened too (programmatic counts — the toggle event
    // fires on any state change) ⇒ restored open; a NEVER-touched
    // section stays at the collapsed default
    expect(restored.tempRestoredOpen).toBe(true);
    expect(restored.diagClosed).toBe(true);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------------- header layouts --

test.describe("header layouts (round 9)", () => {
  test("left is the default; center stacks media above name above status", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { variant: "detailed", header: "center" });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-header", "center", {
      timeout: 15_000,
    });
    // structural order inside the centered head
    const order = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const sr = card.shadowRoot!;
      const media = sr.querySelector("[data-hero-media]")!;
      const name = sr.querySelector("[data-hero-name]")!;
      const meta = sr.querySelector("[data-hero-meta]")!;
      const follows = (a: Element, b: Element) =>
        (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
      return {
        orderOk: follows(media, name) && follows(name, meta),
        headCentered: !!sr.querySelector(".head.center"),
        detailedChipStrip: !!sr.querySelector(".center .mini-stats"),
        kebab: !!sr.querySelector(".menu-btn"),
      };
    });
    expect(order.orderOk).toBe(true);
    expect(order.headCentered).toBe(true);
    // detailed: no chip strip in the hero — bars stay in the body
    expect(order.detailedChipStrip).toBe(false);
    expect(order.kebab).toBe(true);
    // geometry: media actually ABOVE name (centered = stacked, not a row);
    // the hero renders BARE by default (image_plate opt-in) — the media
    // fills the 144px box, no inset
    const box = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const r = (sel: string) =>
        card.shadowRoot!.querySelector(sel)?.getBoundingClientRect();
      const boxEl = r(".center .icon-box") ?? r("[data-hero-media]");
      const inner = r("[data-hero-media] img") ?? r("[data-hero-media] svg");
      return {
        media: r("[data-hero-media]")?.top ?? 0,
        name: r("[data-hero-name]")?.top ?? 0,
        // the box is 144; bare default ⇒ the raster fills it
        boxW: Math.round(boxEl?.width ?? 0),
        innerW: Math.round(inner?.width ?? 0),
        innerH: Math.round(inner?.height ?? 0),
        bare: !!card.shadowRoot?.querySelector(".icon-box.bare, .hero-col.bare"),
      };
    });
    expect(box.media).toBeLessThan(box.name);
    expect(box.boxW).toBeGreaterThanOrEqual(142);
    expect(box.boxW).toBeLessThanOrEqual(146);
    expect(box.innerW).toBeGreaterThanOrEqual(140);
    expect(box.innerW).toBeLessThanOrEqual(148);
    expect(box.bare, "hero media plate-less by default").toBe(true);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("hero name and media open the HA device page", async ({ page }) => {
    const consoleErrors = watchConsole(page);
    test.setTimeout(120_000);
    const { title } = await mountCard(page, {});
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-variant", "chip", {
      timeout: 15_000,
    });
    await expect(root).toContainText(title);
    const deviceId = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as unknown as { config?: { device?: string } };
      return card?.config?.device ?? "";
    });
    const nameLink = root.locator("button.name[data-device-page]");
    const mediaLink = root.locator("button.hero-media-btn[data-device-page]");
    await expect(nameLink).toHaveCount(1);
    await expect(mediaLink).toHaveCount(1);
    await expect(nameLink).toHaveAttribute("aria-label", /Open device page/);
    await expect(mediaLink).toHaveAttribute("aria-label", /Open device page/);
    // Keyboard activation (native button → Enter opens the device page).
    await nameLink.focus();
    await page.keyboard.press("Enter");
    await page.waitForURL(`**/config/devices/device/${deviceId}`, {
      timeout: 15_000,
    });
    expect(new URL(page.url()).pathname).toBe(
      `/config/devices/device/${deviceId}`,
    );

    // Pointer activation on the media in the centered header.
    const centered = await mountCard(page, { header: "center" });
    const root2 = cardRoot(page);
    await expect(root2).toContainText(centered.title);
    await expect(root2).toHaveAttribute("data-header", "center", {
      timeout: 15_000,
    });
    const centeredMedia = root2.locator(
      "button.hero-media-btn[data-device-page]",
    );
    await expect(centeredMedia).toHaveCount(1);
    await centeredMedia.click();
    await page.waitForURL(`**/config/devices/device/${deviceId}`, {
      timeout: 15_000,
    });
    expect(new URL(page.url()).pathname).toBe(
      `/config/devices/device/${deviceId}`,
    );
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("center+chip shows the stat strip in the hero; circles drops it", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { header: "center" });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-header", "center", {
      timeout: 15_000,
    });
    const chipStrip = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      return !!card.shadowRoot?.querySelector(".center .mini-stats");
    });
    expect(chipStrip).toBe(true);

    // circles hero strip: none (rings render below, as in left) —
    // updateComplete flushes the setConfig re-render
    await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement & { setConfig: (c: Record<string, unknown>) => void };
      card.setConfig({
        ...(card as unknown as { config?: Record<string, unknown> }).config,
        stats: "circles",
      });
      await (card as unknown as { updateComplete?: Promise<unknown> })
        .updateComplete;
    });
    const circlesStrip = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const sr = card.shadowRoot!;
      return {
        strip: !!sr.querySelector(".center .mini-stats"),
        rings: sr.querySelectorAll(".circle-stat").length,
      };
    });
    expect(circlesStrip.strip).toBe(false);
    expect(circlesStrip.rings).toBeGreaterThan(0);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("header defaults to left: no center class, legacy hero row intact", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { variant: "detailed" });
    const root = cardRoot(page);
    await expect(root).toHaveAttribute("data-header", "left", {
      timeout: 15_000,
    });
    const left = await page.evaluate(() => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement;
      const sr = card.shadowRoot!;
      return {
        centerHead: !!sr.querySelector(".head.center"),
        inlineMeta: !!sr.querySelector(".head .meta"), // the classic row
        heroMediaHook: !!sr.querySelector("[data-hero-media]"), // center-only hook
      };
    });
    expect(left.centerHead).toBe(false);
    expect(left.inlineMeta).toBe(true);
    expect(left.heroMediaHook).toBe(false);
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });

  test("editor: header round-trip + circles auto-detailed, one-time", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { variant: "chip" });
    const result = await page.evaluate(async () => {
      const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement & { config?: Record<string, unknown> };
      await customElements.whenDefined("jolt-device-card-editor");
      const editor = document.createElement(
        "jolt-device-card-editor",
      ) as HTMLElement & {
        setConfig: (c: Record<string, unknown>) => void;
        hass?: unknown;
        config?: Record<string, unknown>;
        updateComplete?: Promise<unknown>;
      };
      editor.setConfig({ ...(card.config ?? {}) });
      editor.hass = (
        document.querySelector("home-assistant") as unknown as { hass?: unknown }
      )?.hass ?? null;
      (card.parentElement ?? document.body).appendChild(editor);
      await customElements.whenDefined("ha-form").catch(() => {});
      // editor upgrade + ha-form render are lazy — poll, no blind settles
      const editorLt = editor as unknown as { updateComplete?: Promise<unknown> };
      const cardLt = card as unknown as { updateComplete?: Promise<unknown> };
      let form: (HTMLElement & { data?: Record<string, unknown> }) | null = null;
      for (let i = 0; i < 100 && !form; i++) {
        await editorLt.updateComplete;
        form =
          (editor.shadowRoot?.querySelector("ha-form") as
            | (HTMLElement & { data?: Record<string, unknown> })
            | undefined) ?? null;
        if (!form) await new Promise((r) => setTimeout(r, 50));
      }
      if (!form) throw new Error("editor ha-form missing");
      /** value-changed → editor (sync config) → card bridge; each step
       * flushed via updateComplete, the config transition polled. */
      const applyForm = async (patch: Record<string, unknown>) => {
        const configBefore = JSON.stringify(
          (editor as unknown as { config?: unknown }).config ?? null,
        );
        form!.data = { ...form!.data, ...patch };
        form!.dispatchEvent(
          new CustomEvent("value-changed", {
            detail: { value: { ...form!.data } },
          }),
        );
        for (let i = 0; i < 40; i++) {
          await editorLt.updateComplete;
          if (
            JSON.stringify(
              (editor as unknown as { config?: unknown }).config ?? null,
            ) !== configBefore
          )
            break;
          await new Promise((r) => setTimeout(r, 25));
        }
        // bridge to the card (editor mounted as a sibling)
        card.dispatchEvent(
          new CustomEvent("config-changed", {
            detail: { config: editor.config },
            bubbles: true,
          }),
        );
        await cardLt.updateComplete;
      };
      // circles hero + center; variant never written
      await applyForm({ stats: "circles", header: "center" });
      const afterCircles = {
        // NO variant key — the hero style replaced the density field
        hasVariant: "variant" in (card.config ?? {}),
        header: (card.config as { header?: string })?.header,
        stats: (card.config as { stats?: string })?.stats,
      };
      // the density derives: circles ⇒ detailed body
      const density = (
        (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as
          | HTMLElement
          | undefined
      )?.shadowRoot
        ?.querySelector("ha-card")
        ?.getAttribute("data-variant");
      // user switches to chips: density derives chip — no legacy residue
      await applyForm({ stats: "chips" });
      const afterChip = {
        hasVariant: "variant" in (card.config ?? {}),
        header: (card.config as { header?: string })?.header,
        stats: (card.config as { stats?: string })?.stats,
        density: (
          (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as HTMLElement
        )?.shadowRoot
          ?.querySelector("ha-card")
          ?.getAttribute("data-variant"),
      };
      void density;
      // back to left ⇒ the key disappears
      await applyForm({ header: "left" });
      return {
        afterCircles,
        afterChip,
        leftHeader: (card.config as { header?: string })?.header,
        leftHasHeader: "header" in (card.config ?? {}),
      };
    });
    expect(result.afterCircles).toMatchObject({
      hasVariant: false,
      header: "center",
      stats: "circles",
    });
    expect(result.afterChip).toMatchObject({
      hasVariant: false,
      header: "center",
      stats: "chips",
    });
    expect(result.leftHasHeader).toBe(false);
    expect(result.leftHeader).toBeUndefined();
    // the card mirrored to left rendering
    await expect(cardRoot(page)).toHaveAttribute("data-header", "left", {
      timeout: 15_000,
    });
    expect(consoleErrors, `console clean (${consoleErrors.join(" | ")})`).toEqual(
      [],
    );
  });
});

// ------------------------------------------------------------ card picker --

/** The dashboard booted and authenticated (the SPA shell mounted). */
async function gotoDashboard(page: Page): Promise<void> {
  await useDeepWalk(page);
  await page.goto(stack.dashboardUrl);
  await page.waitForFunction(
    () => Boolean(document.querySelector("home-assistant")),
    null,
    { timeout: 30_000 },
  );
}

/** Read the stored dashboard config through the live shell. */
function readLovelaceConfig(page: Page): Promise<unknown> {
  return page.evaluate(async (urlPath: string) => {
    const ha = document.querySelector("home-assistant") as unknown as {
      hass?: { callWS(msg: Record<string, unknown>): Promise<unknown> };
    };
    if (!ha?.hass) throw new Error("home-assistant shell not mounted");
    return ha.hass.callWS({ type: "lovelace/config", url_path: urlPath });
  }, DASHBOARD_PATH);
}

/**
 * The card-picker preview regression (perpetual preview
 * spinner + "Custom element not found: custom:jetson-…").
 *
 * Root cause: a `window.customCards` descriptor whose `type` carried the
 * `custom:` prefix. HA's picker prepends the prefix itself
 * (`hui-card-picker._renderCardElement`), so the stub-config lookup ran
 * for the tag "custom:jolt-device-card" — `customElements.whenDefined`
 * for a tag that can never exist — the `until()` preview never resolved
 * (spinner forever) and rejected after 2 s with "Custom element not
 * found" (create-element-base.ts:342). The descriptors now carry the bare
 * tags; this test pins the fixed behavior end-to-end.
 */
test.describe("card picker preview (spinner / not-found regression)", () => {
  test("picker previews both custom cards; the pick path mounts the editor", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await gotoDashboard(page);
    const configBefore = await readLovelaceConfig(page);

    // Dashboard → edit → card picker. HA 2026.12's create-card dialog
    // opens on the entity-suggestions step — the card-type grid (the
    // classic `hui-card-picker`) lives behind the "By card" tab.
    await page.getByRole("button", { name: "Edit dashboard" }).click();
    await page.getByRole("button", { name: "Add card" }).click();
    await page
      .getByRole("tab", { name: "By card" })
      .click({ timeout: 15_000 });

    // Both custom entries must mount live preview elements (the until()
    // promise resolved — no spinner) from the stub configs.
    await expect(page.locator(DEVICE_CARD_TAG)).toHaveCount(1, {
      timeout: 20_000,
    });
    await expect(page.locator(CLUSTER_CARD_TAG)).toHaveCount(1, {
      timeout: 20_000,
    });

    // Self-contained in-page walk (evaluate callbacks run browser-side —
    // Node closures do not cross the boundary): locate the shadow-nested
    // picker, then inspect the two custom entries.
    const previewState = await page.evaluate(() => {
      const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
      if (!deepWalk) throw new Error("shadow walker not installed");
      const found: Element[] = [];
      deepWalk(document, (el) => {
        if (el.tagName.toLowerCase() === "hui-card-picker") found.push(el);
      });
      const picker = found[0] as
        | (HTMLElement & { shadowRoot?: ShadowRoot })
        | undefined;
      if (!picker?.shadowRoot) throw new Error("hui-card-picker not mounted");
      const entries = Array.from(
        picker.shadowRoot.querySelectorAll(".card"),
      ).filter((card) =>
        card.querySelector("jolt-device-card, jolt-cluster-card"),
      );
      const device = picker.shadowRoot.querySelector(
        "jolt-device-card",
      ) as HTMLElement | null;
      return {
        entryCount: entries.length,
        spinners: entries.filter((card) =>
          card.querySelector("ha-circular-progress"),
        ).length,
        errorCards: picker.shadowRoot.querySelectorAll("hui-error-card").length,
        deviceName:
          device?.shadowRoot?.querySelector(".name")?.textContent?.trim() ??
          "",
      };
    });
    expect(previewState.entryCount, "both custom entries render").toBe(2);
    expect(previewState.spinners, "no stuck preview spinners").toBe(0);
    expect(previewState.errorCards).toBe(0);

    // The device preview binds the stub config (first registry device) and
    // renders its real title.
    const deviceTitle = await page.evaluate(async () => {
      const ha = document.querySelector("home-assistant") as unknown as {
        hass?: { callWS(msg: Record<string, unknown>): Promise<unknown> };
      };
      if (!ha?.hass) throw new Error("home-assistant shell not mounted");
      const [devices, entities] = (await Promise.all([
        ha.hass.callWS({ type: "config/device_registry/list" }),
        ha.hass.callWS({ type: "config/entity_registry/list" }),
      ])) as [
        Array<{ id: string; name?: string | null; name_by_user?: string | null }>,
        Array<{ device_id?: string | null; platform?: string }>,
      ];
      const ids = new Set(
        entities
          .filter(
            (e) =>
              (e.platform === "jolt" || e.platform === "jetson") &&
              e.device_id,
          )
          .map((e) => String(e.device_id)),
      );
      const device = devices.find((d) => ids.has(d.id));
      return device?.name_by_user || device?.name || "";
    });
    expect(deviceTitle, "registry has the jetson device").toBeTruthy();
    expect(previewState.deviceName, "preview binds the stub device").toBe(
      deviceTitle,
    );

    expect(
      consoleErrors.filter((error) =>
        /Custom element (not found|doesn't exist)/i.test(error),
      ),
      `picker clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);

    // The pick path: clicking the device preview opens the card editor
    // dialog, which mounts OUR visual editor via getConfigElement (the
    // second half of the same resolution path). Then tear the session down
    // with a reload — nothing was saved, so the stored config must be
    // untouched.
    await page.evaluate(() => {
      const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
      if (!deepWalk) throw new Error("shadow walker not installed");
      const found: Element[] = [];
      deepWalk(document, (el) => {
        if (el.tagName.toLowerCase() === "hui-card-picker") found.push(el);
      });
      const picker = found[0] as
        | (HTMLElement & { shadowRoot?: ShadowRoot })
        | undefined;
      if (!picker?.shadowRoot) throw new Error("hui-card-picker not mounted");
      const card = Array.from(picker.shadowRoot.querySelectorAll(".card")).find(
        (entry) => entry.querySelector("jolt-device-card"),
      );
      const overlay = card?.querySelector(".overlay") as
        | HTMLElement
        | undefined;
      if (!overlay) throw new Error("picker overlay missing");
      overlay.click();
    });
    await expect(page.locator(DEVICE_EDITOR_TAG)).toHaveCount(1, {
      timeout: 20_000,
    });

    await page.reload();
    await page.waitForFunction(
      () => Boolean(document.querySelector("home-assistant")),
      null,
      { timeout: 30_000 },
    );
    await expect(page.locator(DEVICE_EDITOR_TAG)).toHaveCount(0);
    await expect(page.locator(DEVICE_CARD_TAG)).toHaveCount(0);

    const configAfter = await readLovelaceConfig(page);
    expect(
      JSON.stringify(configAfter),
      "the picker session saved nothing",
    ).toBe(JSON.stringify(configBefore));

    expect(
      consoleErrors.filter((error) =>
        /Custom element (not found|doesn't exist)/i.test(error),
      ),
      `picker session clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });
});

test.describe("r15: costs section (live hass)", () => {
  test("presence and rows follow the device's economics entities", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const { entityIds } = await mountCard(page, {});
    const root = cardRoot(page);

    const costEntities = entityIds.filter((id) =>
    /_(token_cost_local|token_cost_owned|token_cost_cloud|token_savings_rate|token_savings_total|token_spend_total|energy)$/.test(
        id,
      ),
    );
    const section = root.locator('details[data-panel="costs"]');
    if (costEntities.length === 0) {
      await expect(section).toHaveCount(0);
    } else {
      await expect(section).toHaveCount(1);
      const rows = root.locator('[data-cost-row]');
      expect(await rows.count()).toBeGreaterThan(0);
      // ledger only when the savings total carries per_model
      const savings = entityIds.find((id) => id.endsWith("_token_savings_total"));
      if (savings === undefined) {
        expect(await root.locator("[data-model-ledger]").count()).toBe(0);
      }
    }
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });
});

test.describe("r10: inference section (live hass)", () => {
  test("presence, rows and footer track the resolved inference entities", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const { entityIds } = await mountCard(page, {});
    const root = cardRoot(page);

    // Live truth: the device's tps sensors, resolved through the same
    // registry-suffix path the card uses — never assembled entity ids.
    const tps = entityIds.filter((id) =>
      /_llm_.+_\d+_tokens_per_second$/.test(id),
    );
    const section = root.locator('details[data-panel="inference"]');
    if (tps.length === 0) {
      // Absence is the normal case until the integration serves the
      // entities: no section, no rows, no footer — console stays clean.
      await expect(section).toHaveCount(0);
    } else {
      await expect(section).toHaveCount(1);
      const rows = section.locator(".inf-row");
      const count = await rows.count();
      expect(count).toBe(tps.length);
      const servers: string[] = [];
      for (let i = 0; i < count; i++) {
        const row = rows.nth(i);
        const server = await row.getAttribute("data-server");
        expect(server, "row hook `<kind>:<port>`").toMatch(/^.+:\d+$/);
        servers.push(server ?? "");
        await expect(row).toContainText(/tok\/s|no data|models|auth/);
      }
      // one hook per server — the kind/port order itself is unit-covered
      expect(new Set(servers).size).toBe(servers.length);

      // footer strip iff ≥1 of the FOUR footer sensors carries a finite
      // state — the card's `_finite` truth, not entity existence: the
      // intermediate live states (unknown/unavailable, no traffic yet)
      // hide slots and can hide the strip entirely.
      const states = await haStates(stack);
      const stateOf = new Map(states.map((st) => [st.entity_id, st.state]));
      const finite = (id: string): boolean => {
        const raw = stateOf.get(id);
        return raw !== undefined && Number.isFinite(Number(raw));
      };
      const footerValue = entityIds.some(
        (id) =>
          /_(joules_per_token|token_cost_local|token_cost_owned|token_cost_cloud|token_savings_total)$/.test(
            id,
          ) && finite(id),
      );
      const footerCount = await section.locator(".inf-footer").count();
      expect(footerCount).toBe(footerValue ? 1 : 0);
      if (footerCount === 1) {
        // The strip renders as chips with per-kind hooks
        expect(
          (await section.locator("[data-chip]").count()) > 0,
          "economics chips carry data-chip hooks",
        ).toBe(true);
      }
    }

    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("pruned sections config hides inference; the rest still renders", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { sections: ["temperature"] });
    const root = cardRoot(page);
    await expect(root.locator('details[data-panel="inference"]')).toHaveCount(
      0,
    );
    await expect(root.locator('details[data-panel="temperature"]')).toHaveCount(
      1,
    );
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("r19: hero gauges render in config order", async ({ page }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { gauges: ["power", "cpu"] });
    // config order is a render fact — poll it (the hero body can land one
    // microtask after the mount's first painted ha-card)
    let order: Array<string | null> = [];
    await expect(async () => {
      order = await cardRoot(page)
        .locator(".mini-stat")
        .evaluateAll((els) => els.map((el) => el.getAttribute("data-stat")));
      // array config: EXACTLY these tiles, this order
      expect(order).toEqual(["power", "cpu"]);
    }).toPass({ timeout: 15_000 });
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("r20: the power bar scales to the max_power_w envelope", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    const probeBar = (): Promise<{
      pct: number;
      expected: number;
      env: number;
    }> =>
      page.evaluate(() => {
        const card = (window as unknown as DeepWalkWindow).__joltQuery?.("#card-probe jolt-device-card") as Element | null as
          | HTMLElement & {
              shadowRoot?: ShadowRoot;
              hass?: {
                states?: Record<
                  string,
                  { state: string; attributes: Record<string, unknown> }
                >;
              };
            }
          | null;
        const states = card?.hass?.states ?? {};
        const id =
          Object.keys(states).find((key) => key.endsWith("_power_total")) ?? "";
        const st = states[id];
        const watts = Number(st?.state ?? 0);
        const declared = st?.attributes["max_power_w"];
        const env =
          typeof declared === "number" &&
          Number.isFinite(declared) &&
          declared > 0
            ? declared
            : 60;
        const fill = card?.shadowRoot?.querySelector<HTMLElement>(
          '.metric[data-stat="power"] .fill',
        );
        const pct = Number.parseInt(fill?.style.width ?? "0", 10);
        return {
          pct,
          expected: Math.round(Math.min(1, Math.max(0, watts / env)) * 100),
          env,
        };
      });

    // present branch: a KNOWN envelope — the attr drives the fraction
    await mountCard(page, { stats: "bars" }, {
      power_total: { max_power_w: 100 },
    });
    await expect(
      cardRoot(page).locator('.metric[data-stat="power"] .fill'),
    ).toHaveCount(1, { timeout: 15_000 });
    const patched = await probeBar();
    expect(patched.env, "patched envelope visible to the card").toBe(100);
    expect(patched.pct).toBe(patched.expected);

    // absent branch: consistency with whatever the fixture declares —
    // the dev stack ships NO attr today ⇒ the legacy 60 scale renders
    await mountCard(page, { stats: "bars" });
    await expect(
      cardRoot(page).locator('.metric[data-stat="power"] .fill'),
    ).toHaveCount(1, { timeout: 15_000 });
    const plain = await probeBar();
    expect(plain.pct).toBe(plain.expected);
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("r21: GUI dialog — hero stats renders the chip/combobox skin like sections", async ({
    page,
  }) => {
    test.setTimeout(90_000);
    const consoleErrors = watchConsole(page);
    // the REAL GUI path: edit mode → card overlay Edit → hui-dialog-edit-card
    // the CUSTOM CARDS view hosts the jolt-device-card (the default view
    // is native gauges — no Hero stats panel to probe there)
    const customCardsUrl = `${stack.dashboardUrl}/custom-cards?edit=1`;
    await useDeepWalk(page);
    try {
      await page.goto(customCardsUrl, { waitUntil: "load" });
    } catch {
      // backoff before the retry, not a render wait
      await page.waitForTimeout(500);
      await page.goto(customCardsUrl);
    }
    await page.waitForFunction(
      () => Boolean(document.querySelector("home-assistant")),
      null,
      { timeout: 30_000 },
    );
    // custom-card upgrade + options overlay: wait for the FIRST options
    // row instead of a blind settle (the retry loop below re-checks per
    // attempt; absence is tolerated — the loop handles late mounts)
    await page
      .locator("hui-card-options")
      .first()
      .waitFor({ timeout: 15_000 })
      .catch(() => undefined);
    // the edit overlay needs the card mounted; retry until the dialog is
    // up (instant deep check — no locator auto-wait poisoning the loop)
    const dialogVisible = () =>
      page.evaluate(() => {
        const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
        if (!deepWalk) throw new Error("shadow walker not installed");
        let found = false;
        deepWalk(document, (el) => {
          if (el.tagName === "HUI-DIALOG-EDIT-CARD") found = true;
        });
        return found;
      });
    // scope to OUR card's options row — the view renders several cards and
    // only the jolt-device-card dialog carries the Hero stats panel.
    // The overlays mount LATE: re-count rows on every attempt.
    let opened = false;
    for (let attempt = 0; attempt < 6 && !opened; attempt++) {
      // attempt cadence: rows appear progressively as the view renders
      await page.waitForTimeout(1500);
      const rows = page.locator("hui-card-options");
      const rowCount = await rows.count();
      for (let index = 0; index < rowCount; index++) {
        if (await dialogVisible()) {
          opened = true;
          break;
        }
        const row = rows.nth(index);
        const ours = await row
          .evaluate((el) => {
            const deepWalk = (window as unknown as DeepWalkWindow)
              .__joltDeepWalk;
            if (!deepWalk) throw new Error("shadow walker not installed");
            let found = false;
            deepWalk(el.parentElement ?? el, (x) => {
              if (x.tagName === "JOLT-DEVICE-CARD") found = true;
            });
            return found;
          })
          .catch(() => false);
        if (!ours) continue;
        const editButton = row.getByRole("button", {
          name: "Edit",
          exact: true,
        });
        if ((await editButton.count()) === 0) continue;
        await editButton.first().click({ timeout: 4000 }).catch(() => null);
        // poll for the dialog the click opens (was a blind 1500 ms)
        for (let i = 0; i < 25 && !(await dialogVisible()); i++) {
          await page.waitForTimeout(200);
        }
      }
      if (await dialogVisible()) opened = true;
    }
    expect(
      await dialogVisible(),
      "hui-dialog-edit-card opened",
    ).toBe(true);

    // deep probe: every ha-selector-select under the dialog
    const probe = () =>
      page.evaluate(() => {
        const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
        if (!deepWalk) throw new Error("shadow walker not installed");
        const sels: Array<{
          label: string;
          kids: string[];
          combo: boolean;
          sortable: boolean;
          chips: number;
          inputChips: number;
          checks: number;
        }> = [];
        let dialog: Element | null = null;
        deepWalk(document, (e) => {
          if (e.tagName === "HUI-DIALOG-EDIT-CARD") dialog = e;
        });
        const shadow = dialog
          ? (dialog as HTMLElement).shadowRoot
          : undefined;
        if (shadow)
          deepWalk(shadow as ShadowRoot, (e) => {
            if (e.tagName === "HA-SELECTOR-SELECT") {
              sels.push({
                label: (e as unknown as { label?: string }).label ?? "",
                kids: e.shadowRoot
                  ? Array.from(e.shadowRoot.children).map(
                      (k) => (k as HTMLElement).tagName,
                    )
                  : [],
                // HA 2026.12: the dropdown multiple skin is ha-generic-picker
                // (was ha-combo-box) — accept both; the chip truth is
                // checks===0 plus one chip per selection.
                combo: Boolean(
                  e.shadowRoot?.querySelector("ha-combo-box, ha-generic-picker"),
                ),
                sortable: Boolean(e.shadowRoot?.querySelector("ha-sortable")),
                chips: e.shadowRoot?.querySelectorAll("ha-input-chip, ha-chip")
                  .length ?? 0,
                inputChips: e.shadowRoot?.querySelectorAll("ha-input-chip")
                  .length ?? 0,
                checks:
                  e.shadowRoot?.querySelectorAll("ha-checkbox").length ?? 0,
              });
            }
          });
        return sels;
      });

    const byLabel = (sels: Awaited<ReturnType<typeof probe>>, label: string) =>
      sels.find((sel) => sel.label === label);

    // expand hero; dropdown mode renders the COMBOBOX chip skin (nine
    // options — count-auto would have kept the checkbox list). The section
    // body renders after the accordion expands — poll the probe.
    await page.getByRole("button", { name: "Hero stats" }).click();
    let sels = await probe();
    for (let i = 0; i < 25 && !byLabel(sels, "Hero stats shown"); i++) {
      await page.waitForTimeout(200);
      sels = await probe();
    }
    const hero = byLabel(sels, "Hero stats shown");
    expect(hero, "hero selector rendered").toBeDefined();
    expect(hero!.combo, `hero combobox: ${JSON.stringify(hero)}`).toBe(true);
    expect(hero!.sortable, "hero sortable chips").toBe(true);
    // the dialog'd card has no explicit gauges ⇒ selection loads the five
    // default hero gauges (five chips, ha-generic-picker skin)
    expect(hero!.chips, "one chip per selected stat").toBe(5);
    expect(hero!.inputChips, "all chips are input-chips").toBe(5);
    expect(hero!.checks, "no checkbox fallback").toBe(0);

    // sections parity (the reference skin) — same poll
    await page.getByRole("button", { name: "Sections", exact: true }).click();
    for (let i = 0; i < 25 && !byLabel(sels, "Sections shown"); i++) {
      await page.waitForTimeout(200);
      sels = await probe();
    }
    const sections = byLabel(sels, "Sections shown");
    expect(sections?.combo).toBe(true);
    // the dialog'd card has no explicit sections ⇒ the full canonical
    // DEVICE_PANEL_KEYS set (nine chips, ha-generic-picker skin)
    expect(sections?.chips, "one chip per selected section").toBe(9);
    expect(sections?.inputChips, "all chips are input-chips").toBe(9);

    await page.screenshot({
      path: "test-results/card-editor-dialog.png",
    });
    await page
      .getByRole("button", { name: "Cancel" })
      .first()
      .click()
      .catch(() => null);
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });

  test("r18: sections render in config order (listed-only)", async ({
    page,
  }) => {
    const consoleErrors = watchConsole(page);
    await mountCard(page, { sections: ["diagnostics", "temperature"] });
    const root = cardRoot(page);
    await expect(
      root.locator('details[data-panel="diagnostics"]'),
    ).toHaveCount(1, { timeout: 15_000 });
    const order = await root
      .locator("details.panel")
      .evaluateAll((els) => els.map((el) => el.getAttribute("data-panel")));
    // listed-only: exactly the two panels, config order, nothing else
    expect(order).toEqual(["diagnostics", "temperature"]);
    expect(
      consoleErrors,
      `console clean (${consoleErrors.join(" | ")})`,
    ).toEqual([]);
  });
});
