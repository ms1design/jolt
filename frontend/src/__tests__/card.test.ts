/**
 * Render-snapshot + action-dispatch tests for `jolt-device-card`
 * (state matrix: online / offline / partial / missing / variants / sections).
 *
 * Visual language: HA-PC-control-card — chip default (hero + mini-stats),
 * compact/detailed variants, collapsed sections, kebab menu controls.
 */

import { html as litHtml, render as litRender } from "lit";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./../jolt-device-card";
import {
  TIPS,
  heroMediaLink,
  heroNameLink,
  heroStatKeys,
  panelPref,
  trimSectionLabel,
} from "../card-ui";
import "./../jolt-cluster-card";
import { JoltClusterCard } from "../jolt-cluster-card";
import { CLUSTER_DEVICE_ID, makeClusterHass } from "./mock-hass";
import { JoltDeviceCard } from "../jolt-device-card";
import { JoltDeviceCardEditor } from "../editor";
import type {
  HaEntityRegistryEntry,
  HassLike,
  JoltDeviceCardConfig,
} from "../types";
import { resolveDevice } from "../ha-data";
import { resetEmaChains } from "../smoothing";
import { GAUGE_KEYS } from "../const";
import { resolveChart } from "../charts";
import { DEVICE_NAME, DEVICE_ID, makeHass } from "./mock-hass";

async function render(
  config: Partial<JoltDeviceCardConfig>,
  hass: HassLike,
): Promise<JoltDeviceCard> {
  const el = document.createElement("jolt-device-card") as JoltDeviceCard;
  // the tests pin the CHIP hero explicitly — the keyless default is
  // circles; only keyless configs take it
  const base =
    config.stats === undefined &&
    config.variant === undefined &&
    config.compact === undefined
      ? { stats: "chips" as const }
      : {};
  el.setConfig({
    ...base,
    type: "custom:jolt-device-card",
    device: DEVICE_ID,
    ...config,
  });
  el.hass = hass;
  document.body.appendChild(el);
  await el.updateComplete;
  await el.updateComplete;
  return el;
}

function shadow(el: JoltDeviceCard): ShadowRoot {
  const root = el.shadowRoot;
  if (root === null) throw new Error("no shadow root");
  return root;
}

function text(el: JoltDeviceCard): string {
  return shadow(el).textContent ?? "";
}

function cardRoot(el: JoltDeviceCard): HTMLElement {
  return shadow(el).querySelector<HTMLElement>(".card")!;
}

/** lit embeds a per-instance random part id (lit$<n>$) — strip for snapshots. */
function snapshotHtml(el: JoltDeviceCard): string {
  return shadow(el).innerHTML.replace(/lit\$\d+\$/g, "lit");
}

function panel(el: JoltDeviceCard, key: string): HTMLDetailsElement | null {
  return shadow(el).querySelector<HTMLDetailsElement>(
    `details[data-panel="${key}"]`,
  );
}

async function renderReady(
  config: Partial<JoltDeviceCardConfig>,
  hass: HassLike,
): Promise<JoltDeviceCard> {
  const el = await render(config, hass);
  await new Promise((resolve) => setTimeout(resolve, 20));
  await el.updateComplete;
  return el;
}

function mockChartRect(el: Element, left = 0, width = 100): void {
  (el as HTMLElement).getBoundingClientRect = () =>
    ({
      left,
      top: 0,
      width,
      height: 56,
      right: left + width,
      bottom: 56,
      x: left,
      y: 0,
      toJSON: () => ({}),
    }) as DOMRect;
}

function chartLive(chart: Element): HTMLElement {
  const live =
    chart.parentElement?.querySelector<HTMLElement>(".chart-live") ?? null;
  if (live === null) throw new Error("no chart live region");
  return live;
}

function dispatchPointer(
  el: Element,
  type: string,
  clientX: number,
  pointerType = "mouse",
): void {
  el.dispatchEvent(
    new PointerEvent(type, { clientX, pointerType, bubbles: true }),
  );
}

describe("engines panel", () => {
  it("renders engine rows + codec blocks when the health data exists", async () => {
    const el = await render({}, makeHass({ health: true }));
    const details = panel(el, "engines");
    expect(details).not.toBeNull();
    const body = details?.textContent ?? "";
    expect(body).toContain("VIC"); // engine name, stripped of engine/load
    expect(body).not.toContain("APE");
    expect(body).toContain("codec encoder utilization");
    expect(body).toContain("12.5 %");
    // collapsed chip names the codec encoder when present
    expect(details?.querySelector("summary")?.textContent).toContain("encoder");
    // codec rows moved OUT of diagnostics
    const diag = panel(el, "diagnostics")?.textContent ?? "";
    expect(diag).not.toContain("codec");
  });

  it("hides never-numeric engines; the chip counts rendered rows", async () => {
    // ape is unavailable in the fixture (no counter on that kernel) —
    // the panel renders served-and-measured only, and the fallback chip
    // (no encoder) would count rows, not registry entries.
    const noEncoder = await render(
      {},
      makeHass({
        health: true,
        omit: [`sensor.${DEVICE_NAME.toLowerCase().replace(/\s+/g, "_")}_codec_encoder_utilization`],
      }),
    );
    const details = panel(noEncoder, "engines");
    const body = details?.textContent ?? "";
    expect(body).not.toContain("APE");
    expect(body).toContain("VIC");
    expect(details?.querySelector("summary")?.textContent).toMatch(
      new RegExp(`\\b1 engines?\\b`),
    );
  });

  it("no engines panel without the health fixtures", async () => {
    const el = await render({}, makeHass({ fan: true }));
    expect(panel(el, "engines")).toBeNull();
  });
});

beforeEach(() => {
  document.body.innerHTML = "";
});

const moreInfoCleanups: Array<() => void> = [];

function captureMoreInfo(): CustomEvent[] {
  const events: CustomEvent[] = [];
  const handler = (event: Event): void => {
    events.push(event as CustomEvent);
  };
  document.addEventListener("hass-more-info", handler);
  moreInfoCleanups.push(() =>
    document.removeEventListener("hass-more-info", handler),
  );
  return events;
}

afterEach(() => {
  for (const cleanup of moreInfoCleanups.splice(0)) cleanup();
});

function moreInfoEntityId(event: CustomEvent | undefined): string | undefined {
  return (event?.detail as { entityId?: string } | undefined)?.entityId;
}

function capturePageNav(): {
  pushes: string[];
  events: string[];
  restore: () => void;
} {
  const pushes: string[] = [];
  const events: string[] = [];
  const originalPush = window.history.pushState;
  window.history.pushState = ((
    data: unknown,
    unused: string,
    url?: string | URL | null,
  ) => {
    pushes.push(String(url));
    originalPush.call(window.history, data, unused, url ?? "");
  }) as typeof window.history.pushState;
  const handler = (): void => {
    events.push("location-changed");
  };
  window.addEventListener("location-changed", handler);
  return {
    pushes,
    events,
    restore: () => {
      window.history.pushState = originalPush;
      window.removeEventListener("location-changed", handler);
    },
  };
}

