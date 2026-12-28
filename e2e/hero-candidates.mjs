#!/usr/bin/env node
/**
 * Hero-candidate compositor — 1280x640 "product is the demo" images of the
 * real Jolt Device Cards (DGX Spark + compact Jetson AGX Thor; the selected
 * left-center variant adds a minimal Left-header Jetson AGX Orin card, and
 * hero-only device renames are applied in-memory) and the DGX Spark Cluster
 * Card, live in Home Assistant.
 *
 * Requires the dev stack booted + prepared (`python3 dev/prepare.py`), the
 * current card bundle served, and live generation traffic against the LLM
 * engine (pass `--load-url=http://host:port` to spawn four real streaming
 * workers for the duration of the capture; otherwise traffic must already
 * be running). The script refuses to capture variants until the live
 * snapshot has non-zero GPU load, decode tokens/s and a positive savings
 * rate — the cards show real values, never fixtures.
 *
 * Layout: solid background (pure white light / solid dark, no grid), a
 * widened left column holding the large Jolt logotype, tagline, a single
 * row (supported-device renders or, in the chips variant, outline feature
 * chips) and five two-line component bullets (bold label + description); to
 * the right, the Device Card and a second column holding the Center-header
 * Cluster Card with the compact Thor card and minimal Left-header Orin card
 * beneath. All cards share one width, horizontal gap == vertical gap
 * (16 px), cards are top-aligned, and at least 36 px bottom clearance is
 * enforced on every capture.
 *
 * Output: docs/assets/hero/<variant>-<theme>.png for the two kept
 * layouts (`left-center-circles-bars` with device renders and
 * `left-center-circles-bars-chips` with feature chips) × dark/light.
 *
 * Usage:
 *   node e2e/hero.mjs --load-url=http://<host>:<port>
 *   node e2e/hero.mjs --variant=left-center-circles-bars --theme=dark
 */
import { chromium } from "playwright";
import { readFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, "..");
const outDir = resolve(repo, "docs", "assets", "hero");
const authDir = resolve(here, "playwright", ".auth");
const stack = JSON.parse(readFileSync(resolve(authDir, "stack.json"), "utf8"));
const hassState = JSON.parse(readFileSync(resolve(authDir, "hass.json"), "utf8"));

const args = Object.fromEntries(
  process.argv.slice(2).map((arg) => {
    const i = arg.indexOf("=");
    return i === -1
      ? [arg.replace(/^--/, ""), "true"]
      : [arg.slice(2, i), arg.slice(i + 1)];
  }),
);

const VARIANTS = [
  // Kept composition: Device Left/circles, Cluster Center/bars, compact Thor
  // plus minimal Left-header Orin beneath, supported-device render row.
  { id: "left-center-circles-bars", deviceHeader: "left", deviceStats: "circles", clusterHeader: "center", clusterStats: "bars" },
  // Same composition with the device row swapped for a single row of outline
  // feature chips.
  { id: "left-center-circles-bars-chips", deviceHeader: "left", deviceStats: "circles", clusterHeader: "center", clusterStats: "bars" },
];
const THEMES = ["dark", "light"];

// Base rendered card heights at CSS width 500 (device) / 620 (cluster)
// with the requested gauges and expanded sections. Measured live.
const DEVICE_BASE = {
  left: { circles: 704, bars: 803 },
  center: { circles: 851, bars: 950 },
};
const CLUSTER_BASE = {
  left: { circles: 292, bars: 391 },
  center: { circles: 442, bars: 541 },
};
// Compact Jetson AGX Thor hero-only circle card (5 gauges, no sections)
// at CSS width 500 — measured live.
const THOR_BASE_H = 161;
const THOR_NAT_W = 500;
// Jetson AGX Orin hero-only none-stats card (Left header, no sections/stats)
// at CSS width 500 — measured live.
const ORIN_BASE_H = 72;
const ORIN_NAT_W = 500;