describe("state matrix (chip default)", () => {
  it("online: hero + mini-stats + sections + kebab render", async () => {
    const el = await render({}, makeHass({ fan: true }));
    const t = text(el);
    expect(t).toContain("online");
    expect(t).toContain("Jetson Orin NX 16GB");
    expect(cardRoot(el).classList.contains("is-on")).toBe(true);
    // Hero mini-stats bind the live values; memory is the percentage (B2).
    for (const key of ["cpu", "gpu", "memory", "power", "fan"]) {
      expect(shadow(el).querySelector(`[data-stat="${key}"]`)).not.toBeNull();
    }
    expect(t).toContain("12%"); // cpu
    expect(t).toContain("87%"); // gpu
    expect(t).toContain("38 W"); // power
    expect(t).toContain("45%"); // fan hero: duty unit (pwm_percent)
    expect(
      shadow(el).querySelector('[data-stat="fan"]')?.textContent,
    ).toContain("45%");
    expect(shadow(el).querySelector('[data-stat="memory"]')?.textContent).toContain(
      "67%",
    );
    expect(t).not.toContain("21.3G/32.0G"); // chip memory is percent-only
    // Sections exist, collapsed by default; content present in the DOM.
    for (const key of ["temperature", "clocks", "fan", "network", "diagnostics"]) {
      const details = panel(el, key);
      expect(details, `panel ${key}`).not.toBeNull();
      expect(details?.open).toBe(false);
    }
    expect(t).toContain("52 °C");
    expect(t).toContain("Temperature");
    // No bottom actions row, no fan slider — the kebab is the control surface.
    expect(shadow(el).querySelector(".actions")).toBeNull();
    expect(shadow(el).querySelector('input[type="range"]')).toBeNull();
    expect(shadow(el).querySelector(".menu-btn")).not.toBeNull();
    expect(el.getCardSize()).toBe(4);
    expect(cardRoot(el).getAttribute("data-variant")).toBe("chip");
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("empty/whitespace HA states render —, never 0%", async () => {
    const hass = makeHass({ fan: true });
    hass.states["sensor.jetson_orin_nx_16gb_cpu_utilization"]!.state = "";
    hass.states["sensor.jetson_orin_nx_16gb_gpu_utilization"]!.state = "   ";
    hass.states["sensor.jetson_orin_nx_16gb_power_total"]!.state = "\t";
    const el = await render({}, hass);
    for (const key of ["cpu", "gpu", "power"]) {
      const text = shadow(el).querySelector(`[data-stat="${key}"]`)?.textContent ?? "";
      expect(text, `${key} empty state`).toContain("—");
      expect(text, `${key} empty state`).not.toContain("0");
    }
  });

  it("read-only Spark fans: hero + panel use native fan percentage/RPM attrs", async () => {
    const hass = makeHass({ sparkFans: true });
    const el = await render({}, hass);
    expect(
      shadow(el).querySelector('[data-stat="fan"]')?.textContent,
    ).toContain("54%");
    const fan = panel(el, "fan")!;
    expect(fan).not.toBeNull();
    expect(fan.textContent).toContain("fan 1");
    expect(fan.textContent).toContain("54%");
    expect(fan.textContent).toContain("2784 RPM");
    expect(fan.textContent).toContain("fan 2");
    expect(fan.textContent).toContain("55%");
    expect(fan.textContent).toContain("2830 RPM");
    expect(fan.querySelector("select")).toBeNull();
    expect(fan.querySelector('input[type="range"]')).toBeNull();
    expect(fan.querySelector(".panel-summary")?.textContent).toBe("54%");
    expect(hass.calls).toEqual([]);
  });

  it("fan hero: boards without duty degrade to the RPM readout", async () => {
    const hass = makeHass({ fan: true });
    const id = Object.keys(hass.states).find((key) =>
      key.endsWith("fan_speed"),
    )!;
    const attrs = { ...hass.states[id]!.attributes };
    delete attrs.pwm_percent;
    hass.states[id]!.attributes = attrs;
    const el = await render({}, hass);
    expect(
      shadow(el).querySelector('[data-stat="fan"]')?.textContent,
    ).toContain("4200 RPM");
    expect(
      shadow(el).querySelector('[data-stat="fan"] .mval')?.textContent,
    ).not.toContain("%");
  });

  it("header carries the uptime in every variant (B6, seconds → 2 units)", async () => {
    for (const variant of [undefined, "compact", "chip", "detailed"] as const) {
      const el = await render(
        variant === undefined ? {} : { variant },
        makeHass(),
      );
      const status = shadow(el).querySelector(".status");
      expect(status?.textContent).toContain("online");
      expect(status?.textContent).toContain("uptime 6d 22h");
    }
  });

  it("offline: availability flips, controls disable, metrics dim", async () => {
    const el = await render({}, makeHass({ connectivity: "off", fan: true }));
    expect(text(el)).toContain("offline");
    expect(cardRoot(el).classList.contains("is-offline")).toBe(true);
    expect(shadow(el).querySelector(".actions")).toBeNull();
    expect(shadow(el).querySelector(".metrics")).toBeNull(); // chip: none anyway
    // Section controls render but disabled (stats stay, controls lose).
    const toggle = shadow(el).querySelector<HTMLInputElement>('input[type="checkbox"]');
    expect(toggle?.disabled).toBe(true);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("unknown availability: idle dot, no is-on/is-offline class", async () => {
    const el = await render(
      {},
      makeHass({ connectivity: "unavailable", fan: true }),
    );
    expect(text(el)).toContain("unknown");
    expect(cardRoot(el).classList.contains("is-on")).toBe(false);
    expect(cardRoot(el).classList.contains("is-offline")).toBe(false);
  });

  it("partial: missing entities collapse sections without error", async () => {
    const hass = makeHass({
      omit: [
        "sensor.jetson_orin_nx_16gb_power_total",
        "sensor.jetson_orin_nx_16gb_temperature_composite",
        "sensor.jetson_orin_nx_16gb_temperature_cpu",
        "sensor.jetson_orin_nx_16gb_temperature_gpu",
        "sensor.jetson_orin_nx_16gb_temperature_tj",
        "sensor.jetson_orin_nx_16gb_power_vdd_cpu_soc_mss",
        "sensor.jetson_orin_nx_16gb_power_vdd_gpu",
        "sensor.jetson_orin_nx_16gb_power_vin_sys_5v0",
        "sensor.jetson_orin_nx_16gb_gpu_frequency",
        "sensor.jetson_orin_nx_16gb_cpu_frequency",
        "sensor.jetson_orin_nx_16gb_cpu_governor",
        "switch.jetson_orin_nx_16gb_jetson_clocks_switch",
        "sensor.jetson_orin_nx_16gb_uptime",
        "button.jetson_orin_nx_16gb_drop_cache",
        "button.jetson_orin_nx_16gb_restart",
        "button.jetson_orin_nx_16gb_shutdown",
        "button.jetson_orin_nx_16gb_suspend",
        "select.jetson_orin_nx_16gb_power_mode",
        "sensor.jetson_orin_nx_16gb_board_hostname",
        "sensor.jetson_orin_nx_16gb_board_ip",
        "sensor.jetson_orin_nx_16gb_board_system",
        "sensor.jetson_orin_nx_16gb_board_jetpack",
        "sensor.jetson_orin_nx_16gb_board_l4t",
      ],
    });
    const el = await render({}, hass);
    expect(shadow(el).querySelector(".actions")).toBeNull();
    for (const key of ["temperature", "clocks", "network", "diagnostics"]) {
      expect(panel(el, key)).toBeNull();
    }
    expect(text(el)).toContain("12%"); // remaining hero stats still render
    expect(shadow(el).querySelector(".status")).not.toBeNull();
    expect(shadow(el).querySelector(".menu-btn")).not.toBeNull();
    expect(snapshotHtml(el)).toMatchSnapshot();
  });


  it("detail entities absent/disabled: total power + CPU freq remain, engines/rails collapse", async () => {
    const hass = makeHass({
      omit: [
        "sensor.jetson_orin_nx_16gb_cpu_core_0_utilization",
        "sensor.jetson_orin_nx_16gb_cpu_core_1_utilization",
        "sensor.jetson_orin_nx_16gb_power_vdd_cpu_soc_mss",
        "sensor.jetson_orin_nx_16gb_power_vdd_gpu",
        "sensor.jetson_orin_nx_16gb_power_vin_sys_5v0",
        "sensor.jetson_orin_nx_16gb_engine_vic_load",
        "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
      ],
    });
    const el = await render({}, hass);
    // Total power stays visible even when every detail rail is disabled.
    const power = panel(el, "power");
    expect(power).not.toBeNull();
    expect(power!.textContent).toContain("Power total");
    expect(power!.textContent).not.toContain("VDD");
    // Engines panel disappears cleanly when no engine/codec detail entity is on.
    expect(panel(el, "engines")).toBeNull();
    // CPU frequency remains on the clocks panel (single aggregate entity).
    const clocks = panel(el, "clocks");
    expect(clocks).not.toBeNull();
    expect(clocks!.textContent).toContain("CPU freq");
    expect(clocks!.textContent).toContain("2601 MHz");
  });

  it("missing device: placeholder, never an error", async () => {
    const el = await render({ device: "ghost" }, makeHass());
    expect(text(el)).toContain("not found");
  });

  it("no device configured: editor hint", async () => {
    const el = await render({ device: undefined }, makeHass());
    expect(text(el)).toContain("pick a device");
  });

  it("fetches the entity registry once per connection (b11 guard)", async () => {
    const hass = makeHass();
    const el = await render({}, { ...hass, connection: {} });
    // Re-renders without a connection change never refetch.
    for (let i = 0; i < 3; i++) {
      el.requestUpdate();
      await el.updateComplete;
    }
    expect(
      hass.ws.filter((call) => call.type === "config/entity_registry/list"),
    ).toHaveLength(1);
    // A distinct connection object refetches (reconnect semantics).
    el.hass = { ...hass, connection: {} };
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 0));
    await el.updateComplete;
    expect(
      hass.ws.filter((call) => call.type === "config/entity_registry/list"),
    ).toHaveLength(2);
  });
});

describe("variants", () => {
  it("compact: hero + kebab, no data surface", async () => {
    const el = await render({ variant: "compact" }, makeHass({ fan: true }));
    expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
    expect(shadow(el).querySelector(".metrics")).toBeNull();
    expect(shadow(el).querySelector(".menu-btn")).not.toBeNull();
    expect(el.getCardSize()).toBe(2);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("legacy round-2 names and compact:true read as compact", async () => {
    // `tile` is the round-2 legacy value — kept in the config, resolved on
    // render (see resolveVariant); the typed surface is the round-3 union.
    const configs: Array<Partial<JoltDeviceCardConfig>> = [
      { variant: "tile" as JoltDeviceCardConfig["variant"] },
      { compact: true },
    ];
    for (const config of configs) {
      const el = await render(config, makeHass({ fan: true }));
      expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
      expect(el.getCardSize()).toBe(2);
    }
  });

  it("detailed: metric bars; legacy feature name maps to it", async () => {
    for (const variant of [
        "detailed",
        "feature",
      ] as JoltDeviceCardConfig["variant"][]) {
      const el = await render({ variant }, makeHass({ fan: true }));
      expect(cardRoot(el).getAttribute("data-variant")).toBe("detailed");
      expect(shadow(el).querySelectorAll(".metric")).toHaveLength(5);
      expect(shadow(el).querySelector('.metric[data-stat="fan"]')).not.toBeNull();
      expect(text(el)).toContain("45%"); // fan hero row: duty unit
      expect(text(el)).toContain("21.3G/32.0G"); // detailed keeps the GiB pair
      const fill = shadow(el).querySelector<HTMLElement>(
        '.metric[data-stat="memory"] .fill',
      );
      expect(fill?.style.width).toBe("67%"); // fraction from the percent attr
      expect(el.getCardSize()).toBe(6);
    }
  });

  it("detailed offline: metrics render dimmed via is-offline", async () => {
    const el = await render(
      { variant: "detailed" },
      makeHass({ connectivity: "off" }),
    );
    expect(shadow(el).querySelector(".metrics")).not.toBeNull();
    expect(cardRoot(el).classList.contains("is-offline")).toBe(true);
  });

  it("invalid variant falls back to chip", async () => {
    const el = await render(
      { variant: "nonsense" as unknown as "chip" },
      makeHass(),
    );
    expect(cardRoot(el).getAttribute("data-variant")).toBe("chip");
  });

  it("hero-stat toggles hide individual stats", async () => {
    const el = await render(
      { gauges: { cpu: false, power: false } },
      makeHass(),
    );
    const t = text(el);
    expect(shadow(el).querySelector('[data-stat="cpu"]')).toBeNull();
    expect(shadow(el).querySelector('[data-stat="power"]')).toBeNull();
    expect(t).toContain("87%"); // gpu still on
  });

  it("panels: false hides a section entirely", async () => {
    const el = await render(
      { panels: { temperature: false, network: false, diagnostics: false } },
      makeHass({ fan: true }),
    );
    for (const key of ["temperature", "network", "diagnostics"]) {
      expect(panel(el, key)).toBeNull();
    }
    expect(panel(el, "clocks")).not.toBeNull();
    expect(panel(el, "fan")).not.toBeNull();
  });

  it("sections open on toggle: derived labels, summaries, no slider", async () => {
    const el = await render({}, makeHass({ fan: true }));
    for (const key of ["temperature", "clocks", "fan", "network", "diagnostics"]) {
      panel(el, key)!.open = true;
    }
    await el.updateComplete;

    const temperature = panel(el, "temperature")!;
    expect(temperature.querySelectorAll(".row")).toHaveLength(4);
    // The leading temperature token is stripped from the row labels
    expect(temperature.textContent).toContain("composite");
    expect(temperature.textContent).not.toContain("temperature composite");
    expect(temperature.textContent).toContain("cpu");
    expect(temperature.querySelector(".panel-summary")?.textContent).toContain("°C");

    const clocks = panel(el, "clocks")!;
    expect(clocks.textContent).toContain("CPU freq");
    expect(clocks.textContent).toContain("2601 MHz");
    expect(clocks.textContent).toContain("GPU freq");
    expect(clocks.textContent).toContain("1575 MHz");
    expect(clocks.textContent).toContain("jetson clocks"); // derived switch label
    expect(clocks.querySelector('input[type="checkbox"]')).not.toBeNull();
    // Watt-ish rows + the mode select live under `power`
    expect(clocks.querySelector("select")).toBeNull();
    expect(clocks.querySelector(".panel-summary")?.textContent).toBe(
      "2601 MHz",
    );

    const power = panel(el, "power")!;
    expect(power.textContent).toContain("Power total");
    expect(power.textContent).toContain("power vdd cpu soc mss");
    expect(power.textContent).toContain("8 W");
    expect(power.querySelector("select")).not.toBeNull();
    expect(power.querySelector(".panel-summary")?.textContent).toBe("MAXN");

    const fan = panel(el, "fan")!;
    expect(fan.textContent).toContain("45%");
    expect(fan.textContent).toContain("4200 RPM");
    expect(fan.querySelector("select")).not.toBeNull();
    expect(fan.querySelector('input[type="range"]')).toBeNull();
    expect(fan.querySelector(".panel-summary")?.textContent).toBe("quiet");

    const network = panel(el, "network")!;
    expect(network.textContent).toContain("hostname");
    expect(network.textContent).toContain("jetsonnx");
    expect(network.textContent).toContain("192.168.0.11");
    expect(network.textContent).not.toContain("ConnectX-7"); // no via_device

    const diagnostics = panel(el, "diagnostics")!;
    expect(diagnostics.textContent).toContain("system");
    expect(diagnostics.textContent).toContain("jetpack");
    expect(diagnostics.textContent).toContain("l4t");
  });

  it("ConnectX-7 row appears only for cluster members (via_device)", async () => {
    const hass = makeHass();
    const devices = hass.devices as Record<string, { via_device_id?: string }>;
    devices[DEVICE_ID]!.via_device_id = "cluster-1";
    const el = await render({}, hass);
    const network = panel(el, "network")!;
    network.open = true;
    await el.updateComplete;
    expect(network.textContent).toContain("ConnectX-7");
    expect(network.textContent).toContain("Yes");
    const connectRow = [...network.querySelectorAll(".row")].find(
      (row) => row.querySelector(".rlabel")?.textContent === "ConnectX-7",
    );
    expect(connectRow?.getAttribute("title")).toContain("ConnectX-7");
  });

  it("stats: circles (A1) — five default rings, one row, no bars", async () => {
    const el = await render({ stats: "circles" }, makeHass({ fan: true }));
    expect(cardRoot(el).getAttribute("data-stats-style")).toBe("circles");
    const rings = shadow(el).querySelectorAll(".circle-stat");
    expect(rings).toHaveLength(5);
    expect(shadow(el).querySelectorAll(".circles .circle-stat")).toHaveLength(5); // single row group
    for (const key of ["cpu", "gpu", "memory", "power", "fan"]) {
      const ring = shadow(el).querySelector(`[data-stat="${key}"] .ring-value`);
      expect(ring, `ring ${key}`).not.toBeNull();
      expect(ring?.getAttribute("stroke-dasharray")).toBeTruthy();
    }
    expect(shadow(el).querySelector(".circle-stat .ring-value-text")?.textContent).toContain("%");
    // bars/mini-grids gone in circle mode
    expect(shadow(el).querySelector(".metric")).toBeNull();
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
  });

  it("r9: the hero style absorbs the density — legacy variant maps, bars explicit", async () => {
    // no stats/variant ⇒ today's chip look ⇒ hero chips
    const bare = await render({}, makeHass());
    expect(cardRoot(bare).getAttribute("data-stats-style")).toBe("chips");
    expect(cardRoot(bare).getAttribute("data-variant")).toBe("chip");
    // explicit bars
    const bars = await render({ stats: "bars" } as never, makeHass());
    expect(cardRoot(bars).getAttribute("data-stats-style")).toBe("bars");
    expect(cardRoot(bars).getAttribute("data-variant")).toBe("detailed");
    expect(shadow(bars).querySelector(".circle-stat")).toBeNull();
    // legacy variant maps: detailed→bars, compact→none, chip→chips
    for (const [variant, hero] of [
      ["detailed", "bars"],
      ["compact", "none"],
      ["chip", "chips"],
    ] as const) {
      const el = await render({ variant } as never, makeHass());
      expect(cardRoot(el).getAttribute("data-stats-style"), variant).toBe(hero);
      expect(cardRoot(el).getAttribute("data-variant"), variant).toBe(variant);
    }
    // none ⇒ no stats surface at all
    const none = await render({ stats: "none" } as never, makeHass());
    expect(shadow(none).querySelector(".mini-stats")).toBeNull();
    expect(shadow(none).querySelector(".metric")).toBeNull();
    expect(shadow(none).querySelector(".circle-stat")).toBeNull();
  });

  it("circles honor the hero-stat toggles and chip placement", async () => {
    const el = await render(
      { stats: "circles", gauges: { cpu: false } },
      makeHass(),
    );
    expect(shadow(el).querySelectorAll(".circle-stat")).toHaveLength(3);
    expect(shadow(el).querySelector('[data-stat="cpu"]')).toBeNull();
    // chip: rings render as the full-width row, the inline grid is gone
    expect(shadow(el).querySelector(".circles")).not.toBeNull();
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
  });

  it("circles: reduced-motion keeps the fill static (css gate), memory stays %", async () => {
    const el = await render({ stats: "circles" }, makeHass());
    const memory = shadow(el).querySelector('[data-stat="memory"]');
    expect(memory?.textContent).toContain("%");
    expect(memory?.textContent).not.toContain("G"); // no GiB pair in the ring
  });

  it("section charts (B1): svg from history at the top of the section", async () => {
    const hass = makeHass({
      history: {
        // the default temperature mapping is the tj zone
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [24, 30],
          [12, 45],
          [0, 52],
        ],
      },
    });
    const el = await render({ charts: { temperature: true } }, hass);
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20)); // fetch lands
    await el.updateComplete;
    const chart = shadow(el).querySelector('[data-section-chart="temperature"]');
    expect(chart, "chart container").not.toBeNull();
    expect(chart?.querySelector("svg")).not.toBeNull();
    const line = chart!.querySelector(".chart-area");
    expect(line).not.toBeNull();
    // gradient fill + 3-point path
    expect(line!.getAttribute("fill")).toMatch(/url\(#jolt-chart-\w+-temperature\)/);
    expect(shadow(el).querySelector(".chart-line")).not.toBeNull();
  });

  it("section charts: honest-empty when the recorder yields <2 points", async () => {
    const hass = makeHass({ history: {} }); // callApi answers empty series
    const el = await render({ charts: { clocks: true } }, hass);
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    await el.updateComplete;
    const chart = shadow(el).querySelector('[data-section-chart="clocks"]');
    expect(chart?.querySelector(".chart-empty")?.textContent).toContain(
      "no history",
    );
    // no tooltip layer on the empty state
    expect(chart?.querySelector(".chart-tooltip")).toBeNull();
    expect(chart?.querySelector(".chart-marker")).toBeNull();
  });

  it("null chart values (legal YAML `temperature:`) render disabled, no warn", async () => {
    const warn = vi.spyOn(console, "warn");
    const el = await render({ charts: { temperature: null } } as never, makeHass());
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    await el.updateComplete;
    // no crash, no chart, and the warn-once path never fired
    expect(shadow(el).querySelector("[data-section-chart]")).toBeNull();
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it("r9 addendum: temperature labels drop the leading token", async () => {
    expect(trimSectionLabel("temperature Composite", "temperature")).toBe(
      "Composite",
    );
    expect(trimSectionLabel("Temperature soc012", "temperature")).toBe(
      "soc012",
    );
    // case-insensitive head; bare section name and other sections untouched
    expect(trimSectionLabel("temperature", "temperature")).toBe("temperature");
    expect(trimSectionLabel("jetson clocks switch", "clocks")).toBe(
      "jetson clocks switch",
    );
  });

  it("r9 addendum: collapsed-state persists per device per section", async () => {
    localStorage.clear();
    const dev = DEVICE_ID;
    const key = (d: string, k: string) => `jolt-card:${d}:${k}`;
    // absent ⇒ default collapsed
    const first = await render({}, makeHass({ fan: true }));
    expect(panel(first, "temperature")?.open).toBe(false);
    // toggle ⇒ persisted under the device key
    panel(first, "temperature")!.open = true;
    first.dispatchEvent(new Event("toggle"));
    await first.updateComplete;
    // the details toggle event doesn't bubble — drive the handler path:
    // open state written by the @toggle binding on the element
    panel(first, "temperature")!.dispatchEvent(new Event("toggle"));
    await first.updateComplete;
    expect(localStorage.getItem(key(dev, "temperature"))).toBe("open");
    // re-render restores pre-paint (no flicker): open attr in the DOM
    const second = await render({}, makeHass({ fan: true }));
    const secondPanel = panel(second, "temperature")!;
    expect(secondPanel.open).toBe(true);
    expect(secondPanel.hasAttribute("open")).toBe(true);
    // close again ⇒ closed persisted; re-render collapsed
    secondPanel.open = false;
    secondPanel.dispatchEvent(new Event("toggle"));
    await second.updateComplete;
    expect(localStorage.getItem(key(dev, "temperature"))).toBe("closed");
    const third = await render({}, makeHass({ fan: true }));
    expect(panel(third, "temperature")?.open).toBe(false);
    // per-device isolation: dev-9's key is independent of dev-1's
    localStorage.setItem("jolt-card:dev-9:temperature", "open");
    expect(panelPref("dev-9", "temperature")).toBe(true);
    expect(panelPref(dev, "temperature")).toBe(false);
    // corrupt values ⇒ default, never throw
    localStorage.setItem(key(dev, "clocks"), "garbage{");
    const corrupted = await render({}, makeHass({ fan: true }));
    expect(panel(corrupted, "clocks")?.open).toBe(false);
    localStorage.clear();
  });

  it("r9: header center — stacked hero order media/name/status, hooks, kebab absolute", async () => {
    const el = await render(
      { header: "center", variant: "detailed" } as never,
      makeHass({ fan: true }),
    );
    const root = cardRoot(el);
    expect(root.getAttribute("data-header")).toBe("center");
    const head = shadow(el).querySelector(".head.center");
    expect(head).not.toBeNull();
    // order: hero media → name → status, top to bottom
    const media = shadow(el).querySelector("[data-hero-media]")!;
    const name = shadow(el).querySelector("[data-hero-name]")!;
    const meta = shadow(el).querySelector("[data-hero-meta]")!;
    expect(media).toBeDefined();
    expect(name).toBeDefined();
    expect(meta).toBeDefined();
    // jsdom has no layout — assert DOM order via document position
    const follows = (a: Element, b: Element) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(media, name)).toBe(true);
    expect(follows(name, meta)).toBe(true);
    // detailed ⇒ NO chip strip in the hero (bars stay in the body)
    expect(shadow(el).querySelector(".center .mini-stats")).toBeNull();
    // kebab still rendered
    expect(shadow(el).querySelector(".menu-btn")).not.toBeNull();
  });

  it("r9: center+chip relocates the mini-stats into the hero; circles drops them", async () => {
    const chip = await render(
      { header: "center" } as never,
      makeHass({ fan: true }),
    );
    expect(
      shadow(chip).querySelector(".center .mini-stats"),
    ).not.toBeNull();
    expect(
      shadow(chip).querySelector("[data-hero-meta] .status"),
    ).not.toBeNull();
    const circles = await render(
      { header: "center", stats: "circles" } as never,
      makeHass({ fan: true }),
    );
    // circles hero: no mini-grid (the rings render below, as in left)
    expect(shadow(circles).querySelector(".center .mini-stats")).toBeNull();
    expect(shadow(circles).querySelector(".circle-stat")).not.toBeNull();
  });

  it("r9: header absent/invalid ⇒ left (byte-stable legacy)", async () => {
    const plain = await render({}, makeHass());
    expect(cardRoot(plain).getAttribute("data-header")).toBe("left");
    const invalid = await render(
      { header: "sideways" } as never,
      makeHass(),
    );
    expect(cardRoot(invalid).getAttribute("data-header")).toBe("left");
    // the left head stays the classic row (no center class, inline meta)
    expect(shadow(invalid).querySelector(".head.center")).toBeNull();
    expect(shadow(invalid).querySelector(".head .meta")).not.toBeNull();
  });

  it("r8 contract: clocks/fan read switch, select and preset attr — no mirror sensors", async () => {
    const hass = makeHass({ fan: true });
    const el = await render({}, hass);
    // jc row binds the SWITCH state
    const clocks = panel(el, "clocks")!;
    expect(clocks.textContent).toContain("jetson clocks switch");
    const toggle = clocks.querySelector<HTMLInputElement>('input[type="checkbox"]');
    expect(toggle?.checked).toBe(true); // the switch state, seeded on
    // Clocks summary = the CPU clock; the mode select lives on power
    expect(clocks.querySelector(".panel-summary")?.textContent).toBe(
      "2601 MHz",
    );
    const modeSelect = panel(el, "power")!.querySelector<HTMLSelectElement>(
      "select.inline-select",
    );
    // the selected OPTION carries the state (jsdom: value defaults to the
    // first option until a user changes it)
    const selected = modeSelect?.querySelector<HTMLOptionElement>(
      "option[selected]",
    );
    expect(selected?.value).toBe("MAXN");
    expect(modeSelect?.textContent).toContain("MAXN");
    // fan summary = the fan entity's preset_mode attribute
    const fan = panel(el, "fan")!;
    expect(fan.querySelector(".panel-summary")?.textContent).toBe("quiet");
    // the fixture carries no mirror sensors anymore (post-dedupe set)
    const ids = Object.keys(hass.states);
    for (const tail of ["_jetson_clocks", "_nvpmodel", "_fan_profile"]) {
      expect(ids.filter((id) => id.endsWith(tail), ids)).toHaveLength(0);
    }
  });

  it("round 7: canonical sections list and legacy panels map render identically", async () => {
    const legacy = await render(
      { panels: { fan: false, diagnostics: false } },
      makeHass({ fan: true }),
    );
    const canonical = await render(
      { sections: ["temperature", "clocks", "power", "network"] },
      makeHass({ fan: true }),
    );
    // same surviving sections, same order
    const keys = (el: ReturnType<typeof render> extends Promise<infer T> ? T : never) =>
      [...shadow(el).querySelectorAll("details.panel")].map((panel) =>
        panel.getAttribute("data-panel"),
      );
    expect(keys(legacy)).toEqual([
      "temperature",
      "clocks",
      "power",
      "network",
    ]);
    expect(keys(canonical)).toEqual(keys(legacy));
    // canonical wins when both present (fan hidden via list only)
    const both = await render(
      { panels: { fan: true }, sections: ["temperature"] },
      makeHass({ fan: true }),
    );
    expect(keys(both)).toEqual(["temperature"]);
  });

  it("round 7: chart hours drive the fetch window and the cache key", async () => {
    const hass = makeHass({
      history: {
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [24, 30],
          [0, 44],
        ],
      },
    });
    const el = await render(
      { charts: { temperature: { enabled: true, hours: 1 } } },
      hass,
    );
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    await el.updateComplete;
    // cache keyed entity|hours ⇒ a range edit refetches, never stale-mixes
    const keys = [...((el as unknown as { _chartCache: Map<string, unknown> })._chartCache.keys())];
    expect(keys).toHaveLength(1);
    expect(keys[0]).toMatch(/\|1$/);
    expect(
      shadow(el).querySelector('[data-section-chart="temperature"] svg'),
    ).not.toBeNull();
    // legacy boolean still normalizes to the 24h default
    const legacyEl = await render(
      { charts: { temperature: true } },
      makeHass({
        history: {
          "sensor.jetson_orin_nx_16gb_temperature_tj": [
            [24, 30],
            [0, 44],
          ],
        },
      }),
    );
    await legacyEl.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    await legacyEl.updateComplete;
    const legacyKeys = [
      ...((legacyEl as unknown as { _chartCache: Map<string, unknown> })._chartCache.keys()),
    ];
    expect(legacyKeys[0]).toMatch(/\|24$/);
  });

  it("section charts: absent config renders nothing (today's look)", async () => {
    const el = await render({}, makeHass());
    expect(shadow(el).querySelector("[data-section-chart]")).toBeNull();
  });

  it("section chart tooltip: pointermove shows nearest time/value/unit; leave/cancel/Escape hide", async () => {
    const hass = makeHass({
      history: {
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [24, 30],
          [12, 45],
          [0, 52],
        ],
      },
    });
    const el = await renderReady({ charts: { temperature: true } }, hass);
    const chart = shadow(el).querySelector<HTMLButtonElement>(
      '[data-section-chart="temperature"]',
    )!;
    expect(chart).not.toBeNull();
    expect(chart.tagName).toBe("BUTTON");
    expect(chart.getAttribute("data-entity-id")).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_tj",
    );
    expect(chart.getAttribute("aria-label")).toBe(
      "Open temperature chart entity details: sensor.jetson_orin_nx_16gb_temperature_tj",
    );
    mockChartRect(chart);
    const crosshair = chart.querySelector<SVGLineElement>(".chart-crosshair")!;
    const marker = chart.querySelector<HTMLElement>(".chart-marker")!;
    const tooltip = chart.querySelector<HTMLElement>(".chart-tooltip")!;
    const live = chartLive(chart);
    expect(tooltip.hasAttribute("hidden")).toBe(true);
    expect(tooltip.getAttribute("aria-hidden")).toBe("true");
    // live region sits beside the button, outside its accessible name
    expect(chart.querySelector(".chart-live")).toBeNull();

    const before = Date.now();
    dispatchPointer(chart, "pointermove", 50);
    const after = Date.now();
    expect(tooltip.hasAttribute("hidden")).toBe(false);
    expect(marker.hasAttribute("hidden")).toBe(false);
    expect(crosshair.hasAttribute("hidden")).toBe(false);
    // the middle history point sits at x=50 on the stretched box
    expect(crosshair.getAttribute("x1")).toBe("50.00");
    expect(tooltip.querySelector(".chart-tip-value")?.textContent).toBe(
      "45 °C",
    );
    expect(tooltip.querySelector(".chart-tip-time")?.textContent).not.toBe("");
    expect(tooltip.dataset.chartValue).toBe("45");
    const time = Number(tooltip.dataset.chartTime);
    expect(time).toBeGreaterThanOrEqual(
      Math.floor((before - 12 * 3600 * 1000) / 1000) - 2,
    );
    expect(time).toBeLessThanOrEqual(
      Math.floor((after - 12 * 3600 * 1000) / 1000) + 2,
    );
    expect(live.getAttribute("role")).toBe("status");
    expect(live.getAttribute("aria-live")).toBe("polite");
    expect(live.textContent).toContain("45 °C");

    dispatchPointer(chart, "pointerleave", 50);
    expect(tooltip.hasAttribute("hidden")).toBe(true);
    expect(marker.hasAttribute("hidden")).toBe(true);
    expect(crosshair.hasAttribute("hidden")).toBe(true);
    expect(live.textContent).toBe("");

    dispatchPointer(chart, "pointermove", 0);
    expect(tooltip.hasAttribute("hidden")).toBe(false);
    dispatchPointer(chart, "pointercancel", 0);
    expect(tooltip.hasAttribute("hidden")).toBe(true);

    dispatchPointer(chart, "pointermove", 100);
    expect(tooltip.hasAttribute("hidden")).toBe(false);
    chart.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Escape",
        bubbles: true,
        cancelable: true,
      }),
    );
    expect(tooltip.hasAttribute("hidden")).toBe(true);
    expect(live.textContent).toBe("");
  });

  it("section chart touch: pointerdown shows the readout and click still opens more-info", async () => {
    const hass = makeHass({
      history: {
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [1, 30],
          [0, 52],
        ],
      },
    });
    const el = await renderReady({ charts: { temperature: true } }, hass);
    const chart = shadow(el).querySelector<HTMLButtonElement>(
      'button[data-section-chart="temperature"]',
    )!;
    mockChartRect(chart);
    const tooltip = chart.querySelector<HTMLElement>(".chart-tooltip")!;
    const events = captureMoreInfo();

    dispatchPointer(chart, "pointerdown", 100, "touch");
    expect(tooltip.hasAttribute("hidden")).toBe(false);
    expect(tooltip.querySelector(".chart-tip-value")?.textContent).toBe(
      "52 °C",
    );

    chart.click();
    expect(events).toHaveLength(1);
    expect(moreInfoEntityId(events[0])).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_tj",
    );
  });

  it("section chart keyboard: arrows/Home/End step the readout, Escape clears, live region updates", async () => {
    const hass = makeHass({
      history: {
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [24, 30],
          [12, 45],
          [0, 52],
        ],
      },
    });
    const el = await renderReady({ charts: { temperature: true } }, hass);
    const chart = shadow(el).querySelector<HTMLButtonElement>(
      'button[data-section-chart="temperature"]',
    )!;
    mockChartRect(chart);
    const crosshair = chart.querySelector<SVGLineElement>(".chart-crosshair")!;
    const tooltip = chart.querySelector<HTMLElement>(".chart-tooltip")!;
    const live = chartLive(chart);
    const press = (key: string): KeyboardEvent => {
      const event = new KeyboardEvent("keydown", {
        key,
        bubbles: true,
        cancelable: true,
      });
      chart.dispatchEvent(event);
      return event;
    };
    const readout = (): string | null | undefined =>
      tooltip.querySelector(".chart-tip-value")?.textContent;

    press("ArrowRight");
    expect(readout()).toBe("30 °C");
    expect(live.textContent).toContain("30 °C");
    expect(crosshair.getAttribute("x1")).toBe("0.00");

    press("ArrowRight");
    expect(readout()).toBe("45 °C");
    expect(crosshair.getAttribute("x1")).toBe("50.00");

    press("End");
    expect(readout()).toBe("52 °C");
    expect(crosshair.getAttribute("x1")).toBe("100.00");

    press("ArrowLeft");
    expect(readout()).toBe("45 °C");

    press("Home");
    expect(readout()).toBe("30 °C");

    const escape = press("Escape");
    expect(escape.defaultPrevented).toBe(true);
    expect(tooltip.hasAttribute("hidden")).toBe(true);
    expect(live.textContent).toBe("");

    const right = press("ArrowRight");
    expect(right.defaultPrevented).toBe(true);
    expect(readout()).toBe("30 °C");
  });

  it("section chart tooltip: first show from right-edge pointer and keyboard End/ArrowLeft stays inside chart bounds", async () => {
    const hass = makeHass({
      history: {
        "sensor.jetson_orin_nx_16gb_temperature_tj": [
          [24, 30],
          [12, 45],
          [0, 52],
        ],
      },
    });
    const el = await renderReady({ charts: { temperature: true } }, hass);
    const chart = shadow(el).querySelector<HTMLButtonElement>(
      'button[data-section-chart="temperature"]',
    )!;
    const left = 805;
    const width = 458;
    mockChartRect(chart, left, width);
    const tooltip = chart.querySelector<HTMLElement>(".chart-tooltip")!;
    const tipWidth = 154;
    // Hidden tooltips report offsetWidth 0 (display:none); the fix must
    // reveal/measure before clamping, otherwise this reports 0 while hidden.
    Object.defineProperty(tooltip, "offsetWidth", {
      configurable: true,
      get: () => (tooltip.hasAttribute("hidden") ? 0 : tipWidth),
    });
    const expectInside = (): void => {
      expect(tooltip.hasAttribute("hidden")).toBe(false);
      const leftPx = Number.parseFloat(tooltip.style.left);
      expect(Number.isFinite(leftPx)).toBe(true);
      expect(leftPx).toBeGreaterThanOrEqual(4);
      expect(leftPx + tipWidth).toBeLessThanOrEqual(width - 4);
    };
    const press = (key: string): void => {
      chart.dispatchEvent(
        new KeyboardEvent("keydown", {
          key,
          bubbles: true,
          cancelable: true,
        }),
      );
    };

    // Pointer move to the right edge on the very first show.
    dispatchPointer(chart, "pointermove", left + width);
    expectInside();
    expect(Number.parseFloat(tooltip.style.left)).toBe(width - tipWidth - 4);

    dispatchPointer(chart, "pointerleave", left + width);
    expect(tooltip.hasAttribute("hidden")).toBe(true);

    // Keyboard End from idle (no prior cursor) also lands on the right edge.
    press("End");
    expectInside();
    expect(Number.parseFloat(tooltip.style.left)).toBe(width - tipWidth - 4);

    // Escape clears, then ArrowLeft from idle selects the last point again.
    press("Escape");
    expect(tooltip.hasAttribute("hidden")).toBe(true);
    press("ArrowLeft");
    expectInside();
    expect(Number.parseFloat(tooltip.style.left)).toBe(width - tipWidth - 4);
  });

  it("new device charts: power/engines/inference render defaults with honest tooltips", async () => {
    const hass = makeHass({
      health: true,
      inference: true,
      history: {
        "sensor.jetson_orin_nx_16gb_power_total": [
          [1, 30],
          [0, 38],
        ],
        "sensor.jetson_orin_nx_16gb_engine_vic_load": [
          [1, 2],
          [0, 4],
        ],
        "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second": [
          [1, 2],
          [0, 12.4],
        ],
        "sensor.jetson_orin_nx_16gb_token_savings_total": [
          [1, 0.1],
          [0, 0.25],
        ],
      },
    });
    const el = await renderReady(
      {
        charts: {
          power: true,
          engines: true,
          inference: true,
          costs: true,
        },
      },
      hass,
    );
    const expected: Array<[string, string, string]> = [
      ["power", "sensor.jetson_orin_nx_16gb_power_total", "38 W"],
      ["engines", "sensor.jetson_orin_nx_16gb_engine_vic_load", "4 %"],
      [
        "inference",
        "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second",
        "12.4 tok/s",
      ],
      [
        "costs",
        "sensor.jetson_orin_nx_16gb_token_savings_total",
        "€0.25",
      ],
    ];
    for (const [section, entityId, valueText] of expected) {
      const chart = panel(el, section)?.querySelector<HTMLButtonElement>(
        "button.section-chart",
      );
      expect(chart, section).not.toBeNull();
      expect(chart!.getAttribute("data-entity-id"), section).toBe(entityId);
      expect(
        chart!.querySelector("svg path.chart-line"),
        section,
      ).not.toBeNull();
      mockChartRect(chart!);
      dispatchPointer(chart!, "pointermove", 100);
      const tooltip = chart!.querySelector<HTMLElement>(".chart-tooltip")!;
      expect(
        tooltip.querySelector(".chart-tip-value")?.textContent,
        section,
      ).toBe(valueText);
    }
  });

  it("new device charts: false configs render no chart; foreign override falls back to default with one warning", async () => {
    const disabled = await renderReady(
      { charts: { power: false, engines: false, inference: false } },
      makeHass({ health: true, inference: true }),
    );
    expect(shadow(disabled).querySelectorAll("[data-section-chart]")).toHaveLength(
      0,
    );

    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const el = await renderReady(
        { charts: { power: "sensor.foreign_power" } },
        makeHass({
          history: {
            "sensor.jetson_orin_nx_16gb_power_total": [
              [1, 30],
              [0, 38],
            ],
          },
        }),
      );
      const chart = panel(el, "power")?.querySelector<HTMLButtonElement>(
        "button.section-chart",
      );
      expect(chart?.getAttribute("data-entity-id")).toBe(
        "sensor.jetson_orin_nx_16gb_power_total",
      );
      expect(warn).toHaveBeenCalledWith(
        expect.stringContaining("charts.power override"),
      );
    } finally {
      warn.mockRestore();
    }
  });

  it("hero: matched models render the device PNG, others the generic glyph", async () => {
    // Thor name → the inline data-URI render in the icon-box.
    const thor = await render({ name: "Jetson AGX Thor" }, makeHass());
    const img = shadow(thor).querySelector<HTMLImageElement>(".icon-box img");
    expect(img).not.toBeNull();
    expect(img!.src.startsWith("data:image/png;base64,")).toBe(true);
    // The default fixture is an Orin NX — no asset ⇒ generic device glyph.
    const nx = await render({}, makeHass());
    expect(shadow(nx).querySelector(".icon-box img")).toBeNull();
    expect(shadow(nx).querySelector(".icon-box svg")).not.toBeNull();
    expect(shadow(nx).querySelector(".icon-box svg.board-glyph")).toBeNull();
  });

  it("image_plate: bare hero by default, accent tile when true", async () => {
    // default (and explicit false): bare — no plate, media fills the box
    const bare = await render({ name: "Jetson AGX Thor" }, makeHass());
    expect(shadow(bare).querySelector(".icon-box")!.className).toContain("bare");
    const explicit = await render(
      { name: "Jetson AGX Thor", image_plate: false },
      makeHass(),
    );
    expect(
      shadow(explicit).querySelector(".icon-box")!.className,
    ).toContain("bare");
    // true ⇒ plated: the accent tile returns, glyph fallback included
    const plated = await render({ name: "Jetson AGX Thor", image_plate: true }, makeHass());
    expect(
      shadow(plated).querySelector(".icon-box")!.className,
    ).not.toContain("bare");
    const platedGlyph = await render({ image_plate: true }, makeHass());
    expect(
      shadow(platedGlyph).querySelector(".icon-box")!.className,
    ).not.toContain("bare");
  });

  it("temperature summary is the median of the visible zones", async () => {
    const el = await render({}, makeHass());
    const temperature = panel(el, "temperature")!;
    temperature.open = true;
    await el.updateComplete;
    // zones 39.9 / 52 / 42.5 / 43.1 → median 42.8
    expect(temperature.querySelector(".panel-summary")?.textContent).toBe("43 °C");
  });
});