/** Real on-device generation traffic for the capture window. */
async function startLoad(baseUrl) {
  const models = await fetch(`${baseUrl}/v1/models`).then((r) => r.json());
  const model = models?.data?.[0]?.id;
  if (!model) throw new Error(`no model returned by ${baseUrl}/v1/models`);
  const prompts = [
    "Write a long, detailed technical explanation of how GPU tensor cores accelerate matrix multiplication.",
    "Write a detailed explanation of how thermal management works in compact AI workstations, including fan curves and heatsinks.",
    "Write a long-form guide to monitoring inference economics on edge devices, covering tokens per second and joules per token.",
    "Explain in detail how home automation dashboards can visualize live telemetry data from AI accelerators.",
  ];
  let stopped = false;
  const controllers = new Set();
  const workers = Array.from({ length: 4 }, async (_, id) => {
    while (!stopped) {
      const controller = new AbortController();
      controllers.add(controller);
      try {
        const res = await fetch(`${baseUrl}/v1/chat/completions`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            model,
            messages: [
              { role: "system", content: "You are a helpful technical writer. Answer in long, well-structured paragraphs." },
              { role: "user", content: prompts[(id + Math.floor(Date.now() / 5000)) % prompts.length] },
            ],
            max_tokens: 256,
            temperature: 0.7,
            stream: false,
          }),
        });
        await res.text();
      } catch {
        /* aborted / transient — the loop keeps the engine busy */
      } finally {
        controllers.delete(controller);
      }
    }
  });
  console.log(`[hero] live generation started: ${model} × 4 workers @ ${baseUrl}`);
  return {
    stop() {
      stopped = true;
      for (const controller of controllers) controller.abort();
      void workers;
      console.log("[hero] live generation stopped");
    },
  };
}

/** Resolve the DGX Spark member running the inference engine + its cluster. */
async function resolveFleet(page) {
  return page.evaluate(async () => {
    for (let i = 0; i < 200; i++) {
      const states = document.querySelector("home-assistant")?.hass?.states;
      if (states && Object.keys(states).length > 5) break;
      await new Promise((r) => setTimeout(r, 100));
    }
    const hass = document.querySelector("home-assistant").hass;
    const [devices, entities] = await Promise.all([
      hass.callWS({ type: "config/device_registry/list" }),
      hass.callWS({ type: "config/entity_registry/list" }),
    ]);
    const byId = new Map(devices.map((d) => [d.id, d]));
    const isSpark = (d) => /dgx\s*spark/i.test(`${d.name ?? ""} ${d.name_by_user ?? ""} ${d.model ?? ""}`);
    const engineEntity = entities.find(
      (e) =>
        e.platform === "jolt" &&
        /_llm_.+_decode_tokens_per_second$/.test(e.entity_id ?? "") &&
        isSpark(byId.get(e.device_id) ?? {}),
    );
    const member =
      (engineEntity && byId.get(engineEntity.device_id)) ??
      devices.find((d) => isSpark(d) && d.via_device_id);
    const cluster = member?.via_device_id ? byId.get(member.via_device_id) : undefined;
    if (!member || !cluster) {
      throw new Error("could not resolve a DGX Spark member + cluster device from the live registry");
    }
    const thor = devices.find(
      (d) => !d.via_device_id && /thor/i.test(`${d.name ?? ""} ${d.name_by_user ?? ""} ${d.model ?? ""}`),
    );
    if (!thor) throw new Error("could not resolve a standalone Jetson AGX Thor device from the live registry");
    const orin = devices.find(
      (d) => !d.via_device_id && /agx\s*orin/i.test(`${d.name ?? ""} ${d.name_by_user ?? ""} ${d.model ?? ""}`),
    );
    if (!orin) throw new Error("could not resolve a standalone Jetson AGX Orin device from the live registry");
    const memberEntities = entities.filter((e) => e.device_id === member.id);
    const findSensor = (pattern) =>
      memberEntities.find((e) => pattern.test(e.unique_id ?? e.entity_id ?? ""))?.entity_id ?? "";
    const series = {
      gpu: findSensor(/(?:^|[-_])gpu_utilization$/),
      decodeTps: findSensor(/(?:^|[-_])llm_.+_decode_tokens_per_second$/),
      joulesPerToken: findSensor(/(?:^|[-_])joules_per_token$/),
      savingsRate: findSensor(/(?:^|[-_])token_savings_rate$/),
      savingsTotal: findSensor(/(?:^|[-_])token_savings_total$/),
      costLocal: findSensor(/(?:^|[-_])token_cost_(?:local|owned)$/),
      costCloud: findSensor(/(?:^|[-_])token_cost_cloud$/),
    };
    if (Object.values(series).some((id) => id === "")) {
      throw new Error("DGX Spark member is missing one of the live telemetry entities");
    }
    return {
      deviceId: member.id,
      clusterId: cluster.id,
      deviceName: member.name_by_user || member.name || member.id,
      clusterName: cluster.name_by_user || cluster.name || cluster.id,
      thorId: thor.id,
      thorName: thor.name_by_user || thor.name || thor.id,
      orinId: orin.id,
      orinName: orin.name_by_user || orin.name || orin.id,
      series,
    };
  });
}