describe("kebab menu (B3 — replaces the bottom row)", () => {
  async function openMenu(hass = makeHass({ fan: true })) {
    const el = await render({}, hass);
    shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
    await el.updateComplete;
    const menu = shadow(el).querySelector<HTMLDivElement>(".menu")!;
    return {
      el,
      menu,
      items: Array.from(
        menu.querySelectorAll<HTMLButtonElement>("[role=menuitem]"),
      ),
    };
  }

  it("closes on a pointerdown outside menu and button", async () => {
    const { el, menu } = await openMenu();
    expect(menu).not.toBeNull();
    document.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, composed: true }),
    );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
  });

  it("stays open for pointerdowns on the menu and the button", async () => {
    const { el, menu } = await openMenu();
    for (const target of [menu, shadow(el).querySelector(".menu-btn")!]) {
      target.dispatchEvent(
        new PointerEvent("pointerdown", { bubbles: true, composed: true }),
      );
      await el.updateComplete;
      expect(shadow(el).querySelector(".menu")).not.toBeNull();
    }
  });

  it("lists Device Page ┊ Clear Cache ┊ power trio, in order, every item iconified", async () => {
    const { menu, items } = await openMenu();
    expect(items.map((item) => item.textContent?.trim())).toEqual([
      "Device Page",
      "Clear Cache",
      "Shutdown",
      "Suspend",
      "Restart",
    ]);
    // Separators exactly between the three groups.
    expect(menu.querySelectorAll("hr")).toHaveLength(2);
    // Icons ride in the buttons (own stroke set, mdi vocabulary).
    for (const item of items) {
      expect(item.querySelector("svg")).not.toBeNull();
    }
  });

  it("omits absent groups without stranding separators", async () => {
    const hass = makeHass({
      omit: [
        "button.jetson_orin_nx_16gb_drop_cache",
        "button.jetson_orin_nx_16gb_restart",
        "button.jetson_orin_nx_16gb_shutdown",
        "button.jetson_orin_nx_16gb_suspend",
      ],
    });
    const { menu, items } = await openMenu(hass);
    expect(items.map((item) => item.textContent?.trim())).toEqual([
      "Device Page",
    ]);
    expect(menu.querySelectorAll("hr")).toHaveLength(0);
  });

  it("Device Page navigates to the HA device page (SPA history)", async () => {
    const { el } = await openMenu();
    const pushes: string[] = [];
    const events: string[] = [];
    const push = window.history.pushState.bind(window.history);
    window.history.pushState = ((data: unknown, title: string, url: string) => {
      pushes.push(String(url));
      push(data, title, url);
    }) as typeof window.history.pushState;
    window.addEventListener("location-changed", () => events.push("x"));
    const items = Array.from(
      shadow(el).querySelectorAll<HTMLButtonElement>("[role=menuitem]"),
    );
    items.find((item) => item.textContent?.includes("Device Page"))!.click();
    await el.updateComplete;
    expect(pushes).toEqual([`/config/devices/device/${DEVICE_ID}`]);
    expect(events).toEqual(["x"]);
    window.history.pushState = push;
  });

  it("Clear Cache / power items press their buttons; menu closes", async () => {
    const hass = makeHass({ fan: true });
    const { el } = await openMenu(hass);
    const press = (entity: string) => ({
      domain: "button",
      service: "press",
      data: { entity_id: `button.jetson_orin_nx_16gb_${entity}` },
    });
    // The menu closes on every action — reopen it per press (openMenu
    // above already opened the first one).
    for (const [label, entity] of [
      ["Clear Cache", "drop_cache"],
      ["Restart", "restart"],
      ["Shutdown", "shutdown"],
      ["Suspend", "suspend"],
    ] as const) {
      if (shadow(el).querySelector(".menu") === null) {
        shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
        await el.updateComplete;
        await el.updateComplete;
      }
      Array.from(
        shadow(el).querySelectorAll<HTMLButtonElement>("[role=menuitem]"),
      )
        .find((item) => item.textContent?.includes(label))!
        .click();
      await el.updateComplete;
      expect(hass.calls.at(-1)).toEqual(press(entity));
      expect(shadow(el).querySelector(".menu")).toBeNull();
    }
    expect(hass.calls).toEqual([
      press("drop_cache"),
      press("restart"),
      press("shutdown"),
      press("suspend"),
    ]);
  });

  it("no About surface remains anywhere on the card", async () => {
    const { el, items } = await openMenu();
    expect(items.map((item) => item.textContent?.trim())).not.toContain("About");
    // the popover + its hook are gone with the menu entry
    expect(shadow(el).querySelector(".about")).toBeNull();
    expect(shadow(el).textContent).not.toContain("trademarks");
  });

  it("a11y: aria-controls links to the menu id; haspopup/expanded kept; activation native", async () => {
    const closed = await render({}, makeHass({ fan: true }));
    const closedBtn = shadow(closed).querySelector<HTMLButtonElement>(
      ".menu-btn",
    )!;
    // a real <button>: Enter/Space/click activation is the platform's —
    // the open needs no key handler (APG menu-button, button variant)
    expect(closedBtn.tagName).toBe("BUTTON");
    expect(closedBtn.getAttribute("aria-expanded")).toBe("false");
    expect(closedBtn.getAttribute("aria-haspopup")).toBe("menu");
    const { el, menu } = await openMenu();
    const btn = shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!;
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    expect(btn.getAttribute("aria-controls")).toBe(menu.id);
    expect(menu.id).toBeTruthy();
  });

  it("a11y: ArrowDown/Up walk the items with wrap", async () => {
    const { el, items } = await openMenu();
    const key = (target: Element, k: string) =>
      target.dispatchEvent(
        new KeyboardEvent("keydown", { key: k, bubbles: true }),
      );
    items[0]!.focus();
    key(items[0]!, "ArrowDown");
    expect(shadow(el).activeElement).toBe(items[1]);
    key(items[1]!, "ArrowDown");
    expect(shadow(el).activeElement).toBe(items[2]);
    // wrap past the last
    items[items.length - 1]!.focus();
    key(items[items.length - 1]!, "ArrowDown");
    expect(shadow(el).activeElement).toBe(items[0]);
    // and backwards
    key(items[0]!, "ArrowUp");
    expect(shadow(el).activeElement).toBe(items[items.length - 1]);
  });

  it("a11y: Escape in the menu closes it and returns focus to the trigger", async () => {
    const { el, items } = await openMenu();
    items[1]!.focus();
    items[1]!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
    );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
    expect(shadow(el).activeElement).toBe(
      shadow(el).querySelector(".menu-btn"),
    );
  });

  it("a11y: Escape on the trigger closes the open menu", async () => {
    const { el } = await openMenu();
    shadow(el)
      .querySelector<HTMLButtonElement>(".menu-btn")!
      .dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
  });

  it("a11y: ArrowDown on the open trigger walks into the first item", async () => {
    const { el, items } = await openMenu();
    shadow(el)
      .querySelector<HTMLButtonElement>(".menu-btn")!
      .dispatchEvent(
        new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }),
      );
    expect(shadow(el).activeElement).toBe(items[0]);
  });

  it("short card: menu-open lifts the overflow clip so the dropdown is not clipped", async () => {
    const el = await render({ stats: "none", sections: [] }, makeHass({ fan: true }));
    const card = cardRoot(el);
    expect(getComputedStyle(card).overflow).toBe("hidden");
    shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).not.toBeNull();
    expect(card.classList.contains("menu-open")).toBe(true);
    expect(getComputedStyle(card).overflow).toBe("visible");
    document.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, composed: true }),
    );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
    expect(card.classList.contains("menu-open")).toBe(false);
    expect(getComputedStyle(card).overflow).toBe("hidden");
  });
});

describe("section controls", () => {
  it("jetson_clocks toggle → switch.turn_on/turn_off", async () => {
    const hass = makeHass();
    const el = await render({}, hass);
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    const toggle = clocks.querySelector<HTMLInputElement>(
      'input[type="checkbox"]',
    )!;
    expect(toggle.checked).toBe(true);
    toggle.checked = false;
    toggle.dispatchEvent(new Event("change"));
    await el.updateComplete;
    expect(hass.calls).toEqual([
      {
        domain: "switch",
        service: "turn_off",
        data: {
          entity_id: "switch.jetson_orin_nx_16gb_jetson_clocks_switch",
        },
      },
    ]);
  });

  it("power-mode select → select.select_option", async () => {
    const hass = makeHass();
    const el = await render({}, hass);
    const power = panel(el, "power")!;
    power.open = true;
    await el.updateComplete;
    const select = power.querySelector<HTMLSelectElement>("select")!;
    expect(select).not.toBeNull();
    select.value = "0W 5W";
    select.dispatchEvent(new Event("change"));
    await el.updateComplete;
    expect(hass.calls).toEqual([
      {
        domain: "select",
        service: "select_option",
        data: {
          entity_id: "select.jetson_orin_nx_16gb_power_mode",
          option: "0W 5W",
        },
      },
    ]);
  });

  it("fan preset select → fan.set_preset_mode (the only fan control)", async () => {
    const hass = makeHass({ fan: true });
    const el = await render({}, hass);
    const fan = panel(el, "fan")!;
    fan.open = true;
    await el.updateComplete;
    const select = fan.querySelector<HTMLSelectElement>("select")!;
    expect(select).not.toBeNull();
    expect(fan.querySelectorAll('input[type="range"]')).toHaveLength(0);
    select.value = "balanced";
    select.dispatchEvent(new Event("change"));
    await el.updateComplete;
    expect(hass.calls).toEqual([
      {
        domain: "fan",
        service: "set_preset_mode",
        data: {
          entity_id: "fan.jetson_orin_nx_16gb_fan",
          preset_mode: "balanced",
        },
      },
    ]);
  });

  it("offline: section selects and the toggle disable", async () => {
    const el = await render({}, makeHass({ connectivity: "off", fan: true }));
    for (const key of ["clocks", "fan"]) {
      panel(el, key)!.open = true;
    }
    await el.updateComplete;
    for (const key of ["clocks", "fan"]) {
      const details = panel(el, key)!;
      for (const select of details.querySelectorAll("select")) {
        expect(select.disabled).toBe(true);
      }
      for (const toggle of details.querySelectorAll<HTMLInputElement>(
        'input[type="checkbox"]',
      )) {
        expect(toggle.disabled).toBe(true);
      }
    }
  });
});

describe("registration", () => {
  it("registers window.customCards + stub config", () => {
    // Picker contract: the descriptor type is the BARE tag — HA's card
    // picker prepends `custom:` itself; a pre-prefixed descriptor
    // double-prefixes and the preview dies on whenDefined("custom:…").
    const descriptor = window.customCards?.find(
      (card) => card.type === "jolt-device-card",
    );
    expect(descriptor).toBeDefined();
    expect(descriptor?.preview).toBe(true);
    expect(
      window.customCards?.some((card) => card.type === "custom:jolt-device-card"),
    ).toBe(false);
    // The stub/config type KEEPS the prefix — that is the lovelace config
    // type the card's setConfig consumes.
    const hass = makeHass();
    const stub = JoltDeviceCard.getStubConfig(hass);
    expect(stub.type).toBe("custom:jolt-device-card");
    expect(stub.device).toBe(DEVICE_ID);
  });

  it("exposes the GUI editor via getConfigElement (lovelace hook)", async () => {
    const editor = await JoltDeviceCard.getConfigElement();
    expect(editor).toBeInstanceOf(JoltDeviceCardEditor);
    expect(editor.localName).toBe("jolt-device-card-editor");
  });

  it("editor config-changed (wrapped detail) updates the card", async () => {
    const el = await render({}, makeHass());
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: {
          config: { type: "custom:jolt-device-card", device: DEVICE_ID, variant: "tile" },
        },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBe("tile"); // legacy value persists in config
    expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
  });

  it("card listener consumes the HA shell shape (detail.config)", async () => {
    // The editors and HA's shell both emit {config}; the card's own
    // listener must read the same field — a bare detail is ignored.
    const el = await render({}, makeHass());
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { type: "custom:jolt-device-card", variant: "feature" },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBeUndefined(); // bare detail: no update
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: {
          config: { type: "custom:jolt-device-card", device: DEVICE_ID, variant: "feature" },
        },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBe("feature");
  });
});