async function captureVariant({ deviceHeader, deviceStats, clusterHeader, clusterStats, theme, id, fleet }) {
  const series = fleet.series;
  const dark = theme === "dark";
  const logoData =
    "data:image/svg+xml;base64," +
    readFileSync(resolve(repo, `frontend/src/assets/logo/${dark ? "jolt_logo_white" : "jolt_logo"}.svg`)).toString("base64");
  const deviceData = [
    ["orin_nano", "Jetson Orin Nano"],
    ["agx_orin", "Jetson AGX Orin"],
    ["agx_thor", "Jetson AGX Thor"],
    ["dgx_spark", "DGX Spark"],
  ].map(([name, label]) => ({
    label,
    src:
      "data:image/png;base64," +
      readFileSync(resolve(repo, `frontend/src/assets/devices/optimized/${name}.png`)).toString("base64"),
  }));
  const topPad = 40;
  const bottomPad = 36;
  const leftTop = 18;
  const pad = 40;
  const isChips = id === "left-center-circles-bars-chips";
  const showOrin = id === "left-center-circles-bars" || isChips;
  const leftColW = showOrin ? 365 : 359;
  const colGap = 24;
  const gap = 16; // horizontal card gap == vertical card gap
  const rightStart = pad + leftColW + colGap;
  const rightEnd = 1280 - pad;
  const availableH = 640 - topPad - bottomPad;
  const devNatW = 500;
  const cluNatW = 620;
  const deviceBaseH = DEVICE_BASE[deviceHeader][deviceStats];
  const clusterBaseH = CLUSTER_BASE[clusterHeader][clusterStats];
  // All cards share ONE width: device height sets the max readable scale,
  // the two side-by-side cards must fit the right-hand area, and the stacked
  // right column (Cluster + Thor [+ Orin]) must fit height with equal gaps.
  const stackGaps = showOrin ? 2 : 1;
  const stackUnits =
    clusterBaseH / cluNatW +
    THOR_BASE_H / THOR_NAT_W +
    (showOrin ? ORIN_BASE_H / ORIN_NAT_W : 0);
  const maxStackW = (availableH - gap * stackGaps) / stackUnits;
  const devScaleMax = Math.min(0.82, availableH / deviceBaseH);
  const cardW = Math.min(
    devNatW * devScaleMax,
    (rightEnd - rightStart - gap) / 2,
    maxStackW,
  );
  const devScale = cardW / devNatW;
  const devVisW = cardW;
  const devVisH = deviceBaseH * devScale;
  const col2X = rightStart + cardW + gap;
  const cluScale = cardW / cluNatW;
  const cluVisW = cardW;
  const cluVisH = clusterBaseH * cluScale;
  const thorScale = cardW / THOR_NAT_W;
  const thorVisW = cardW;
  const thorVisH = THOR_BASE_H * thorScale;
  const orinScale = cardW / ORIN_NAT_W;
  const orinVisW = cardW;
  const orinVisH = ORIN_BASE_H * orinScale;
  const clusterX = col2X;
  const clusterY = topPad;
  const thorX = col2X;
  const thorY = topPad + cluVisH + gap;
  const orinX = col2X;
  const orinY = thorY + thorVisH + gap;

  const stageCss = `
    html,body{margin:0;padding:0;}
    #hero-stage { position:fixed; inset:0; width:1280px; height:640px; overflow:hidden; z-index:99999;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color:${dark ? "#e8eaed" : "#1b1f24"};
      background:${dark ? "#0c0f13" : "#ffffff"}; }
    #hero-stage .left-col { position:absolute; left:${pad}px; top:${leftTop}px; bottom:${bottomPad}px; width:${leftColW}px; z-index:5; display:flex; flex-direction:column; justify-content:space-between; }
    #hero-stage .brand-block { display:flex; flex-direction:column; align-items:flex-start; gap:0; }
    #hero-stage .brand-logo { height:84px; width:auto; display:block; }
    #hero-stage .accent-line { width:64px; height:3px; background:#ffeb0a; border-radius:2px; margin-top:10px; }
    #hero-stage .tagline { margin-top:22px; font-size:14px; line-height:1.6; color:${dark ? "#c7ccd3" : "#36404a"}; font-weight:500; }
    #hero-stage .tagline b { color:${dark ? "#ffffff" : "#111418"}; }
    #hero-stage .device-row { display:flex; align-items:center; justify-content:space-between; align-self:stretch; width:100%; margin-top:28px; }
    #hero-stage .device-row img { height:56px; width:auto; display:block; filter: drop-shadow(0 6px 10px ${dark ? "rgba(0,0,0,.35)" : "rgba(15,23,42,.14)"}); }
    #hero-stage .feature-chips { display:flex; align-items:center; justify-content:space-between; align-self:stretch; width:100%; margin-top:28px; gap:6px; white-space:nowrap; }
    #hero-stage .feature-chip { border:1px solid ${dark ? "rgba(255,255,255,.3)" : "rgba(17,20,24,.3)"}; border-radius:999px; padding:6px 8px; font-size:11px; line-height:1; font-weight:500; color:${dark ? "#e8eaed" : "#1b1f24"}; }
    #hero-stage .components { margin:0; padding:0; list-style:none; display:flex; flex-direction:column; gap:7px; font-size:15px; line-height:1.45; color:${dark ? "#c7ccd3" : "#36404a"}; }
    #hero-stage .components li { position:relative; padding-left:17px; }
    #hero-stage .components li::before { content:""; position:absolute; left:0; top:.55em; width:6px; height:6px; border-radius:50%; background:${dark ? "#ffeb0a" : "#111418"}; }
    #hero-stage .components b { display:block; color:${dark ? "#ffffff" : "#111418"}; font-weight:600; }
    #hero-stage .components .desc { display:block; }
    #hero-stage .card-slot { position:absolute; z-index:3; filter: drop-shadow(0 14px 30px ${dark ? "rgba(0,0,0,.45)" : "rgba(15,23,42,.12)"}); }
    #hero-stage .card-slot > * { display:block; transform-origin: top left; }
  `;

  const browser = await chromium.launch({ headless: true });
  try {
    const ctx = await browser.newContext({
      storageState: hassState,
      viewport: { width: 1280, height: 640 },
      deviceScaleFactor: 1,
    });
    const page = await ctx.newPage();
    page.on("console", (m) => {
      if (m.type() === "error") console.log("[hero] console:", m.text());
    });
    await page.emulateMedia({ colorScheme: theme });
    await page.goto(`${stack.hassUrl}/jetson-e2e`);
    await page.waitForFunction(
      () => Boolean(document.querySelector("home-assistant")?.hass?.states),
      null,
      { timeout: 30_000 },
    );
    await page.waitForTimeout(500);
    const resolved = await resolveFleet(page);
    const live = await page.evaluate(
      async ({ stageCss, cardUrl, deviceHeader, deviceStats, clusterHeader, clusterStats, dark, devScale, cluScale, thorScale, orinScale, showOrin, isChips, devNatW, cluNatW, topPad, bottomPad, rightStart, clusterX, clusterY, thorX, thorY, orinX, orinY, deviceId, clusterId, thorId, orinId, logoData, deviceData, series }) => {
        const ha = document.querySelector("home-assistant");
        const hass = () => ha.hass;
        const heroHass = () => {
          const raw = hass();
          const devices = raw.devices;
          const heroNames = {
            [deviceId]: "DGX Spark",
            [orinId]: "Jetson AGX Orin",
          };
          const rename = (device) => {
            const label = device ? heroNames[device.id] : undefined;
            return label
              ? { ...device, name: label, name_by_user: label }
              : device;
          };
          const patched = Array.isArray(devices)
            ? devices.map(rename)
            : Object.fromEntries(
                Object.entries(devices ?? {}).map(([id, device]) => [
                  id,
                  rename(device),
                ]),
              );
          return { ...raw, devices: patched };
        };
        const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
        const style = document.createElement("style");
        style.textContent = stageCss;
        document.head.appendChild(style);
        const stage = document.createElement("div");
        stage.id = "hero-stage";
        const featureLabels = [
          "100 entities per device",
          "SSE push",
          "Visual editor",
          "No YAML",
        ];
        const leftRowHtml = isChips
          ? `<div class="feature-chips" aria-label="Jolt features">${featureLabels
              .map((label) => `<span class="feature-chip">${label}</span>`)
              .join("")}</div>`
          : `<div class="device-row" aria-label="Supported devices">${deviceData
              .map((d) => `<img src="${d.src}" alt="${d.label}">`)
              .join("")}</div>`;
        stage.innerHTML = `
          <div class="left-col">
            <div class="brand-block">
              <img class="brand-logo" src="${logoData}" alt="Jolt">
              <div class="accent-line"></div>
              <div class="tagline"><b>Every joule your edge AI fleet burns</b> — measured, priced and compared, live in Home Assistant.</div>
              ${leftRowHtml}
            </div>
            <ul class="components" aria-label="Jolt components">
              <li><b>Device Agent</b><span class="desc">full jtop telemetry over API from each device</span></li>
              <li><b>Home Assistant Integration</b><span class="desc">SSE sensors, energy usage, full hardware controls</span></li>
              <li><b>Custom Cards for your Dashboard</b><span class="desc">Custom Device &amp; Cluster Cards with visual editor</span></li>
              <li><b>Cost Lens</b><span class="desc">Local AI vs Cloud real-time token economics</span></li>
              <li><b>Automation Blueprints</b><span class="desc">Adjustable alerting, cooling and power guardrails</span></li>
            </ul>
          </div>
          <div class="card-slot" id="slot-device" style="left:${rightStart}px; top:${topPad}px;"></div>
          <div class="card-slot" id="slot-cluster" style="left:${clusterX}px; top:${clusterY}px;"></div>
          <div class="card-slot" id="slot-thor" style="left:${thorX}px; top:${thorY}px;"></div>
          ${showOrin ? `<div class="card-slot" id="slot-orin" style="left:${orinX}px; top:${orinY}px;"></div>` : ""}`;
        document.body.appendChild(stage);
        ha.style.visibility = "hidden";
        document.documentElement.style.background = dark ? "#0c0f13" : "#ffffff";
        document.body.style.background = dark ? "#0c0f13" : "#ffffff";

        await import(new URL(cardUrl, location.href).href);
        const setPrefs = (kind) => {
          const base = `jolt-card:${kind === "device" ? deviceId : clusterId}:`;
          localStorage.setItem(base + "inference", "open");
          if (kind === "device") localStorage.setItem(base + "costs", "open");
        };
        const mount = async (kind, cfg, slot, naturalW, scale) => {
          setPrefs(kind);
          const tag = kind === "device" ? "jolt-device-card" : "jolt-cluster-card";
          const el = document.createElement(tag);
          el.style.width = `${naturalW}px`;
          el.style.transform = `scale(${scale})`;
          el.setConfig(cfg);
          el.hass = heroHass();
          document.getElementById(slot).appendChild(el);
          for (let i = 0; i < 150; i++) {
            await el.updateComplete?.catch(() => {});
            if (el.shadowRoot?.querySelector("ha-card")) break;
            await sleep(40);
          }
          return el;
        };
        const dev = await mount(
          "device",
          {
            type: "custom:jolt-device-card",
            device: deviceId,
            header: deviceHeader,
            stats: deviceStats,
            gauges: ["gpu", "cpu", "memory", "power", "fan"],
            sections: ["temperature", "inference", "costs"],
            charts: {
              inference: { enabled: true, entity: series.decodeTps, hours: 0.1 },
              costs: { enabled: true, hours: 0.1 },
            },
          },
          "slot-device",
          devNatW,
          devScale,
        );
        const clu = await mount(
          "cluster",
          {
            type: "custom:jolt-cluster-card",
            cluster: clusterId,
            header: clusterHeader,
            stats: clusterStats,
            gauges: ["gpu", "cpu", "memory", "power", "fan"],
            sections: ["temperature", "inference"],
          },
          "slot-cluster",
          cluNatW,
          cluScale,
        );
        // Compact Jetson AGX Thor hero-only card under the Cluster Card.
        const thor = await mount(
          "device",
          {
            type: "custom:jolt-device-card",
            device: thorId,
            header: "left",
            stats: "circles",
            gauges: ["gpu", "cpu", "memory", "power", "fan"],
            sections: [],
          },
          "slot-thor",
          500,
          thorScale,
        );
        // Selected variant also gets the minimal Jetson AGX Orin card:
        // Left header, no Hero Stats, no sections.
        const orin = showOrin
          ? await mount(
              "device",
              {
                type: "custom:jolt-device-card",
                device: orinId,
                header: "left",
                stats: "none",
                sections: [],
              },
              "slot-orin",
              500,
              orinScale,
            )
          : null;

        // Wait for both live charts, then for a real-time snapshot that is
        // unambiguously "running LLM on the edge and saving vs cloud".
        let snapshot = null;
        const deadline = Date.now() + 60_000;
        while (Date.now() < deadline) {
          dev.hass = heroHass();
          clu.hass = heroHass();
          thor.hass = heroHass();
          if (orin) orin.hass = heroHass();
          await dev.updateComplete;
          await clu.updateComplete;
          await thor.updateComplete;
          if (orin) await orin.updateComplete;
          const lineA = dev.shadowRoot?.querySelector(
            '.section-chart[data-section-chart="inference"] path.chart-line',
          );
          const lineB = dev.shadowRoot?.querySelector(
            '.section-chart[data-section-chart="costs"] path.chart-line',
          );
          const st = hass().states ?? {};
          const num = (key) => {
            const raw = st[key]?.state;
            const value = raw === undefined || raw === "" ? NaN : Number(raw);
            return Number.isFinite(value) ? value : NaN;
          };
          const gpu = num(series.gpu);
          const tps = num(series.decodeTps);
          const jpt = num(series.joulesPerToken);
          const rate = num(series.savingsRate);
          const saved = num(series.savingsTotal);
          const local = num(series.costLocal);
          const cloud = num(series.costCloud);
          if (lineA && lineB && gpu > 50 && tps > 0 && rate > 0.005 && Number.isFinite(saved) && Number.isFinite(jpt)) {
            snapshot = { gpu, tps, jpt, rate, saved, local, cloud };
            break;
          }
          await sleep(300);
        }
        if (!snapshot) throw new Error("live engine snapshot never satisfied active+positive-savings gate");
        // Freeze the exact same snapshot into the cards and the callout.
        dev.hass = heroHass();
        clu.hass = heroHass();
        thor.hass = heroHass();
        if (orin) orin.hass = heroHass();
        await dev.updateComplete;
        await clu.updateComplete;
        await thor.updateComplete;
        if (orin) await orin.updateComplete;
        const leftCol = stage.querySelector(".left-col");
        if (leftCol && leftCol.scrollHeight > leftCol.clientHeight + 1) {
          throw new Error(`left column overflows: scrollHeight=${leftCol.scrollHeight}, clientHeight=${leftCol.clientHeight}`);
        }
        const chipsRow = stage.querySelector(".feature-chips");
        if (chipsRow && chipsRow.scrollWidth > chipsRow.clientWidth + 1) {
          throw new Error(`feature chips overflow: scrollWidth=${chipsRow.scrollWidth}, clientWidth=${chipsRow.clientWidth}`);
        }
        const dr = dev.getBoundingClientRect();
        const cr = clu.getBoundingClientRect();
        const tr = thor.getBoundingClientRect();
        const or = orin?.getBoundingClientRect();
        const bottoms = [dr, cr, tr, ...(or ? [or] : [])].map((r) => r.bottom);
        if (bottoms.some((b) => b > 640 - bottomPad + 1)) {
          throw new Error(`card exceeds bottom padding: device=${dr.bottom}, cluster=${cr.bottom}, thor=${tr.bottom}, orin=${or?.bottom}, limit=${640 - bottomPad}`);
        }
        const widths = [dr, cr, tr, ...(or ? [or] : [])].map((r) => r.width);
        if (widths.some((w) => Math.abs(w - dr.width) > 1)) {
          throw new Error(`card widths differ: ${widths.join(", ")}`);
        }
        return {
          ...snapshot,
          deviceH: Math.round(dr.height),
          clusterH: Math.round(cr.height),
          thorH: Math.round(tr.height),
          deviceBottom: Math.round(dr.bottom),
          clusterBottom: Math.round(cr.bottom),
          thorBottom: Math.round(tr.bottom),
          orinBottom: or ? Math.round(or.bottom) : null,
        };
      },
      {
        stageCss,
        cardUrl: stack.cardResourceUrl,
        deviceHeader,
        deviceStats,
        clusterHeader,
        clusterStats,
        dark,
        devScale,
        cluScale,
        thorScale,
        orinScale,
        showOrin,
        isChips,
        devNatW,
        cluNatW,
        topPad,
        bottomPad,
        rightStart,
        clusterX,
        clusterY,
        thorX,
        thorY,
        orinX,
        orinY,
        deviceId: resolved.deviceId,
        clusterId: resolved.clusterId,
        thorId: resolved.thorId,
        orinId: resolved.orinId,
        logoData,
        deviceData,
        series: resolved.series,
      },
    );
    const path = resolve(outDir, `${id}-${theme}.png`);
    await page.screenshot({ path, clip: { x: 0, y: 0, width: 1280, height: 640 } });
    const bottomDeltas = [live.deviceBottom, live.clusterBottom, live.thorBottom];
    if (live.orinBottom !== null) bottomDeltas.push(live.orinBottom);
    console.log(
      `[hero] ${id}-${theme}: ${live.tps.toFixed(1)} tok/s, ${live.jpt.toFixed(3)} J/tok, saved ${live.saved.toFixed(2)}, rate ${live.rate.toFixed(4)}, bottom Δ ${bottomDeltas.map((b) => 640 - b).join("/")}px — ${path}`,
    );
  } finally {
    await browser.close();
  }
}

const main = async () => {
  mkdirSync(outDir, { recursive: true });
  const load = args["load-url"] ? await startLoad(args["load-url"]) : null;
  try {
    const onlyVariant = args.variant;
    const onlyTheme = args.theme;
    for (const theme of THEMES) {
      if (onlyTheme && theme !== onlyTheme) continue;
      for (const variant of VARIANTS) {
        if (onlyVariant && variant.id !== onlyVariant) continue;
        // Each capture resolves the fleet itself to guard against stale IDs.
        const browser = await chromium.launch({ headless: true });
        try {
          const ctx = await browser.newContext({
            storageState: hassState,
            viewport: { width: 1280, height: 640 },
            deviceScaleFactor: 1,
          });
          const page = await ctx.newPage();
          await page.goto(`${stack.hassUrl}/jetson-e2e`);
          await page.waitForFunction(
            () => Boolean(document.querySelector("home-assistant")?.hass?.states),
            null,
            { timeout: 30_000 },
          );
          const fleet = await resolveFleet(page);
          await ctx.close();
          await captureVariant({ ...variant, theme, fleet });
        } finally {
          await browser.close();
        }
      }
    }
  } finally {
    load?.stop();
  }
};

await main();