describe("r10: inference section", () => {
  it("hidden entirely when no tps entity resolves; visible via the canonical gate", async () => {
    const bare = await render({}, makeHass());
    expect(panel(bare, "inference")).toBeNull();
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    expect(section).not.toBeNull();
    expect(section.getAttribute("data-panel")).toBe("inference");
    // canonical visibility: the sections list gate honors it
    const pruned = await render(
      { sections: ["temperature"] },
      makeHass({ inference: true }),
    );
    expect(panel(pruned, "inference")).toBeNull();
  });

  it("one row per server; the tok/s appears once; honest statuses", async () => {
    // pre-sweep shape: the retired litellm tps row still exists as a
    // no-throughput, counted, un-priced row
    const el = await render({}, makeHass({ inference: "pre-sweep" }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    const rows = [
      ...section.querySelectorAll<HTMLDivElement>(".inf-row"),
    ];
    expect(rows.map((r) => r.getAttribute("data-server"))).toEqual([
      "litellm:8000",
      "ollama:11434",
      "vllm:8000",
    ]);
    // live row: primary carries the ONLY tok/s; secondary is identity —
    // count + top model, never a second throughput
    const ollama = rows[1]!;
    expect(ollama.textContent).toContain("ollama · 11434");
    expect(
      ((ollama.textContent ?? "").match(/tok\/s/g) ?? []).length,
    ).toBe(1);
    // The value leads with the model, the sub is count-only
    expect(ollama.querySelector(".rval")?.textContent).toContain(
      "qwen2.5-coder:7b · 3.3 tok/s",
    );
    const sub = ollama.querySelector(".sub")!.textContent ?? "";
    expect(sub).toContain("2 models");
    expect(sub).not.toContain("top:");
    expect(sub.includes("tok/s")).toBe(false);
    // the dot is the REACHABILITY binary, not the tps reading
    expect(infDot(ollama)).toBe("live");
    // no-throughput rows carry ONE honest status each
    const litellm = rows[0]!;
    expect(litellm.querySelector(".rval")?.textContent).toContain("—");
    expect(litellm.querySelector(".sub")?.textContent).toContain("17 models");
    expect(litellm.querySelector(".priced")).toBeNull();
    expect(infDot(litellm)).toBe("live");
    const vllm = rows[2]!;
    expect(vllm.querySelector(".sub")?.textContent).toContain(
      "auth required",
    );
    expect(vllm.querySelector(".sub")?.textContent).not.toContain("no data");
    expect(infDot(vllm)).toBe("live");
  });

  it("empty/whitespace throughput state renders —, not 0.0 tok/s", async () => {
    const hass = makeHass({ inference: true });
    const tps = hass.states[
      "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second"
    ]!;
    tps.state = "   ";
    delete tps.attributes["completion_tps"];
    const el = await render({}, hass);
    const row = panel(el, "inference")!.querySelector(
      '[data-server="ollama:11434"]',
    )!;
    expect(row.querySelector(".rval")?.textContent).toContain("—");
    expect(row.textContent).not.toContain("0.0 tok/s");
  });

  it("footer chips: per-sensor hooks, hub currency, wrapped values", async () => {
    const full = await render({}, makeHass({ inference: true }));
    const footer = panel(full, "inference")!.querySelector(".inf-footer")!;
    expect(footer.getAttribute("data-inference-footer")).toBe("");
    const chip = (kind: string) =>
      footer.querySelector<HTMLSpanElement>(`[data-chip="${kind}"]`);
    // precision per contract: J/t 3 dp, cost 3 dp, savings 2 dp — and the
    // symbol binds the HUB currency (EUR), never a hardcoded $
    expect(chip("joules")!.querySelector(".cval")?.textContent).toBe("0.002");
    expect(chip("local")!.querySelector(".cval")?.textContent).toBe("€0.050");
    expect(chip("saved")!.querySelector(".cval")?.textContent).toBe("€0.25");
    expect(chip("saved")!.querySelector(".clabel")?.textContent).toBe(
      "saved",
    );
    expect(chip("joules")!.querySelector(".cicon")).toBeTruthy();
    // The fixture carries the full economics — cloud valued
    expect(chip("cloud")!.querySelector(".cval")?.textContent).toBe("€0.070");
    expect(
      chip("cloud")!.querySelector(".cval")?.classList.contains("none"),
    ).toBe(false);
    expect(chip("saved")!.querySelector(".cval")?.classList.contains("none")).toBe(
      false,
    );

    const bare = await render({}, makeHass());
    expect(panel(bare, "inference")).toBeNull();
  });

  it("collapse state rides the shared per-device persistence", async () => {
    localStorage.clear();
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    section.open = true;
    section.dispatchEvent(new Event("toggle"));
    await el.updateComplete;
    expect(
      localStorage.getItem(`jolt-card:${DEVICE_ID}:inference`),
    ).toBe("open");
    const again = await render({}, makeHass({ inference: true }));
    expect(panel(again, "inference")?.open).toBe(true);
    localStorage.clear();
  });

  it("snapshots: the inference section markup", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    expect(
      snapshotHtml(el).match(
        /<details class="panel" data-panel="inference"[^>]*>[\s\S]*<\/details>/,
      )?.[0],
    ).toMatchSnapshot();
  });
});

describe("r11 CR: legacy / degrade coverage", () => {
  it("port-less binary drives the dot; counts degrade to attrs; priced marks silent servers", async () => {
    const el = await render({}, makeHass({ inference: "legacy" }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    const rows = [
      ...section.querySelectorAll<HTMLDivElement>(".inf-row"),
    ];
    expect(rows.map((r) => r.getAttribute("data-server"))).toEqual([
      "litellm:8000",
      "ollama:11434",
      "sglang:30000",
      "vllm:8000",
    ]);
    // the PORT-LESS binary (`llm_ollama`) is reachability enough — dot live
    const ollama = rows[1]!;
    expect(infDot(ollama)).toBe("live");
    // count degraded to the attr keys ⇒ count sub + model-led value
    expect(ollama.querySelector(".rval")?.textContent).toContain(
      "qwen2.5-coder:7b · 12.4 tok/s",
    );
    expect(ollama.querySelector(".sub")?.textContent).toContain("2 models");
    // authed + countless → the auth status, from the port-less binary
    expect(rows[3]!.querySelector(".sub")?.textContent).toContain(
      "auth required",
    );
    expect(infDot(rows[3]!)).toBe("live");
    // not-live but priced: count falls to the single attr key, dot marks
    const litellm = rows[0]!;
    expect(litellm.querySelector(".sub")?.textContent).toContain("1 model");
    expect(litellm.querySelector(".priced")).not.toBeNull();
    // no binary no count → plain no data, muted dot (tps-degrade path)
    const sglang = rows[2]!;
    expect(sglang.querySelector(".sub")?.textContent).toContain("no data");
    expect(infDot(sglang)).toBe("muted");
  });

  it("currency falls back to the sensor unit when the hub config is silent", async () => {
    const el = await render(
      {},
      makeHass({ inference: true, currency: null }),
    );
    const owned = panel(el, "inference")!.querySelector('[data-chip="local"]');
    expect(owned?.querySelector(".cval")?.textContent).toBe("$0.050");
  });
});

describe("r12: litellm tps demotion transition", () => {
  it("both registry shapes pinned: litellm tps present ⇒ row; absent ⇒ none", async () => {
    // Pre-sweep shape — the metadata source still carries a tps entity
    const preSweep = await render({}, makeHass({ inference: "pre-sweep" }));
    expect(
      [...panel(preSweep, "inference")!.querySelectorAll(".inf-row")]
        .map((r) => r.getAttribute("data-server")),
    ).toContain("litellm:8000");

    // Post-sweep shipped runtime — the tps entity was swept, binary +
    // count remain: no litellm row, the section renders from the engines
    // alone
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    expect(
      [...section.querySelectorAll(".inf-row")].map((r) =>
        r.getAttribute("data-server"),
      ),
    ).toEqual(["ollama:11434", "vllm:8000"]);
    expect(section.querySelector(".panel-summary")?.textContent).toContain(
      "2 servers",
    );
  });

  it("r13: no lifetime render at all — identity/status subs only", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    // The lifetime tail is gone: no hook, no second rate
    expect(section.querySelectorAll("[data-lifetime]").length).toBe(0);
    const rows = [...section.querySelectorAll(".inf-row")];
    const ollama = rows.find((r) => r.getAttribute("data-server") === "ollama:11434")!;
    expect(
      ((ollama.textContent ?? "").match(/tok\/s/g) ?? []).length,
    ).toBe(1);
    expect(ollama.querySelector(".rval")?.textContent).toContain(
      "qwen2.5-coder:7b ·",
    );
    expect(ollama.querySelector(".sub")?.textContent).toContain("2 models");
  });

  it("footer chips: four always, dash when unavailable, titles shipped", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    const footer = section.querySelector(".inf-footer")!;
    expect(footer.getAttribute("data-inference-footer")).toBe("");
    const kinds = [...footer.querySelectorAll("[data-chip]")].map((c) =>
      c.getAttribute("data-chip"),
    );
    expect(kinds).toEqual(["joules", "local", "cloud", "saved"]);
    for (const chip of footer.querySelectorAll<HTMLSpanElement>(
      "[data-chip]",
    )) {
      expect(
        chip.querySelector(".cval")?.textContent?.length,
      ).toBeGreaterThan(0);
    }
    const cloud = footer.querySelector('[data-chip="cloud"]')!;
    // the post-sweep runtime fixture keeps the full rollups ⇒ cloud valued
    expect(cloud.querySelector(".cval")?.textContent).toBe("€0.070");
    expect(
      cloud.querySelector(".cval")?.classList.contains("none"),
    ).toBe(false);
    expect(cloud.getAttribute("title")).toBe(
      "litellm tariff parity for the same mix (cached tokens at the cloud cache rate)",
    );
    expect(
      footer.querySelector('[data-chip="saved"]')!.getAttribute("title"),
    ).toBe(
      "cloud − local, accrued over served tokens in token_savings_total",
    );
    expect(section.querySelectorAll("[data-lifetime]").length).toBe(0);
  });

  it("power/clocks split: keys, gate and legacy lists", async () => {
    const el = await render({}, makeHass({ fan: true }));
    expect(panel(el, "clocks")).not.toBeNull();
    expect(panel(el, "power")).not.toBeNull();
    const pruned = await render(
      { sections: ["temperature"] },
      makeHass({ fan: true }),
    );
    expect(panel(pruned, "power")).toBeNull();
    expect(panel(pruned, "clocks")).toBeNull();
  });
});

describe("r12b: cost-suffix transition (owned → local)", () => {
  it("the legacy suffix alone still feeds the chip; the pair prefers local", async () => {
    const legacyOnly = await render(
      {},
      makeHass({
        inference: true,
        omit: ["sensor.jetson_orin_nx_16gb_token_cost_local"],
      }),
    );
    const legacySection = panel(legacyOnly, "inference")!;
    expect(
      legacySection.querySelector('[data-chip="local"] .cval')?.textContent,
    ).toBe("€0.050");

    // both present (the sweep window): the chip renders once, from local
    const both = await render({}, makeHass({ inference: true }));
    const bothSection = panel(both, "inference")!;
    expect(bothSection.querySelectorAll('[data-chip="local"]').length).toBe(1);
    expect(
      bothSection.querySelector('[data-chip="local"] .cval')?.textContent,
    ).toBe("€0.050");
  });
});

describe("r14: decode headline", () => {
  const TPS = "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second";

  const ollamaRow = (el: Awaited<ReturnType<typeof render>>) =>
    [...panel(el, "inference")!.querySelectorAll(".inf-row")].find(
      (r) => r.getAttribute("data-server") === "ollama:11434",
    )!;

  it("tensorfold engine row: icon, model attribution, total fallback when decode is 0", async () => {
    const hass = makeHass({ inference: true });
    const pfx = "jetson_orin_nx_16gb_";
    const put = (
      domain: string,
      suffix: string,
      value: string,
      attrs: Record<string, unknown> = {},
    ): void => {
      const id = `${domain}.${pfx}${suffix}`;
      hass.states[id] = {
        entity_id: id,
        state: value,
        attributes: attrs,
        last_changed: "",
        last_updated: "",
      };
      (hass.entities as Record<string, HaEntityRegistryEntry>)[id] = {
        entity_id: id,
        device_id: DEVICE_ID,
        platform: "jolt",
      };
      hass.registry.push({
        entity_id: id,
        device_id: DEVICE_ID,
        platform: "jolt",
        unique_id: `${DEVICE_ID}-${suffix}`,
      });
    };
    put("sensor", "llm_tensorfold_8888_tokens_per_second", "42.0", {
      completion_tps: 0,
      prompt_tps: 42.0,
      models: {
        "DeepSeek-V4.1-Flash-1214-DERISKED": {
          tok_s: 42.0,
          prompt: 41.0,
          completion: 1.0,
        },
      },
    });
    put("sensor", "llm_tensorfold_8888_models", "1");
    put("binary_sensor", "llm_tensorfold_8888", "on", {
      port: 8888,
      auth_required: false,
    });
    const el = await render({}, hass);
    const row = [
      ...panel(el, "inference")!.querySelectorAll(".inf-row"),
    ].find((r) => r.getAttribute("data-server") === "tensorfold:8888")!;
    expect(row.textContent).toContain("tensorfold · 8888");
    expect(row.querySelector(".rval")?.textContent).toContain(
      "DeepSeek-V4.1-Flash-1214 · 42.0 tok/s",
    );
    expect(row.querySelector(".panel-icon svg")).not.toBeNull();
  });

  it("prefers backend display_name for the inference headline", async () => {
    const hass = makeHass({ inference: true });
    (hass.states[TPS]!.attributes as Record<string, unknown>)["models"] = {
      "legacy-model-DERISKED": {
        tok_s: 5,
        prompt: 4,
        completion: 1,
        display_name: "Legacy Alias",
      },
      "fast-model-ABLITERATED": {
        tok_s: 20,
        prompt: 15,
        completion: 5,
        display_name: "Fast Alias",
      },
    };
    const rval =
      ollamaRow(await render({}, hass)).querySelector(".rval")?.textContent ??
      "";
    expect(rval).toContain("Fast Alias · 3.3 tok/s");
    expect(rval).not.toContain("fast-model");
  });

  it("completion_tps attr is the headline; NaN and absence fall back", async () => {
    // attr present + finite ⇒ the decode rate, not the total
    const el = await render({}, makeHass({ inference: true }));
    const rval = ollamaRow(el).querySelector(".rval")?.textContent ?? "";
    expect(rval).toContain("3.3 tok/s");
    expect(rval).not.toContain("12.4");

    // attr present but non-numeric ⇒ the total state
    const nanHass = makeHass({ inference: true });
    (nanHass.states[TPS]!.attributes as Record<string, unknown>)[
      "completion_tps"
    ] = "12.4-ish";
    expect(
      ollamaRow(await render({}, nanHass))
        .querySelector(".rval")
        ?.textContent,
    ).toContain("12.4 tok/s");

    // attr absent (legacy fixture carries none) ⇒ the total state
    expect(
      ollamaRow(await render({}, makeHass({ inference: "legacy" })))
        .querySelector(".rval")
        ?.textContent,
    ).toContain("12.4 tok/s");
  });
});

describe("r14b: currency placement + tooltip pins", () => {
  it("suffix conventions render through the card (PLN via hub config)", async () => {
    const el = await render({}, makeHass({ inference: true, currency: "PLN" }));
    const local = panel(el, "inference")!.querySelector('[data-chip="local"]');
    expect(local?.querySelector(".cval")?.textContent).toBe("0.050 z\u0142");
  });

  it("every chip carries a title with its key phrase", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const footer = panel(el, "inference")!.querySelector(".inf-footer")!;
    const title = (kind: string) =>
      footer.querySelector(`[data-chip="${kind}"]`)?.getAttribute("title") ?? "";
    for (const kind of ["joules", "local", "cloud", "saved"]) {
      expect(title(kind).length).toBeGreaterThan(0);
    }
    expect(title("joules")).toContain("power draw");
    expect(title("local")).toContain("Marginal energy cost per 1M tokens");
    expect(title("cloud")).toContain("tariff parity");
    expect(title("saved")).toContain("token_savings_total");
  });
});

describe("r15: costs section", () => {
  const row = (el: Awaited<ReturnType<typeof render>>, key: string) =>
    panel(el, "costs")?.querySelector(`[data-cost-row="${key}"]`);

  it("gating: absent without entities; rows; partial via omit", async () => {
    const bare = await render({}, makeHass({ inference: "legacy" }));
    expect(panel(bare, "costs")).toBeNull();

    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "costs")!;
    section.open = true;
    await el.updateComplete;
    expect([...section.querySelectorAll("[data-cost-row]")].map((r) => r.getAttribute("data-cost-row"))).toEqual([
      "local",
      "cloud",
      "saved rate",
      "saved total",
      "spent",
      "energy",
      "inference energy",
      "idle energy",
      "energy cost",
    ]);
    // Header summary leads with Saved — the value is token_savings_total.
    expect(section.querySelector(".panel-summary")?.textContent).toMatch(/^Saved/);

    const pruned = await render(
    {},
      makeHass({
        inference: true,
        omit: ["sensor.jetson_orin_nx_16gb_token_spend_total"],
      }),
    );
    expect(prunedPanelRow(pruned, "spent")).toBeNull();
    expect(prunedPanelRow(pruned, "local")).not.toBeNull();
  });

  it("values: hub-currency placement, per-row precision, dash on unknown", async () => {
    const el = await render({}, makeHass({ inference: true }));
    expect(row(el, "local")?.querySelector(".rval")?.textContent).toBe("€0.050");
    expect(row(el, "cloud")?.querySelector(".rval")?.textContent).toBe("€0.070");
    expect(row(el, "saved rate")?.querySelector(".rval")?.textContent).toBe("€0.020");
    expect(row(el, "saved total")?.querySelector(".rval")?.textContent).toBe("€0.25");
    expect(row(el, "spent")?.querySelector(".rval")?.textContent).toBe("€1.10");
    expect(row(el, "energy")?.querySelector(".rval")?.textContent).toBe("1.234 kWh");
    expect(
      row(el, "inference energy")?.querySelector(".rval")?.textContent,
    ).toBe("0.800 kWh");
    expect(row(el, "idle energy")?.querySelector(".rval")?.textContent).toBe(
      "0.434 kWh",
    );
    expect(row(el, "energy cost")?.querySelector(".rval")?.textContent).toBe(
      "€4.44",
    );
    // the label title carries the one-line derivation
    expect(row(el, "saved total")?.querySelector(".rlabel")?.getAttribute("title")).toContain(
      "accrued",
    );

    // External meter rows render only when their entities exist.
    const meterHass = makeHass({ inference: true });
    const meterId = "sensor.jetson_orin_nx_16gb_external_energy";
    const base = meterHass.states["sensor.jetson_orin_nx_16gb_energy"]!;
    meterHass.states[meterId] = {
      ...base,
      entity_id: meterId,
      state: "12.5",
      attributes: {
        ...base.attributes,
        unit_of_measurement: "kWh",
        source_entity: "sensor.wall_meter",
      },
    };
    const meterEntities = meterHass.entities;
    if (meterEntities !== undefined && !Array.isArray(meterEntities)) {
      meterEntities[meterId] = {
        entity_id: meterId,
        device_id: DEVICE_ID,
      } as HaEntityRegistryEntry;
    }
    meterHass.registry.push({
      entity_id: meterId,
      device_id: DEVICE_ID,
      unique_id: `${DEVICE_ID}-external_energy`,
    } as HaEntityRegistryEntry);
    const meterEl = await render({}, meterHass);
    expect(
      row(meterEl, "total usage")?.querySelector(".rval")?.textContent,
    ).toBe("12.500 kWh");

    const dashHass = makeHass({ inference: true });
    dashHass.states["sensor.jetson_orin_nx_16gb_token_spend_total"]!.state = "unknown";
    expect(
      row(await render({}, dashHass), "spent")?.querySelector(".rval")?.textContent,
    ).toBe("—");
  });

  it("ledger: per_model only, saved-desc sort, cap 12 + tail", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const ledger = panel(el, "costs")!.querySelector("[data-model-ledger]")!;
    const names = [...ledger.querySelectorAll(".ledger-row > span:first-child")].map(
      (n) => n.textContent,
    );
    expect(names).toEqual(["qwen2.5-coder:7b", "llama3.1:8b", "phi:3.1"]);
    // tokens compact, saved money-placed
    expect(ledger.textContent).toContain("2.1M");
    expect(ledger.textContent).toContain("€0.18");

    // cap: 15 attr rows ⇒ 12 rendered + the +3 tail
    const capped = makeHass({ inference: true });
    const perModel: Record<string, { saved_total: number; tokens: number }> = {};
    for (let index = 0; index < 15; index++) {
      perModel[`m${index}:tag`] = { saved_total: 1 - index * 0.01, tokens: 1000 * index };
    }
    capped.states["sensor.jetson_orin_nx_16gb_token_savings_total"]!.attributes[
      "per_model"
    ] = perModel;
    const cappedLedger = panel(await render({}, capped), "costs")!.querySelector(
      "[data-model-ledger]",
    )!;
    expect(cappedLedger.querySelectorAll(".ledger-row").length).toBe(12);
    expect(cappedLedger.querySelector(".ledger-more")?.textContent).toContain("+3 more");

    // no attr ⇒ no ledger
    const plain = makeHass({ inference: true });
    delete (plain.states["sensor.jetson_orin_nx_16gb_token_savings_total"]!
      .attributes as Record<string, unknown>)["per_model"];
    expect(
      panel(await render({}, plain), "costs")!.querySelector("[data-model-ledger]"),
    ).toBeNull();
  });

  it("ledger: display_name preferred, legacy suffix fallback, sort semantics unchanged", async () => {
    const hass = makeHass({ inference: true });
    hass.states["sensor.jetson_orin_nx_16gb_token_savings_total"]!.attributes[
      "per_model"
    ] = {
      "legacy-DERISKED": { saved_total: 0.30, tokens: 1000 },
      "zeta:key": {
        saved_total: 0.20,
        tokens: 2000,
        display_name: "Zeta Preferred",
      },
      "alpha:key": {
        saved_total: 0.10,
        tokens: 3000,
        display_name: "Alpha Preferred",
      },
      "b-tie": {
        saved_total: 0.05,
        tokens: 4000,
        display_name: "AAA Shown",
      },
      "a-tie": {
        saved_total: 0.05,
        tokens: 5000,
        display_name: "ZZZ Shown",
      },
    };
    const el = await render({}, hass);
    const ledger = panel(el, "costs")!.querySelector("[data-model-ledger]")!;
    const names = [...ledger.querySelectorAll(".ledger-row > span:first-child")].map(
      (n) => n.textContent,
    );
    expect(names).toEqual([
      "legacy",
      "Zeta Preferred",
      "Alpha Preferred",
      "ZZZ Shown",
      "AAA Shown",
    ]);
    expect(ledger.textContent).not.toContain("DERISKED");
  });

  it("ledger: null/undefined/non-number saved_total renders —; 0 renders €0.00", async () => {
    const hass = makeHass({ inference: true });
    const perModel: Record<string, { saved_total?: unknown; tokens?: unknown }> = {
      "positive:1": { saved_total: 0.25, tokens: 1000 },
      "zero:1": { saved_total: 0, tokens: 500 },
      "null:1": { saved_total: null, tokens: 100 },
      "undef:1": { tokens: 100 },
      "string:1": { saved_total: "0.50", tokens: 100 },
      "nan:1": { saved_total: Number.NaN, tokens: 100 },
      "inf:1": { saved_total: Number.POSITIVE_INFINITY, tokens: 100 },
    };
    hass.states["sensor.jetson_orin_nx_16gb_token_savings_total"]!.attributes[
      "per_model"
    ] = perModel;
    const el = await render({}, hass);
    const ledger = panel(el, "costs")!.querySelector("[data-model-ledger]")!;
    const savedFor = (name: string): string | undefined => {
      const row = [...ledger.querySelectorAll(".ledger-row")].find(
        (candidate) => candidate.querySelector("span")?.textContent === name,
      );
      return row?.querySelectorAll("span")[2]?.textContent ?? undefined;
    };
    expect(savedFor("positive:1")).toBe("€0.25");
    expect(savedFor("zero:1")).toBe("€0.00");
    expect(savedFor("null:1")).toBe("—");
    expect(savedFor("undef:1")).toBe("—");
    expect(savedFor("string:1")).toBe("—");
    expect(savedFor("nan:1")).toBe("—");
    expect(savedFor("inf:1")).toBe("—");
  });

  it("charts: costs keys the totals; persistence rides the shared store", async () => {
    const hass = makeHass({ inference: true });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    const resolution = resolveChart("costs", true, resolved, () => true);
    expect(resolution.entityId).toBe(
      "sensor.jetson_orin_nx_16gb_token_savings_total",
    );

    localStorage.clear();
    const el = await render({}, makeHass({ inference: true }));
    const section = panel(el, "costs")!;
    section.open = true;
    section.dispatchEvent(new Event("toggle"));
    await el.updateComplete;
    expect(localStorage.getItem(`jolt-card:${DEVICE_ID}:costs`)).toBe("open");
    const again = await render({}, makeHass({ inference: true }));
    expect(again && panel(again, "costs")?.open).toBe(true);
    localStorage.clear();
  });
});

function prunedPanelRow(
  el: Awaited<ReturnType<typeof render>>,
  key: string,
): Element | null {
  return panel(el, "costs")?.querySelector(`[data-cost-row="${key}"]`) ?? null;
}

describe("r17: CPU display smoothing", () => {
  it("two consecutive updates render the smoothed value, not the raw", async () => {
    resetEmaChains();
    const hass = makeHass({});
    const cpu = "sensor.jetson_orin_nx_16gb_cpu_utilization";
    const el = await render({}, hass);
    // seed render: the raw value, exactly
    const chip = el.shadowRoot?.querySelector('[data-stat="cpu"]')?.textContent ?? "";
    expect(Number(chip.match(/(\d+\.?\d*)/)?.[1])).toBe(
      Math.round(Number(hass.states[cpu]?.state ?? 0)),
    );
    // second render: hass push 5 → 42 ⇒ the EMA blend, neither extreme
    hass.states[cpu]!.state = "42";
    el.hass = hass;
    await el.updateComplete;
    const second = Number(
      (
        el.shadowRoot?.querySelector('[data-stat="cpu"]')?.textContent ?? ""
      ).match(/(\d+\.?\d*)/)?.[1],
    );
    expect(second).toBeGreaterThan(5);
    expect(second).toBeLessThan(42);
  });
});

describe("r18: config order, hero default, diagnostics label, tooltips", () => {
  const keysOf = (el: JoltDeviceCard): string[] =>
    [
      ...(el.shadowRoot?.querySelectorAll<HTMLDetailsElement>("details.panel") ??
        []),
    ].map((details) => details.getAttribute("data-panel") ?? "");

  /** Mount WITHOUT the suite's chip pin — the keyless default path. */
  const raw = async (config: Record<string, unknown>) => {
    const el = document.createElement("jolt-device-card") as JoltDeviceCard;
    el.setConfig({
      type: "custom:jolt-device-card",
      device: DEVICE_ID,
      ...config,
    } as never);
    el.hass = makeHass({});
    document.body.appendChild(el);
    await el.updateComplete;
    await el.updateComplete;
    return el;
  };

  it("sections render in CONFIG order; listed-only per the r7 gate", async () => {
    resetEmaChains();
    const base = keysOf(await render({}, makeHass({ fan: true })));
    expect(base.length).toBeGreaterThan(2);
    const reordered = await render(
      { sections: ["fan", "temperature"] },
      makeHass({ fan: true }),
    );
    // listed keys lead IN ORDER; unlisted keys do not render at all
    // (only listed sections render, still data-gated)
    expect(keysOf(reordered)).toEqual(["fan", "temperature"]);
  });

  it("duplicate and unknown section keys collapse; a full list reorders", async () => {
    resetEmaChains();
    const base = keysOf(await render({}, makeHass({ fan: true })));
    const el = await render(
      {
        sections: [
          "network",
          "network",
          "wibble",
          ...base,
        ] as JoltDeviceCardConfig["sections"],
      },
      makeHass({ fan: true }),
    );
    // dedupe keeps the FIRST occurrence; unknown keys drop; the rest of
    // the listed canonical set keeps its relative order
    expect(keysOf(el)).toEqual([
      "network",
      ...base.filter((key) => key !== "network"),
    ]);
  });

  it("keyless hero resolves circles (detailed chrome); explicit survives", async () => {
    resetEmaChains();
    const keyless = await raw({});
    expect(cardRoot(keyless).getAttribute("data-variant")).toBe("detailed");
    expect(shadow(keyless).querySelector(".circle-stat")).not.toBeNull();
    const explicit = await raw({ stats: "chips" });
    expect(cardRoot(explicit).getAttribute("data-variant")).toBe("chip");
    expect(shadow(explicit).querySelector(".mini-stat")).not.toBeNull();
  });

  it("collapsed diagnostics names the figure: Jetpack <version>", async () => {
    resetEmaChains();
    const el = await render({}, makeHass({}));
    expect(
      panel(el, "diagnostics")?.querySelector(".panel-summary")?.textContent,
    ).toContain("Jetpack 6.2");
  });

  it("diagnostics without the jetpack entity falls back to the bare dash", async () => {
    resetEmaChains();
    const el = await render(
      {},
      makeHass({ omit: ["sensor.jetson_orin_nx_16gb_board_jetpack"] }),
    );
    expect(
      panel(el, "diagnostics")?.querySelector(".panel-summary")?.textContent,
    ).toBe("—");
  });

  it("metric surfaces carry plain-language titles (spot-check)", async () => {
    resetEmaChains();
    const chip = await render({}, makeHass({}));
    expect(
      shadow(chip)
        .querySelector<HTMLElement>('[data-stat="cpu"]')
        ?.getAttribute("title"),
    ).toBe("CPU utilization across all cores");
    const bars = await render({ stats: "bars" }, makeHass({}));
    expect(
      shadow(bars)
        .querySelector<HTMLElement>('.metric[data-stat="cpu"]')
        ?.getAttribute("title"),
    ).toBe("CPU utilization across all cores");
    const temperatureRow = panel(bars, "temperature")?.querySelector<HTMLElement>(
      ".row[title]",
    );
    expect(temperatureRow?.getAttribute("title")).toBe(
      "Zone temperature from the onboard thermal sensors",
    );
    const diagRow = panel(bars, "diagnostics")?.querySelector<HTMLElement>(
      ".row[title]",
    );
    expect(diagRow?.getAttribute("title") ?? "").not.toBe("");
  });
});

describe("r19: order-bearing hero gauges", () => {
  const heroKeys = (el: JoltDeviceCard, tileSelector: string): string[] =>
    [
      ...(el.shadowRoot?.querySelectorAll(`${tileSelector}[data-stat]`) ?? []),
    ].map((tile) => (tile as Element).getAttribute("data-stat") ?? "");

  it("heroStatKeys: array = membership+order; map = default five + opt-in; absent = default five; available gates", () => {
    const all = ["cpu", "gpu", "memory", "power"];
    // array: dedupe + unknown-drop, ORDER verbatim
    expect(
      heroStatKeys(["power", "cpu", "wibble", "power"], GAUGE_KEYS, all),
    ).toEqual(["power", "cpu"]);
    // legacy map: defaults are the five hero stats in default order;
    // `false` hides; extra gauges stay off unless explicitly true
    expect(heroStatKeys({ gpu: false }, GAUGE_KEYS, all)).toEqual([
      "cpu",
      "memory",
      "power",
    ]);
    // absent: the five defaults (GPU, CPU, MEMORY, PWR, FAN), data-gated
    expect(heroStatKeys(undefined, GAUGE_KEYS, all)).toEqual([
      "gpu",
      "cpu",
      "memory",
      "power",
    ]);
    const withExtras = [
      "cpu",
      "gpu",
      "memory",
      "power",
      "fan",
      "gpu_temp",
      "prefill",
    ];
    expect(heroStatKeys(undefined, GAUGE_KEYS, withExtras)).toEqual([
      "gpu",
      "cpu",
      "memory",
      "power",
      "fan",
    ]);
    expect(
      heroStatKeys({ gpu_temp: true, prefill: false }, GAUGE_KEYS, withExtras),
    ).toEqual(["gpu", "cpu", "memory", "power", "fan", "gpu_temp"]);
    // the availability intersection data-gates
    expect(heroStatKeys(["gpu"], GAUGE_KEYS, ["cpu", "power"])).toEqual([]);
    expect(heroStatKeys(["power", "gpu"], GAUGE_KEYS, ["gpu"])).toEqual(["gpu"]);
  });

  it("reordered gauges render reordered tiles; unlisted stats hide", async () => {
    resetEmaChains();
    const el = await render({ gauges: ["power", "cpu"] }, makeHass({}));
    expect(heroKeys(el, ".mini-stat")).toEqual(["power", "cpu"]);
  });

  it("legacy map arm: default five minus false; optional gauges stay off", async () => {
    resetEmaChains();
    const el = await render({ gauges: { gpu: false } }, makeHass({}));
    expect(heroKeys(el, ".mini-stat")).toEqual([
      "cpu",
      "memory",
      "power",
    ]);
  });

  it("data-gate: a listed stat without its entity hides (r7 contract)", async () => {
    resetEmaChains();
    const el = await render(
      { gauges: ["power", "cpu"] },
      makeHass({ omit: ["sensor.jetson_orin_nx_16gb_power_total"] }),
    );
    expect(heroKeys(el, ".mini-stat")).toEqual(["cpu"]);
  });

  it("the order holds in the circles hero too", async () => {
    resetEmaChains();
    const el = await render(
      { stats: "circles", gauges: ["power", "memory"] },
      makeHass({}),
    );
    expect(heroKeys(el, ".circle-stat")).toEqual(["power", "memory"]);
  });
});

describe("r20: envelope-driven power bars", () => {
  const POWER_ID = "sensor.jetson_orin_nx_16gb_power_total";

  const withEnvelope = (value: unknown): ReturnType<typeof makeHass> => {
    const hass = makeHass({});
    const power = hass.states[POWER_ID]!;
    power.attributes = { ...power.attributes, max_power_w: value };
    return hass;
  };

  /** the rendered fill width % of the onboard power metric bar */
  const barPct = (el: JoltDeviceCard): number =>
    Number.parseInt(
      shadow(el)
        .querySelector<HTMLElement>('.metric[data-stat="power"] .fill')
        ?.style.width ?? "0",
      10,
    );

  it("the denominator is the max_power_w attr", async () => {
    resetEmaChains();
    // mock watts 38; envelope 50 ⇒ 76 % (legacy 60 would render 63 %)
    const el = await render({ stats: "bars" }, withEnvelope(50));
    expect(barPct(el)).toBe(76);
  });

  it("absent attr ⇒ the legacy 60 W scale, byte-identical render", async () => {
    resetEmaChains();
    const el = await render({ stats: "bars" }, makeHass({}));
    expect(barPct(el)).toBe(Math.round((38 / 60) * 100));
  });

  it("fractions clamp at full beyond the envelope", async () => {
    resetEmaChains();
    const el = await render({ stats: "bars" }, withEnvelope(10)); // 38/10
    expect(barPct(el)).toBe(100);
  });

  it("invalid attr values (0 / negative / non-numeric) fall back, never NaN", async () => {
    resetEmaChains();
    for (const value of [0, -25, "high", Number.NaN]) {
      const el = await render({ stats: "bars" }, withEnvelope(value));
      expect(barPct(el)).toBe(Math.round((38 / 60) * 100));
    }
  });

  it("the circles hero fraction follows the same denominator", async () => {
    resetEmaChains();
    const plain = await render({ stats: "circles" }, makeHass({}));
    const env = await render({ stats: "circles" }, withEnvelope(50));
    const dash = (card: JoltDeviceCard): string | null | undefined =>
      shadow(card)
        .querySelector<SVGElement>('.circle-stat[data-stat="power"] .ring-value')
        ?.getAttribute("stroke-dasharray");
    expect(dash(env)).not.toBe(dash(plain));
    // 0.76 of the 2π26 ring
    expect(dash(env)).toBe(`${(2 * Math.PI * 26 * 0.76).toFixed(2)} 163.36`);
  });
});

describe("r20: cluster envelope sum", () => {
    // the device render helper pins the DEVICE card — the cluster needs
    // its own element + config shape
    const renderCluster = async (
      config: Record<string, unknown>,
      hass: ReturnType<typeof makeClusterHass>,
    ): Promise<JoltClusterCard> => {
      const el = document.createElement(
        "jolt-cluster-card",
      ) as JoltClusterCard;
      el.setConfig({
        stats: "bars",
        ...config,
        type: "custom:jolt-cluster-card",
        cluster: CLUSTER_DEVICE_ID,
      } as never);
      el.hass = hass;
      document.body.appendChild(el);
      await el.updateComplete;
      await el.updateComplete;
      return el;
    };

  const memberPowerIds = (hass: ReturnType<typeof makeClusterHass>): string[] =>
    Object.keys(hass.states).filter((id) => id.endsWith("_power_total"));

  const setAttr = (
    hass: ReturnType<typeof makeClusterHass>,
    id: string,
    value: unknown,
  ): void => {
    const power = hass.states[id]!;
    power.attributes = { ...power.attributes, max_power_w: value };
  };

  const barPct = (el: JoltClusterCard): number =>
    Number.parseInt(
      el.shadowRoot
        ?.querySelector<HTMLElement>('.metric[data-stat="power"] .fill')
        ?.style.width ?? "0",
      10,
    );

  it("the denominator sums member envelopes; partial coverage counts", async () => {
    const hass = makeClusterHass();
    const ids = memberPowerIds(hass);
    expect(ids.length).toBe(3);
    setAttr(hass, ids[0]!, 100);
    const el = await renderCluster({}, hass);
    // aggregate 120 W / envelope 100 ⇒ clamped full
    expect(barPct(el)).toBe(100);
  });

  it("every member counted: 3 × 100 ⇒ 120/300", async () => {
    const hass = makeClusterHass();
    for (const id of memberPowerIds(hass)) setAttr(hass, id, 100);
    const el = await renderCluster({}, hass);
    expect(barPct(el)).toBe(40);
  });

  it("no member envelopes ⇒ the legacy 240 scale", async () => {
    const el = await renderCluster({}, makeClusterHass());
    expect(barPct(el)).toBe(Math.round((120 / 240) * 100));
    // invalid values contribute nothing — same legacy render
    const hass = makeClusterHass();
    for (const id of memberPowerIds(hass)) setAttr(hass, id, 0);
    const el0 = await renderCluster({}, hass);
    expect(barPct(el0)).toBe(50);
  });
});

function infDot(row: Element): string | null {
  return row.querySelector(".dot")?.classList.contains("live")
    ? "live"
    : row.querySelector(".dot")?.classList.contains("muted")
      ? "muted"
      : null;
}

describe("r21: GPU clock limit (clocks panel)", () => {
  const SELECT_ID = "select.jetson_orin_nx_16gb_gpu_clock";

  it("renders the limit row after the jetson_clocks switch; change → select.select_option", async () => {
    const hass = makeHass({ gpuClock: true });
    const el = await render({}, hass);
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    const select = clocks.querySelector<HTMLSelectElement>(
      "select.inline-select",
    )!;
    expect(select).not.toBeNull();
    // options verbatim: ascending rungs, "default" last; the sentinel
    // renders capitalized while the value stays the entity option string
    expect([...select.options].map((option) => option.value)).toEqual([
      "672 MHz",
      "1372 MHz",
      "default",
    ]);
    expect(
      [...select.options].map((option) => option.textContent?.trim()),
    ).toEqual(["672 MHz", "1372 MHz", "Default"]);
    expect(
      select.querySelector<HTMLOptionElement>("option[selected]")?.value,
    ).toBe("1372 MHz");
    // the row follows the jetson_clocks switch row; honest label + tip
    const rows = [...clocks.querySelectorAll(".row")];
    const switchRow = rows.findIndex((row) =>
      row.querySelector('input[type="checkbox"]'),
    );
    const selectRow = rows.findIndex((row) => row.querySelector("select"));
    expect(selectRow).toBe(switchRow + 1);
    expect(rows[selectRow]!.querySelector(".rlabel")?.textContent).toBe(
      "GPU clock limit",
    );
    expect(rows[selectRow]!.getAttribute("title")).toBe(
      "GPU clock preset; default = the power mode's own maximum",
    );
    expect(select.getAttribute("aria-label")).toBe("GPU clock limit");
    // change → the house service call on the resolved entity
    select.value = "672 MHz";
    select.dispatchEvent(new Event("change"));
    await el.updateComplete;
    expect(hass.calls).toEqual([
      {
        domain: "select",
        service: "select_option",
        data: { entity_id: SELECT_ID, option: "672 MHz" },
      },
    ]);
  });

  it("default: the mode-cap option is selected, value bare / label capitalized", async () => {
    const hass = makeHass({ gpuClock: true });
    hass.states[SELECT_ID]!.state = "default";
    const el = await render({}, hass);
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    const selected = clocks
      .querySelector<HTMLSelectElement>("select.inline-select")!
      .querySelector<HTMLOptionElement>("option[selected]")!;
    expect(selected.value).toBe("default");
    expect(selected.textContent?.trim()).toBe("Default");
  });

  it("gates: no select ⇒ no row; the panel survives on the limit alone", async () => {
    // default fixture carries no gpu_clock: clocks keeps freqs + switch only
    const bare = await render({}, makeHass());
    expect(panel(bare, "clocks")!.querySelector("select")).toBeNull();
    // hasClocks counts the limit — the panel renders with the sole row
    const sole = await render(
      {},
      makeHass({
        gpuClock: true,
        omit: [
          "sensor.jetson_orin_nx_16gb_cpu_frequency",
          "sensor.jetson_orin_nx_16gb_gpu_frequency",
          "switch.jetson_orin_nx_16gb_jetson_clocks_switch",
        ],
      }),
    );
    const clocks = panel(sole, "clocks")!;
    expect(clocks.querySelectorAll(".row")).toHaveLength(1);
    expect(clocks.querySelector(".panel-summary")?.textContent).toBe("—");
  });

  it("offline: the limit select disables with the other controls", async () => {
    const el = await render(
      {},
      makeHass({ connectivity: "off", gpuClock: true }),
    );
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    expect(
      clocks.querySelector<HTMLSelectElement>("select")!.disabled,
    ).toBe(true);
  });
});

describe("entity more-info click-through", () => {
  beforeEach(() => {
    localStorage.clear();
  });
  const DP = "jetson_orin_nx_16gb_";
  const sensorId = (role: string): string => `sensor.${DP}${role}`;
  const expectEvent = (
    events: CustomEvent[],
    entityId: string,
  ): void => {
    expect(events).toHaveLength(1);
    expect(moreInfoEntityId(events[0])).toBe(entityId);
    expect(events[0]!.bubbles).toBe(true);
    expect(events[0]!.composed).toBe(true);
  };

  it("hero gauges open their backing entity in every hero style", async () => {
    const events = captureMoreInfo();
    for (const stats of ["chips", "bars", "circles"] as const) {
      document.body.innerHTML = "";
      const el = await render({ stats }, makeHass({ fan: true }));
      const expected: Record<string, string> = {
        cpu: sensorId("cpu_utilization"),
        gpu: sensorId("gpu_utilization"),
        memory: sensorId("memory_used"),
        power: sensorId("power_total"),
        fan: sensorId("fan_speed"),
      };
      for (const [key, entityId] of Object.entries(expected)) {
        const cell = shadow(el).querySelector<HTMLButtonElement>(
          `[data-stat="${key}"]`,
        )!;
        expect(cell, `${stats} ${key}`).not.toBeNull();
        expect(cell.tagName).toBe("BUTTON");
        expect(cell.type).toBe("button");
        expect(cell.getAttribute("data-entity-id")).toBe(entityId);
        events.length = 0;
        cell.click();
        expectEvent(events, entityId);
      }
    }
  });

  it("spark native fans: hero and rows open their own fan entities", async () => {
    const el = await render({}, makeHass({ sparkFans: true }));
    const events = captureMoreInfo();
    const heroFan = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="fan"]',
    )!;
    expect(heroFan.getAttribute("data-entity-id")).toBe(`fan.${DP}fan_1`);
    heroFan.click();
    expectEvent(events, `fan.${DP}fan_1`);

    events.length = 0;
    const fan = panel(el, "fan")!;
    const rows = [
      ...fan.querySelectorAll<HTMLButtonElement>(
        "button.row[data-entity-id]",
      ),
    ];
    expect(rows.map((row) => row.getAttribute("data-entity-id"))).toEqual([
      `fan.${DP}fan_1`,
      `fan.${DP}fan_1`,
      `fan.${DP}fan_2`,
      `fan.${DP}fan_2`,
    ]);
    for (const row of rows) {
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }
  });

  it("header status and uptime open agent_connected and uptime", async () => {
    const el = await render({}, makeHass());
    const events = captureMoreInfo();
    const status = shadow(el).querySelector<HTMLButtonElement>(
      `.status button[data-entity-id="binary_sensor.${DP}agent_connected"]`,
    )!;
    expect(status).not.toBeNull();
    expect(status.type).toBe("button");
    status.click();
    expectEvent(events, `binary_sensor.${DP}agent_connected`);

    events.length = 0;
    const uptime = shadow(el).querySelector<HTMLButtonElement>(
      `.status button[data-entity-id="${sensorId("uptime")}"]`,
    )!;
    expect(uptime).not.toBeNull();
    expect(uptime.type).toBe("button");
    uptime.click();
    expectEvent(events, sensorId("uptime"));
  });

  it("status without agent_connected is inert; uptime degrades when absent", async () => {
    const hass = makeHass({
      omit: [`binary_sensor.${DP}agent_connected`, sensorId("uptime")],
    });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const status = shadow(el).querySelector<HTMLElement>(".status")!;
    expect(status.querySelector("button")).toBeNull();
    status.click();
    expect(events).toHaveLength(0);
  });

  it("temperature rows open each zone entity", async () => {
    const el = await render({}, makeHass());
    const events = captureMoreInfo();
    const rows = [
      ...shadow(el).querySelectorAll<HTMLButtonElement>(
        'details[data-panel="temperature"] button.row',
      ),
    ];
    expect(rows).toHaveLength(4);
    expect(
      rows.map((row) => row.getAttribute("data-entity-id")).sort(),
    ).toEqual(
      [
        sensorId("temperature_composite"),
        sensorId("temperature_cpu"),
        sensorId("temperature_gpu"),
        sensorId("temperature_tj"),
      ].sort(),
    );
    for (const row of rows) {
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }
  });

  it("clock rows open their entities; switch and select controls do not", async () => {
    const hass = makeHass({ gpuClock: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;

    const targets: Array<string> = [
      sensorId("cpu_frequency"),
      sensorId("gpu_frequency"),
      `switch.${DP}jetson_clocks_switch`,
      `select.${DP}gpu_clock`,
    ];
    for (const entityId of targets) {
      const button = clocks.querySelector<HTMLButtonElement>(
        `.panel-body button[data-entity-id="${entityId}"]`,
      )!;
      expect(button, entityId).not.toBeNull();
      expect(button.type).toBe("button");
      events.length = 0;
      button.click();
      expectEvent(events, entityId);
    }

    const toggle = clocks.querySelector<HTMLInputElement>(
      'input[type="checkbox"]',
    )!;
    const select = clocks.querySelector<HTMLSelectElement>("select")!;
    expect(toggle.closest("button")).toBeNull();
    expect(select.closest("button")).toBeNull();
    expect(clocks.querySelector("button select")).toBeNull();
    expect(clocks.querySelector("button input")).toBeNull();

    events.length = 0;
    toggle.checked = false;
    toggle.dispatchEvent(new Event("change", { bubbles: true }));
    toggle.click();
    select.value = "672 MHz";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    select.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await el.updateComplete;
    expect(events).toHaveLength(0);
    expect(hass.calls).toContainEqual({
      domain: "switch",
      service: "turn_off",
      data: { entity_id: `switch.${DP}jetson_clocks_switch` },
    });
    expect(hass.calls).toContainEqual({
      domain: "select",
      service: "select_option",
      data: { entity_id: `select.${DP}gpu_clock`, option: "672 MHz" },
    });
  });

  it("power rows open total, each rail, and power mode; select stays usable", async () => {
    const hass = makeHass();
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const power = panel(el, "power")!;
    power.open = true;
    await el.updateComplete;

    const expected: string[] = [
      sensorId("power_total"),
      sensorId("power_vdd_cpu_soc_mss"),
      sensorId("power_vdd_gpu"),
      sensorId("power_vin_sys_5v0"),
      `select.${DP}power_mode`,
    ];
    const buttons = [
      ...power.querySelectorAll<HTMLButtonElement>(
        ".panel-body button[data-entity-id]",
      ),
    ];
    expect(buttons.map((button) => button.getAttribute("data-entity-id"))).toEqual(
      expected,
    );
    for (const button of buttons) {
      expect(button.type).toBe("button");
      events.length = 0;
      button.click();
      expectEvent(events, button.getAttribute("data-entity-id")!);
    }

    const select = power.querySelector<HTMLSelectElement>("select")!;
    expect(select.closest("button")).toBeNull();
    events.length = 0;
    select.value = "0W 5W";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    select.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await el.updateComplete;
    expect(events).toHaveLength(0);
    expect(hass.calls).toContainEqual({
      domain: "select",
      service: "select_option",
      data: { entity_id: `select.${DP}power_mode`, option: "0W 5W" },
    });
  });

  it("fan percent, RPM, and preset rows open their backing entities", async () => {
    const hass = makeHass({ fan: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const fan = panel(el, "fan")!;
    fan.open = true;
    await el.updateComplete;

    const buttons = [
      ...fan.querySelectorAll<HTMLButtonElement>(
        ".panel-body button[data-entity-id]",
      ),
    ];
    expect(buttons.map((button) => button.getAttribute("data-entity-id"))).toEqual(
      [`fan.${DP}fan`, sensorId("fan_speed"), `fan.${DP}fan`],
    );
    for (const button of buttons) {
      expect(button.type).toBe("button");
      events.length = 0;
      button.click();
      expectEvent(events, button.getAttribute("data-entity-id")!);
    }

    const select = fan.querySelector<HTMLSelectElement>("select")!;
    expect(select.closest("button")).toBeNull();
    events.length = 0;
    select.value = "balanced";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    select.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await el.updateComplete;
    expect(events).toHaveLength(0);
    expect(hass.calls).toContainEqual({
      domain: "fan",
      service: "set_preset_mode",
      data: { entity_id: `fan.${DP}fan`, preset_mode: "balanced" },
    });
  });

  it("inference server rows and footer chips open their entities", async () => {
    const hass = makeHass({ inference: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;

    const rows = [
      ...section.querySelectorAll<HTMLButtonElement>(".inf-row"),
    ];
    expect(rows).toHaveLength(2);
    for (const row of rows) {
      expect(row.tagName).toBe("BUTTON");
      expect(row.type).toBe("button");
      const entityId = row.getAttribute("data-entity-id")!;
      expect(entityId).toContain("_tokens_per_second");
      events.length = 0;
      row.click();
      expectEvent(events, entityId);
    }

    const chips: Record<string, string> = {
      joules: sensorId("joules_per_token"),
      local: sensorId("token_cost_local"),
      cloud: sensorId("token_cost_cloud"),
      saved: sensorId("token_savings_total"),
    };
    for (const [kind, entityId] of Object.entries(chips)) {
      const chip = section.querySelector<HTMLButtonElement>(
        `[data-chip="${kind}"]`,
      )!;
      expect(chip.tagName).toBe("BUTTON");
      expect(chip.type).toBe("button");
      expect(chip.getAttribute("data-entity-id")).toBe(entityId);
      events.length = 0;
      chip.click();
      expectEvent(events, entityId);
    }
  });

  it("footer chips without a backing entity stay non-clickable", async () => {
    const hass = makeHass({
      inference: true,
      omit: [sensorId("token_cost_cloud")],
    });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const cloud = panel(el, "inference")!.querySelector<HTMLElement>(
      '[data-chip="cloud"]',
    )!;
    expect(cloud.tagName).toBe("SPAN");
    expect(cloud.getAttribute("data-entity-id")).toBeNull();
    cloud.click();
    expect(events).toHaveLength(0);
  });

  it("cost rows and ledger rows open their backing entities", async () => {
    const hass = makeHass({ inference: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const section = panel(el, "costs")!;
    section.open = true;
    await el.updateComplete;

    const expected: Record<string, string> = {
      local: sensorId("token_cost_local"),
      cloud: sensorId("token_cost_cloud"),
      "saved rate": sensorId("token_savings_rate"),
      "saved total": sensorId("token_savings_total"),
      spent: sensorId("token_spend_total"),
      energy: sensorId("energy"),
    };
    for (const [key, entityId] of Object.entries(expected)) {
      const row = section.querySelector<HTMLButtonElement>(
        `[data-cost-row="${key}"]`,
      )!;
      expect(row.tagName).toBe("BUTTON");
      expect(row.type).toBe("button");
      expect(row.getAttribute("data-entity-id")).toBe(entityId);
      events.length = 0;
      row.click();
      expectEvent(events, entityId);
    }

    const ledgerRows = [
      ...section.querySelectorAll<HTMLButtonElement>(".ledger-row"),
    ];
    expect(ledgerRows.length).toBeGreaterThan(0);
    for (const row of ledgerRows) {
      expect(row.type).toBe("button");
      expect(row.getAttribute("data-entity-id")).toBe(
        sensorId("token_savings_total"),
      );
      events.length = 0;
      row.click();
      expectEvent(events, sensorId("token_savings_total"));
    }
  });

  it("network hostname/IP open entities; synthetic ConnectX-7 is inert", async () => {
    const hass = makeHass();
    const devices = hass.devices as Record<
      string,
      { via_device_id?: string }
    >;
    devices[DEVICE_ID]!.via_device_id = "cluster-1";
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const network = panel(el, "network")!;
    network.open = true;
    await el.updateComplete;

    for (const entityId of [
      sensorId("board_hostname"),
      sensorId("board_ip"),
    ]) {
      const row = network.querySelector<HTMLButtonElement>(
        `button.row[data-entity-id="${entityId}"]`,
      )!;
      expect(row).not.toBeNull();
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, entityId);
    }

    const connect = [
      ...network.querySelectorAll<HTMLElement>(".row"),
    ].find(
      (row) => row.querySelector(".rlabel")?.textContent === "ConnectX-7",
    )!;
    expect(connect.tagName).toBe("DIV");
    expect(connect.getAttribute("data-entity-id")).toBeNull();
    events.length = 0;
    connect.click();
    expect(events).toHaveLength(0);
  });

  it("diagnostics rows, per-counter OC segments, engines, and codecs open entities", async () => {
    const hass = makeHass({ health: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const diag = panel(el, "diagnostics")!;
    diag.open = true;
    await el.updateComplete;

    const diagRows = [
      ...diag.querySelectorAll<HTMLButtonElement>("button.row"),
    ];
    expect(
      diagRows.map((row) => row.getAttribute("data-entity-id")),
    ).toEqual([
      sensorId("board_system"),
      sensorId("board_jetpack"),
      sensorId("board_l4t"),
      `binary_sensor.${DP}throttle_active`,
    ]);
    for (const row of diagRows) {
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }

    const ocSegments = [
      ...diag.querySelectorAll<HTMLButtonElement>(".oc-seg"),
    ];
    expect(
      ocSegments.map((button) => button.getAttribute("data-entity-id")),
    ).toEqual([sensorId("oc_oc1_events"), sensorId("oc_oc3_events")]);
    expect(ocSegments[0]!.closest(".row")?.tagName).toBe("DIV");
    for (const segment of ocSegments) {
      expect(segment.type).toBe("button");
      events.length = 0;
      segment.click();
      expectEvent(events, segment.getAttribute("data-entity-id")!);
    }

    const engines = panel(el, "engines")!;
    engines.open = true;
    await el.updateComplete;
    const engineRows = [
      ...engines.querySelectorAll<HTMLButtonElement>("button.row"),
    ];
    expect(
      engineRows.map((row) => row.getAttribute("data-entity-id")).sort(),
    ).toEqual(
      [
        sensorId("engine_vic_load"),
        sensorId("codec_decoder_utilization"),
        sensorId("codec_encoder_utilization"),
      ].sort(),
    );
    for (const row of engineRows) {
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }
  });

  it("entity-backed panel summaries open more-info without toggling the panel", async () => {
    const hass = makeHass({ fan: true, inference: true, health: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const expectations: Array<[string, string]> = [
      ["clocks", sensorId("cpu_frequency")],
      ["power", `select.${DP}power_mode`],
      ["fan", `fan.${DP}fan`],
      ["network", sensorId("board_hostname")],
      ["diagnostics", sensorId("board_jetpack")],
      ["engines", sensorId("codec_encoder_utilization")],
      ["costs", sensorId("token_savings_total")],
    ];
    for (const [key, entityId] of expectations) {
      const details = panel(el, key)!;
      expect(details.open, key).toBe(false);
      const button = details.querySelector<HTMLButtonElement>(
        "summary button.panel-summary-activate",
      )!;
      expect(button, key).not.toBeNull();
      expect(button.type, key).toBe("button");
      expect(button.getAttribute("data-entity-id"), key).toBe(entityId);
      events.length = 0;
      const click = new MouseEvent("click", { bubbles: true, cancelable: true });
      button.dispatchEvent(click);
      expect(click.defaultPrevented, key).toBe(true);
      expect(details.open, key).toBe(false);
      expectEvent(events, entityId);
    }
  });

  it("legacy governor frequencies fallback labels the governor entity consistently", async () => {
    const hass = makeHass({ omit: [sensorId("cpu_frequency")] });
    hass.states[sensorId("cpu_governor")]!.attributes["frequencies"] = {
      "0": 1200000,
      "1": 408000,
    };
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const clocks = panel(el, "clocks")!;
    expect(clocks.textContent).toContain("1200 MHz");
    const button = clocks.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(button.getAttribute("data-entity-id")).toBe(sensorId("cpu_governor"));
    expect(button.getAttribute("title")).toContain("legacy governor attribute");
    expect(button.getAttribute("aria-label")).toContain("legacy CPU governor");
    button.click();
    expectEvent(events, sensorId("cpu_governor"));
    const cpuRow = [
      ...clocks.querySelectorAll<HTMLButtonElement>("button.row"),
    ].find((row) => row.textContent?.includes("CPU freq"))!;
    expect(cpuRow.getAttribute("data-entity-id")).toBe(sensorId("cpu_governor"));
    expect(cpuRow.getAttribute("aria-label")).toContain("legacy governor attribute");
  });

  it("clocks summary follows the displayed GPU fallback entity", async () => {
    const el = await render(
      {},
      makeHass({ omit: [sensorId("cpu_frequency")] }),
    );
    const events = captureMoreInfo();
    const clocks = panel(el, "clocks")!;
    const button = clocks.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(button.textContent).toBe("1575 MHz");
    expect(button.getAttribute("data-entity-id")).toBe(
      sensorId("gpu_frequency"),
    );
    button.click();
    expectEvent(events, sensorId("gpu_frequency"));
    expect(clocks.open).toBe(false);
  });

  it("fan summary targets fan_speed when no native fan entity exists", async () => {
    const el = await render(
      {},
      makeHass({ fan: true, omit: [`fan.${DP}fan`] }),
    );
    const events = captureMoreInfo();
    const fan = panel(el, "fan")!;
    const button = fan.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(button.textContent).toBe("45%");
    expect(button.getAttribute("data-entity-id")).toBe(sensorId("fan_speed"));
    button.click();
    expectEvent(events, sensorId("fan_speed"));
    expect(fan.open).toBe(false);
  });

  it("spark fan summary opens the first native fan entity", async () => {
    const el = await render({}, makeHass({ sparkFans: true }));
    const events = captureMoreInfo();
    const fan = panel(el, "fan")!;
    const button = fan.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(button.textContent).toBe("54%");
    expect(button.getAttribute("data-entity-id")).toBe(`fan.${DP}fan_1`);
    button.click();
    expectEvent(events, `fan.${DP}fan_1`);
  });

  it("synthetic summaries stay inert; summary toggling still works", async () => {
    const el = await render({}, makeHass({ inference: true }));
    const temperature = panel(el, "temperature")!;
    const tSummary = temperature.querySelector(".panel-summary")!;
    expect(tSummary.tagName).toBe("SPAN");
    expect(tSummary.getAttribute("data-entity-id")).toBeNull();
    // Normal summary click (outside the value button) toggles the panel.
    temperature.querySelector("summary")!.click();
    await el.updateComplete;
    expect(temperature.open).toBe(true);

    const inference = panel(el, "inference")!;
    expect(inference.querySelector(".panel-summary")?.tagName).toBe("SPAN");
    expect(inference.querySelector("summary button")).toBeNull();
  });

  it("section charts open their resolved entity", async () => {
    const hass = makeHass({
      fan: true,
      inference: true,
      history: {
        [sensorId("temperature_tj")]: [
          [12, 30],
          [0, 52],
        ],
        [sensorId("power_total")]: [
          [12, 30],
          [0, 38],
        ],
        [sensorId("fan_speed")]: [
          [12, 20],
          [0, 45],
        ],
        [sensorId("token_savings_total")]: [
          [12, 0.1],
          [0, 0.25],
        ],
      },
    });
    const el = await render(
      {
        charts: {
          temperature: true,
          clocks: true,
          fan: true,
          costs: true,
        },
      },
      hass,
    );
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    await el.updateComplete;
    const events = captureMoreInfo();
    const expected: Record<string, string> = {
      temperature: sensorId("temperature_tj"),
      clocks: sensorId("power_total"),
      fan: sensorId("fan_speed"),
      costs: sensorId("token_savings_total"),
    };
    for (const [key, entityId] of Object.entries(expected)) {
      const chart = panel(el, key)!.querySelector<HTMLButtonElement>(
        "button.section-chart",
      )!;
      expect(chart, key).not.toBeNull();
      expect(chart.type, key).toBe("button");
      expect(chart.getAttribute("data-entity-id"), key).toBe(entityId);
      events.length = 0;
      chart.click();
      expectEvent(events, entityId);
    }
  });

  it("CPU freq row and ledger rows disclose their backing entity honestly", async () => {
    const el = await render(
      {},
      makeHass({ inference: true, health: true }),
    );
    const clocks = panel(el, "clocks")!;
    const cpuRow = [
      ...clocks.querySelectorAll<HTMLButtonElement>(".panel-body button.row"),
    ].find((row) => row.querySelector(".rlabel")?.textContent?.startsWith("CPU freq"))!;
    expect(cpuRow.querySelector(".rlabel")?.textContent).toBe("CPU freq");
    expect(cpuRow.getAttribute("title")).toContain("CPU frequency entity");
    expect(cpuRow.getAttribute("aria-label")).toContain(
      "CPU frequency sensor — opens the CPU frequency entity",
    );
    expect(cpuRow.getAttribute("data-entity-id")).toBe(
      sensorId("cpu_frequency"),
    );

    const costs = panel(el, "costs")!;
    const ledgerRow = costs.querySelector<HTMLButtonElement>(".ledger-row")!;
    expect(ledgerRow.getAttribute("title")).toContain(
      "token_savings_total per_model attribute",
    );
    expect(ledgerRow.getAttribute("aria-label")).toContain(
      "Open token_savings_total details for",
    );
  });

  it("activation buttons have accessible names distinct from adjacent controls", async () => {
    const el = await render(
      {},
      makeHass({ fan: true, gpuClock: true }),
    );
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;

    const switchRow = [
      ...clocks.querySelectorAll<HTMLElement>(".row"),
    ].find((row) => row.querySelector('input[type="checkbox"]'))!;
    const switchButton = switchRow.querySelector<HTMLButtonElement>("button.rlabel")!;
    const switchInput = switchRow.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    expect(switchButton.getAttribute("aria-label")).toBe(
      "Open details for jetson clocks switch",
    );
    expect(switchInput.getAttribute("aria-label")).toBe("jetson clocks switch");

    const gpuRow = [
      ...clocks.querySelectorAll<HTMLElement>(".row"),
    ].find((row) => row.querySelector("select"))!;
    const gpuButton = gpuRow.querySelector<HTMLButtonElement>("button.rlabel")!;
    const gpuSelect = gpuRow.querySelector<HTMLSelectElement>("select")!;
    expect(gpuButton.getAttribute("aria-label")).toBe(
      "Open GPU clock limit details",
    );
    expect(gpuSelect.getAttribute("aria-label")).toBe("GPU clock limit");
    expect(gpuButton.getAttribute("aria-label")).not.toBe(
      gpuSelect.getAttribute("aria-label"),
    );

    const power = panel(el, "power")!;
    const powerRow = [
      ...power.querySelectorAll<HTMLElement>(".row"),
    ].find((row) => row.querySelector("select"))!;
    const powerButton = powerRow.querySelector<HTMLButtonElement>("button.rlabel")!;
    const powerSelect = powerRow.querySelector<HTMLSelectElement>("select")!;
    expect(powerButton.getAttribute("aria-label")).toBe(
      "Open details for power mode",
    );
    expect(powerSelect.getAttribute("aria-label")).toBe("power mode");

    const fan = panel(el, "fan")!;
    const fanRow = [
      ...fan.querySelectorAll<HTMLElement>(".row"),
    ].find((row) => row.querySelector("select"))!;
    const fanButton = fanRow.querySelector<HTMLButtonElement>("button.rlabel")!;
    const fanSelect = fanRow.querySelector<HTMLSelectElement>("select")!;
    expect(fanButton.getAttribute("aria-label")).toBe("Open fan details");
    expect(fanSelect.getAttribute("aria-label")).toBe("Fan preset");
  });

  it("status live region carries no focusable controls", async () => {
    const el = await render({}, makeHass());
    const statusRegion = shadow(el).querySelector<HTMLElement>(
      '.status [role="status"]',
    )!;
    expect(statusRegion.tagName).toBe("SPAN");
    expect(statusRegion.querySelector("button, a, input, select")).toBeNull();
    expect(statusRegion.textContent).toContain("online");
    expect(statusRegion.textContent).toContain("uptime 6d 22h");
    // The activation controls stay adjacent, outside the live region.
    expect(
      shadow(el).querySelector(
        `.status button[data-entity-id="binary_sensor.${DP}agent_connected"]`,
      ),
    ).not.toBeNull();
    expect(
      shadow(el).querySelector(
        `.status button[data-entity-id="${sensorId("uptime")}"]`,
      ),
    ).not.toBeNull();
  });

  it("kebab trigger and menu items are type=button", async () => {
    const el = await render({}, makeHass());
    const trigger = shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!;
    expect(trigger.getAttribute("type")).toBe("button");
    trigger.click();
    await el.updateComplete;
    for (const item of shadow(el).querySelectorAll<HTMLButtonElement>(
      "[role=menuitem]",
    )) {
      expect(item.getAttribute("type")).toBe("button");
    }
  });
});

describe("header device-page navigation", () => {
  const layouts: Array<[string, Partial<JoltDeviceCardConfig>]> = [
    ["left", {}],
    ["center", { header: "center" }],
  ];

  for (const [layout, config] of layouts) {
    it(`${layout}: name and media open the HA device page`, async () => {
      const el = await render(config, makeHass());
      const sr = shadow(el);
      const name = sr.querySelector<HTMLButtonElement>(
        "button.name[data-device-page]",
      );
      const media = sr.querySelector<HTMLButtonElement>(
        ".hero-media-btn[data-device-page]",
      );
      expect(name, "name activation").not.toBeNull();
      expect(media, "media activation").not.toBeNull();
      expect(media!.querySelector(".icon-box")).not.toBeNull();

      for (const button of [name!, media!]) {
        expect(button.tagName).toBe("BUTTON");
        expect(button.type).toBe("button");
        expect(button.getAttribute("data-device-page")).toBe(DEVICE_ID);
        expect(button.getAttribute("aria-label")).toContain(
          "Open device page",
        );
        expect(button.getAttribute("title")).toContain("Open device page");
        // Native keyboard-activation surface: focusable, no disabled state,
        // no nested interactive controls, and no key handler swallowing
        // Enter/Space defaults.
        expect(button.tabIndex).toBe(0);
        expect(button.disabled).toBe(false);
        expect(button.querySelector("button, a, input, select")).toBeNull();
        button.focus();
        expect(sr.activeElement).toBe(button);
        const enter = new KeyboardEvent("keydown", {
          key: "Enter",
          bubbles: true,
          cancelable: true,
        });
        button.dispatchEvent(enter);
        expect(enter.defaultPrevented).toBe(false);
      }

      const moreInfo = captureMoreInfo();
      const nav = capturePageNav();
      try {
        name!.click();
        expect(nav.pushes).toEqual([`/config/devices/device/${DEVICE_ID}`]);
        expect(nav.events).toEqual(["location-changed"]);
        nav.pushes.length = 0;
        nav.events.length = 0;

        media!.click();
        expect(nav.pushes).toEqual([`/config/devices/device/${DEVICE_ID}`]);
        expect(nav.events).toEqual(["location-changed"]);
        expect(moreInfo).toHaveLength(0);
      } finally {
        nav.restore();
      }
    });
  }

  it("plain name/media markup when no device id exists", () => {
    const host = document.createElement("div");
    litRender(
      litHtml`${heroNameLink(undefined, "Ghost", "Ghost", () => {})}${heroMediaLink(
        undefined,
        "Ghost",
        litHtml`<span class="icon-box"></span>`,
        () => {},
      )}`,
      host,
    );
    expect(host.querySelector("button")).toBeNull();
    expect(host.querySelector(".name")?.textContent).toBe("Ghost");
    expect(host.querySelector(".icon-box")).not.toBeNull();
  });
});

describe("T44 hero temperature + phase totals", () => {
  const GPU_TEMP = "sensor.jetson_orin_nx_16gb_temperature_gpu";
  const CPU_TEMP = "sensor.jetson_orin_nx_16gb_temperature_cpu";

  function addDeviceSensor(
    hass: ReturnType<typeof makeHass>,
    suffix: string,
    value: string,
    attributes: Record<string, unknown> = {},
  ): string {
    const entityId = `sensor.dev_1_${suffix}`;
    hass.states[entityId] = { entity_id: entityId, state: value, attributes };
    (hass.entities as Record<string, HaEntityRegistryEntry>)[entityId] = {
      entity_id: entityId,
      platform: "jolt",
      device_id: DEVICE_ID,
    };
    hass.registry.push({
      entity_id: entityId,
      platform: "jolt",
      device_id: DEVICE_ID,
      unique_id: `${DEVICE_ID}-${suffix}`,
    });
    return entityId;
  }

  const barPct = (el: JoltDeviceCard, key: string): number =>
    Number.parseInt(
      shadow(el)
        .querySelector<HTMLElement>(`.metric[data-stat="${key}"] .fill`)
        ?.style.width ?? "0",
      10,
    );

  it("temperature bars use the per-device thermal limit attr and open the entity", async () => {
    resetEmaChains();
    const hass = makeHass();
    hass.states[GPU_TEMP]!.attributes = {
      ...hass.states[GPU_TEMP]!.attributes,
      max_temp_c: 104.8,
    };
    hass.states[CPU_TEMP]!.attributes = {
      ...hass.states[CPU_TEMP]!.attributes,
      crit_temp_c: 97,
    };
    const el = await render(
      { stats: "bars", gauges: ["gpu_temp", "cpu_temp"] },
      hass,
    );
    expect(barPct(el, "gpu_temp")).toBe(Math.round((42.5 / 104.8) * 100));
    // per-device scale is the highest limit across every temperature entity
    expect(barPct(el, "cpu_temp")).toBe(Math.round((52 / 104.8) * 100));
    expect(text(el)).toContain("43 °C");
    expect(text(el)).toContain("52 °C");
    const gpuTitle = shadow(el)
      .querySelector<HTMLElement>('[data-stat="gpu_temp"]')
      ?.getAttribute("title");
    expect(gpuTitle).toContain("104.8 °C thermal limit");
    expect(gpuTitle).toContain("GPU temperature");

    const events = captureMoreInfo();
    const cell = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="gpu_temp"]',
    )!;
    expect(cell.getAttribute("data-entity-id")).toBe(GPU_TEMP);
    cell.click();
    expect(moreInfoEntityId(events[0])).toBe(GPU_TEMP);
  });

  it("missing limits fall back to the 100 °C ceiling and clamp at full", async () => {
    resetEmaChains();
    const fallback = await render(
      { stats: "bars", gauges: ["gpu_temp", "cpu_temp"] },
      makeHass(),
    );
    expect(barPct(fallback, "gpu_temp")).toBe(Math.round((42.5 / 100) * 100));
    expect(barPct(fallback, "cpu_temp")).toBe(Math.round((52 / 100) * 100));
    expect(
      shadow(fallback)
        .querySelector<HTMLElement>('[data-stat="gpu_temp"]')
        ?.getAttribute("title"),
    ).toContain("100 °C fallback");

    const hass = makeHass();
    hass.states[GPU_TEMP]!.state = "150";
    hass.states[GPU_TEMP]!.attributes = {
      ...hass.states[GPU_TEMP]!.attributes,
      max_temp_c: 104.8,
    };
    const hot = await render(
      { stats: "bars", gauges: ["gpu_temp"] },
      hass,
    );
    expect(barPct(hot, "gpu_temp")).toBe(100);
  });

  it("CPU SoC fallback is labelled and titled honestly", async () => {
    resetEmaChains();
    const hass = makeHass({ omit: [CPU_TEMP] });
    const tsoc = addDeviceSensor(hass, "temperature_tsoc", "47.2", {
      device_class: "temperature",
      unit_of_measurement: "°C",
    });
    const el = await render(
      { stats: "bars", gauges: ["cpu_temp"] },
      hass,
    );
    const cell = shadow(el).querySelector<HTMLElement>(
      '[data-stat="cpu_temp"]',
    )!;
    expect(cell.textContent).toContain("CPU/SoC TEMP");
    expect(cell.getAttribute("title")).toContain(TIPS.socTemp);
    expect(cell.getAttribute("data-entity-id")).toBe(tsoc);
  });

  it("prefill/decode sum phase rates across engines and skip unknown", async () => {
    resetEmaChains();
    const hass = makeHass({ inference: true });
    addDeviceSensor(
      hass,
      "llm_ollama_11434_prefill_tokens_per_second",
      "7.5",
    );
    addDeviceSensor(hass, "llm_ollama_11434_decode_tokens_per_second", "2.5");
    addDeviceSensor(hass, "llm_vllm_8000_prefill_tokens_per_second", "1.5");
    addDeviceSensor(hass, "llm_vllm_8000_decode_tokens_per_second", "unknown");
    const el = await render({ gauges: ["prefill", "decode"] }, hass);
    const prefill = shadow(el).querySelector<HTMLElement>(
      '[data-stat="prefill"]',
    )!;
    const decode = shadow(el).querySelector<HTMLElement>(
      '[data-stat="decode"]',
    )!;
    expect(prefill.textContent).toContain("9.0 tok/s");
    expect(prefill.getAttribute("title")).toBe(TIPS.prefill);
    expect(prefill.tagName).toBe("DIV"); // non-interactive, no single anchor
    expect(decode.textContent).toContain("2.5 tok/s");
    expect(decode.getAttribute("title")).toBe(TIPS.decode);
  });

  it("legacy combined attrs are the fallback only when phase entities are absent", async () => {
    resetEmaChains();
    const el = await render(
      { gauges: ["prefill", "decode"] },
      makeHass({ inference: true }),
    );
    const prefill = shadow(el).querySelector<HTMLElement>(
      '[data-stat="prefill"]',
    );
    const decode = shadow(el).querySelector<HTMLElement>(
      '[data-stat="decode"]',
    );
    expect(prefill?.textContent).toContain("9.1 tok/s");
    expect(decode?.textContent).toContain("3.3 tok/s");
  });

  it("gauges hide when no finite rate or no temperature entity exists", async () => {
    resetEmaChains();
    const el = await render(
      { gauges: ["prefill", "decode"] },
      makeHass({ inference: "legacy" }),
    );
    expect(shadow(el).querySelector('[data-stat="prefill"]')).toBeNull();
    expect(shadow(el).querySelector('[data-stat="decode"]')).toBeNull();

    const missing = await render(
      { gauges: ["gpu_temp", "cpu_temp"] },
      makeHass({
        omit: [GPU_TEMP, CPU_TEMP],
      }),
    );
    expect(shadow(missing).querySelector('[data-stat="gpu_temp"]')).toBeNull();
    expect(shadow(missing).querySelector('[data-stat="cpu_temp"]')).toBeNull();
  });

  it("overflow hides the phase gauge; negative readings are skipped", async () => {
    resetEmaChains();
    const hass = makeHass({ inference: true });
    addDeviceSensor(
      hass,
      "llm_ollama_11434_prefill_tokens_per_second",
      String(Number.MAX_VALUE),
    );
    addDeviceSensor(
      hass,
      "llm_vllm_8000_prefill_tokens_per_second",
      String(Number.MAX_VALUE),
    );
    addDeviceSensor(hass, "llm_ollama_11434_decode_tokens_per_second", "-2");
    addDeviceSensor(hass, "llm_vllm_8000_decode_tokens_per_second", "4");
    const el = await render({ gauges: ["prefill", "decode"] }, hass);
    expect(shadow(el).querySelector('[data-stat="prefill"]')).toBeNull();
    expect(
      shadow(el).querySelector('[data-stat="decode"]')?.textContent,
    ).toContain("4.0 tok/s");
  });
});
