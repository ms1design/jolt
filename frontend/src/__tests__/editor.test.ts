/**
 * Editor tests: the native ha-form rendering, the device selector's
 * integration filter (`ha-selector-device`, value = device id),
 * the variant dropdown, and the config-changed dispatch (the
 * detail wraps `{ config }`).
 *
 * happy-dom never defines `ha-form` (the HA frontend provides it at
 * runtime), so the tests read the element's bound properties and
 * dispatch its `value-changed` exactly like the real component.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import "./../editor";
import { FIELD_LABELS, type JoltDeviceCardEditor } from "../editor";
import type {
  EditorFormData,
  HaFormSchemaEntry,
  HassLike,
} from "../types";
import { DEVICE_ID, makeHass } from "./mock-hass";
import { MEMBER_DEVICE_IDS, makeClusterHass } from "./mock-hass";

/** The frontend-bound surface of the (undefined-in-tests) ha-form tag. */
interface BoundForm extends HTMLElement {
  schema?: readonly HaFormSchemaEntry[];
  data?: EditorFormData;
  hass?: HassLike;
}

/** The configured device — the device picker's value (the id itself). */
const DEVICE = "dev-1";

function getForm(el: JoltDeviceCardEditor): BoundForm {
  return el.shadowRoot!.querySelector("ha-form") as BoundForm;
}

/** Flatten the schema tree (grid/expandable groups included). */
function flattenSchema(
  entries: readonly HaFormSchemaEntry[],
): HaFormSchemaEntry[] {
  const flat: HaFormSchemaEntry[] = [];
  for (const entry of entries) {
    flat.push(entry);
    if (entry.schema !== undefined) flat.push(...flattenSchema(entry.schema));
  }
  return flat;
}

function schemaEntry(
  el: JoltDeviceCardEditor,
  name: string,
): HaFormSchemaEntry | undefined {
  return flattenSchema(getForm(el).schema ?? []).find(
    (entry) => entry.name === name,
  );
}

/** Simulate a ha-form user edit — the real element fires value-changed. */
function changeForm(
  el: JoltDeviceCardEditor,
  patch: Partial<EditorFormData>,
): void {
  const form = getForm(el);
  const data = { ...form.data, ...patch };
  form.dispatchEvent(
    new CustomEvent("value-changed", { detail: { value: data } }),
  );
}

async function renderEditor(
  hass: HassLike = makeHass({ fan: true }),
): Promise<JoltDeviceCardEditor> {
  const el = document.createElement(
    "jolt-device-card-editor",
  ) as JoltDeviceCardEditor;
  el.hass = hass;
  el.setConfig({ type: "custom:jolt-device-card", device: DEVICE_ID });
  document.body.appendChild(el);
  await el.updateComplete;
  await el.updateComplete;
  return el;
}

beforeEach(() => {
  document.body.innerHTML = "";
});

describe("jolt-device-card-editor", () => {
  it("renders the native ha-form with hass wired", async () => {
    const hass = makeHass({ fan: true });
    const el = await renderEditor(hass);
    const form = getForm(el);
    expect(form).not.toBeNull();
    expect(form.hass).toBe(hass);
    expect(form.schema?.length).toBeGreaterThan(0);
  });

  it("identity row: image picker lists NON-cluster devices with renders", async () => {
    const el = await renderEditor(makeClusterHass({ interconnect: true }));
    const picker = el.shadowRoot!.querySelector(
      "ha-generic-picker",
    ) as unknown as {
      label?: string;
      value?: string;
      getItems?: () => Array<{
        id: string;
        primary: string;
        image?: string;
        units?: number;
      }>;
    };
    expect(picker).toBeDefined();
    expect(picker.label).toBe("Jetson device");
    // ha-generic-picker owns the field; the form schema has no device row.
    expect(schemaEntry(el, "device")).toBeUndefined();
    // Members only — the cluster hub is the Cluster Card's field; every
    // row carries its render, no tower units (standalone devices).
    const items = picker.getItems!();
    expect(items.map((item) => item.id).sort()).toEqual([
      ...MEMBER_DEVICE_IDS,
    ]);
    for (const item of items) {
      expect(item.image, `${item.id} render`).toMatch(/^data:image/);
      expect(item.units ?? 1).toBe(1);
    }
  });

  it("identity picker binds config.device and round-trips the pick", async () => {
    const el = await renderEditor();
    const picker = el.shadowRoot!.querySelector(
      "ha-generic-picker",
    ) as unknown as HTMLElement & { value?: string };
    expect(picker.value).toBe(DEVICE);
    const seen: Array<{ config?: { device?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { device?: string } }>).detail,
      ),
    );
    picker.dispatchEvent(
      new CustomEvent("value-changed", { detail: { value: "dev-9" } }),
    );
    expect(seen).toHaveLength(1);
    // The value IS the device id — no entity projection in between.
    expect(seen[0]?.config?.device).toBe("dev-9");
    // The form schema carries no device row: a form edit preserves it.
    changeForm(el, { stats: "bars" });
    const last = seen[seen.length - 1] as { config?: { device?: string } };
    expect(last.config?.device).toBe("dev-9");
  });

  it("identity picker renders nothing without integration devices", async () => {
    const hass = makeHass();
    const bare: HassLike = { ...hass, entities: {}, devices: {} };
    const el = await renderEditor(bare);
    const picker = el.shadowRoot!.querySelector(
      "ha-generic-picker",
    ) as unknown as { getItems?: () => unknown[] };
    expect(picker).toBeDefined();
    expect(picker.getItems!()).toEqual([]);
  });

  it("picker pick and clear drive config.device; form edits preserve it", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { device?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { device?: string } }>).detail,
      ),
    );
    const picker = el.shadowRoot!.querySelector(
      "ha-generic-picker",
    ) as unknown as HTMLElement;
    picker.dispatchEvent(
      new CustomEvent("value-changed", { detail: { value: "dev-9" } }),
    );
    expect(seen).toHaveLength(1);
    // HA shell contract: the payload lives on `detail.config`; the value
    // IS the device id — no entity→device projection in between.
    expect(seen[0]?.config?.device).toBe("dev-9");
    // The clear affordance: absent value ⇒ empty device.
    picker.dispatchEvent(
      new CustomEvent("value-changed", { detail: {} }),
    );
    expect(seen).toHaveLength(2);
    expect(seen[1]?.config?.device).toBe("");
  });

  it("detail.config round-trips a HA-like shell handler", async () => {
    // Mirrors frontend_latest `_handleUIConfigChanged`: reads
    // `e.detail.config` and enumerates it — throws on a bare detail.
    const el = await renderEditor();
    const persisted: Array<Record<string, unknown>> = [];
    el.addEventListener("config-changed", (event) => {
      const config = (
        event as CustomEvent<{ config: Record<string, unknown> }>
      ).detail.config;
      Object.keys(config).forEach((key) => void key); // the exact throw site
      persisted.push(config);
    });
    changeForm(el, { stats: "bars" });
    const saved = persisted[persisted.length - 1];
    expect(saved?.stats).toBe("bars");
    // Variant is legacy-load only — never written
    expect("variant" in saved).toBe(false);
  });

  it("r9: hero style is a dropdown with the None/Bars/Circles/Chips ladder", async () => {
    const el = await renderEditor();
    const stats = schemaEntry(el, "stats");
    expect(stats!.selector!.select!.mode).toBe("dropdown");
    const options = stats!.selector!.select!.options as Array<{
      value: string;
      label: string;
    }>;
    expect(options.map((option) => option.value)).toEqual([
      "none",
      "bars",
      "circles",
      "chips",
    ]);
    expect(options.map((option) => option.label)).toEqual([
      "None",
      "Bars",
      "Circles",
      "Chips",
    ]);
    // NO Header Details field remains — the hero style carries density
    expect(schemaEntry(el, "variant")).toBeUndefined();
    // the legacy density maps on load: detailed→bars, chip→chips, compact→none
    for (const [variant, expected] of [
      ["detailed", "bars"],
      ["chip", "chips"],
      ["compact", "none"],
    ] as const) {
      const probe = await renderEditor();
      probe.setConfig({ type: "custom:jolt-device-card", variant } as never);
      await probe.updateComplete;
      expect(getForm(probe).data?.stats, variant).toBe(expected);
    }
  });
  it("r9: hero style dispatches wrapped; the legacy variant key is stripped", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      variant: "chip",
    } as never);
    await el.updateComplete;
    const seen: Array<{ config?: { stats?: string; variant?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{ config?: { stats?: string; variant?: unknown } }>
        ).detail,
      ),
    );
    changeForm(el, { stats: "bars" });
    expect(seen.at(-1)?.config?.stats).toBe("bars");
    expect("variant" in (seen.at(-1)?.config ?? {})).toBe(false);
  });

  it("hero style is a native dropdown; r18 defaults keyless configs to circles", async () => {
    const el = await renderEditor();
    const stats = schemaEntry(el, "stats");
    expect(stats!.selector!.select!.mode).toBe("dropdown");
    const options = stats!.selector!.select!.options as Array<{ value: string }>;
    expect(options.map((option) => option.value)).toEqual([
      "none",
      "bars",
      "circles",
      "chips",
    ]);
    // The keyless default is circles; explicit values keep theirs
    expect(getForm(el).data?.stats).toBe("circles");
    const seen: Array<{ config?: { stats?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { stats?: string } }>).detail),
    );
    changeForm(el, { stats: "circles" });
    expect(seen.some((detail) => detail.config?.stats === "circles")).toBe(true);
  });

  it("chart toggles + entity overrides project onto config.charts", async () => {
    const el = await renderEditor();
    // schema: per section a boolean + an entity picker (device-filtered)
    // The entity/hours fields hide until the switch is on
    expect(
      flattenSchema(getForm(el).schema ?? []).some(
        (entry) => entry.name === "chart_temperature_entity",
      ),
    ).toBe(false);
    const tempEntries = flattenSchema(getForm(el).schema ?? []).filter(
      (entry) => entry.name === "chart_temperature",
    );
    const tempBool = tempEntries.find((entry) => entry.selector?.boolean);
    expect(tempBool?.selector?.boolean).toBeDefined();
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_temperature: true },
    });
    await el.updateComplete; // the reveal reshapes the schema
    const tempEntity = flattenSchema(getForm(el).schema ?? []).find(
      (entry) => entry.name === "chart_temperature_entity",
    );
    const include = tempEntity!.selector!.entity!.include_entities as string[];
    expect(include).toContain("sensor.jetson_orin_nx_16gb_temperature_cpu");
    expect(include.every((id) => id.includes("jetson_orin_nx_16gb"))).toBe(true);

    const seen: Array<{ config?: { charts?: Record<string, unknown> } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { charts?: Record<string, unknown> } }>)
          .detail,
      ),
    );
    // boolean only ⇒ the canonical default spec
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_fan: true },
    });
    expect(seen.at(-1)?.config?.charts?.fan).toEqual({
      enabled: true,
      hours: 24,
    });
    // boolean + override ⇒ canonical object carrying the entity
    changeForm(el, {
      charts: {
        ...(getForm(el).data?.charts ?? {}),
        chart_fan: true,
        chart_fan_entity: "sensor.jetson_orin_nx_16gb_fan_speed",
      },
    });
    await el.updateComplete; // the draft (and prop) carries the entity
    expect(seen.at(-1)?.config?.charts?.fan).toEqual({
      enabled: true,
      entity: "sensor.jetson_orin_nx_16gb_fan_speed",
      hours: 24,
    });
    // untouched sections emit no key (absent ⇒ off) — clocks is never
    // touched in this flow; temperature ON carries over the spreads
    expect(seen.at(-1)?.config?.charts?.clocks).toBeUndefined();
    // Retention: hide ⇒ re-reveal keeps the entity (the form draft,
    // not the canonical config, carries hidden values)
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_fan: false },
    });
    await el.updateComplete;
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_fan: true },
    });
    await el.updateComplete;
    expect(getForm(el).data?.charts?.chart_fan_entity).toBe(
      "sensor.jetson_orin_nx_16gb_fan_speed",
    );
  });

  it("r18: a reordered sections list round-trips order-faithful", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { sections?: string[] } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { sections?: string[] } }>).detail,
      ),
    );
    changeForm(el, { sections: ["fan", "temperature"] });
    expect(seen.at(-1)?.config?.sections).toEqual(["fan", "temperature"]);
    await el.updateComplete;
    // the draft mirrors the emitted state — the order survives re-render
    expect(getForm(el).data?.sections).toEqual(["fan", "temperature"]);
  });

  it("round 7: sections is ONE device-scoped multi-select (no per-key booleans)", async () => {
    const el = await renderEditor();
    const panels = flattenSchema(getForm(el).schema ?? []).find(
      (entry) => entry.type === "expandable" && entry.title === "Sections",
    );
    const multi = panels!.schema!.find((entry) => entry.name === "sections");
    const selector = multi?.selector?.select;
    expect(selector?.multiple).toBe(true);
    expect(
      (selector!.options as Array<{ value: string }>).map(
        (option) => option.value,
      ),
    ).toEqual([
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
    // no legacy per-key boolean entries remain in the group
    expect(
      panels!.schema!.some(
        (entry) => entry.name === "temperature" && entry.selector?.boolean,
      ),
    ).toBe(false);
  });

  it("round 7: legacy panels map loads as the selection; write emits canonical sections", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      panels: { fan: false, diagnostics: false },
    } as never);
    await el.updateComplete;
    // load: legacy map ⇒ selection (fan/diagnostics unselected)
    // Inference defaults visible too — the selection carries it
    expect(getForm(el).data?.sections).toEqual([
      "temperature",
      "clocks",
      "power",
      "engines",
      "inference",
      "costs",
      "network",
    ]);
    const seen: Array<{ config?: { sections?: string[]; panels?: unknown } }> =
      [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { sections?: string[] } }>).detail,
      ),
    );
    changeForm(el, { sections: ["temperature", "fan"] });
    const last = seen[seen.length - 1];
    expect(last.config?.sections).toEqual(["temperature", "fan"]);
    // canonical only: the legacy map is dropped on write
    expect("panels" in last.config!).toBe(false);
  });

  it("round 7 / r19: hero stats is ONE multi-select; selection ⇒ the order-bearing array", async () => {
    const el = await renderEditor();
    const group = flattenSchema(getForm(el).schema ?? []).find(
      (entry) => entry.type === "expandable" && entry.title === "Hero stats",
    );
    const multi = group!.schema!.find((entry) => entry.name === "gauges");
    expect(multi?.selector?.select?.multiple).toBe(true);
    // The combobox skin is FORCED — ha-selector-select's count auto
    // renders <=5-option multiples as a plain checkbox list, which hid
    // the chip UI on the 4-key hero (the real-dialog repro)
    expect(multi?.selector?.select?.mode).toBe("dropdown");
    expect(
      (multi!.selector!.select!.options as Array<{ value: string }>).map(
        (option) => option.value,
      ),
    ).toEqual([
      "cpu",
      "gpu",
      "memory",
      "power",
      "fan",
      "gpu_temp",
      "cpu_temp",
      "prefill",
      "decode",
    ]);
    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    // The selection array IS the config — order-bearing, verbatim
    changeForm(el, { gauges: ["cpu", "memory"] });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["cpu", "memory"]);
    changeForm(el, { gauges: ["power", "cpu"] });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["power", "cpu"]);
  });

  it("r19: legacy map loads visibility-only; empty selection ⇒ [] (all-hidden legal); write is canonical", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      gauges: { cpu: true, gpu: false, hue_lane: true },
    } as never);
    await el.updateComplete;
    // map arm ⇒ default five in default order minus hidden keys; the
    // extra temperature/phase gauges are opt-in via `true`
    expect(getForm(el).data?.gauges).toEqual([
      "cpu",
      "memory",
      "power",
      "fan",
    ]);
    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    changeForm(el, { gauges: [] });
    // all-hidden stays legal — the empty array; extras die (canonical out)
    expect(seen[seen.length - 1].config?.gauges).toEqual([]);
  });

  it("r19: an array gauges config round-trips ORDER-faithful", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      gauges: ["power", "cpu"],
    } as never);
    await el.updateComplete;
    // load: the array passes through as-is
    expect(getForm(el).data?.gauges).toEqual(["power", "cpu"]);
    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    // an UNRELATED edit keeps the order (the draft carries the array)
    changeForm(el, { name: "renamed" });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["power", "cpu"]);
  });

  it("round 7: charts write the canonical object; legacy bool/string load", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      charts: { temperature: true, clocks: "sensor.jetson_orin_nx_16gb_power_total" },
    } as never);
    await el.updateComplete;
    const data = getForm(el).data as {
      charts?: Record<string, unknown>;
    };
    expect(data.charts?.chart_temperature).toBe(true);
    expect(data.charts?.chart_temperature_hours).toBe("24");
    expect(data.charts?.chart_clocks_entity).toBe(
      "sensor.jetson_orin_nx_16gb_power_total",
    );
    const seen: Array<{ config?: { charts?: Record<string, unknown> } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { charts?: Record<string, unknown> } }>)
          .detail,
      ),
    );
    changeForm(el, {
      charts: {
        ...data.charts,
        chart_fan: true,
        chart_fan_hours: "168",
        chart_fan_entity: "sensor.jetson_orin_nx_16gb_fan_speed",
      },
    });
    const charts = seen[seen.length - 1].config?.charts ?? {};
    expect(charts.temperature).toEqual({ enabled: true, hours: 24 });
    expect(charts.clocks).toEqual({
      enabled: true,
      entity: "sensor.jetson_orin_nx_16gb_power_total",
      hours: 24,
    });
    expect(charts.fan).toEqual({
      enabled: true,
      entity: "sensor.jetson_orin_nx_16gb_fan_speed",
      hours: 168,
    });
  });

  it("new chart sections: power/engines/inference load, expose candidates, and write canonical specs", async () => {
    const hass = makeHass({ health: true, inference: true });
    const el = await renderEditor(hass);
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      charts: {
        power: true,
        engines: "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
        inference: { enabled: true, hours: 168 },
      },
    } as never);
    await el.updateComplete;
    await el.updateComplete;

    const data = getForm(el).data as { charts?: Record<string, unknown> };
    expect(data.charts?.chart_power).toBe(true);
    expect(data.charts?.chart_power_hours).toBe("24");
    expect(data.charts?.chart_power_entity).toBe("");
    expect(data.charts?.chart_engines).toBe(true);
    expect(data.charts?.chart_engines_entity).toBe(
      "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
    );
    expect(data.charts?.chart_inference).toBe(true);
    expect(data.charts?.chart_inference_hours).toBe("168");
    expect(data.charts?.chart_inference_entity).toBe("");

    // labels for every new chart field
    expect(FIELD_LABELS.chart_power).toBe("Power chart");
    expect(FIELD_LABELS.chart_power_entity).toBe("Power source");
    expect(FIELD_LABELS.chart_power_hours).toBe("Power range");
    expect(FIELD_LABELS.chart_engines).toBe("Engines chart");
    expect(FIELD_LABELS.chart_engines_entity).toBe("Engines source");
    expect(FIELD_LABELS.chart_engines_hours).toBe("Engines range");
    expect(FIELD_LABELS.chart_inference).toBe("Inference chart");
    expect(FIELD_LABELS.chart_inference_entity).toBe("Inference source");
    expect(FIELD_LABELS.chart_inference_hours).toBe("Inference range");

    const schema = flattenSchema(getForm(el).schema ?? []);
    expect(schema.find((entry) => entry.name === "chart_power")).toBeDefined();
    expect(schema.find((entry) => entry.name === "chart_engines")).toBeDefined();
    expect(
      schema.find((entry) => entry.name === "chart_inference"),
    ).toBeDefined();
    const includeFor = (name: string): string[] =>
      schema.find((entry) => entry.name === `${name}_entity`)!.selector!
        .entity!.include_entities as string[];
    expect(includeFor("chart_power")).toEqual([
      "sensor.jetson_orin_nx_16gb_power_total",
      "sensor.jetson_orin_nx_16gb_power_vdd_cpu_soc_mss",
      "sensor.jetson_orin_nx_16gb_power_vdd_gpu",
    ]);
    expect(includeFor("chart_engines")).toEqual([
      "sensor.jetson_orin_nx_16gb_codec_decoder_utilization",
      "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
      "sensor.jetson_orin_nx_16gb_engine_ape_load",
      "sensor.jetson_orin_nx_16gb_engine_vic_load",
    ]);
    expect(includeFor("chart_inference")).toEqual([
      "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second",
      "sensor.jetson_orin_nx_16gb_llm_vllm_8000_tokens_per_second",
    ]);

    const seen: Array<{ config?: { charts?: Record<string, unknown> } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { charts?: Record<string, unknown> } }>)
          .detail,
      ),
    );
    changeForm(el, {
      charts: {
        ...data.charts,
        chart_power: true,
        chart_power_hours: "6",
        chart_engines: true,
        chart_engines_hours: "24",
        chart_inference: true,
        chart_inference_hours: "72",
      },
    });
    const charts = seen.at(-1)?.config?.charts ?? {};
    expect(charts.power).toEqual({ enabled: true, hours: 6 });
    expect(charts.engines).toEqual({
      enabled: true,
      entity: "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
      hours: 24,
    });
    expect(charts.inference).toEqual({ enabled: true, hours: 72 });
  });

  it("round 7: null chart values (legal YAML) load disabled without warn-spam", async () => {
    const warn = vi.spyOn(console, "warn");
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: "dev-1",
      charts: { temperature: null, clocks: null },
    } as never);
    await el.updateComplete;
    const data = getForm(el).data as { charts?: Record<string, unknown> };
    expect(data.charts?.chart_temperature).toBe(false);
    expect(data.charts?.chart_clocks).toBe(false);
    // the formData projection is silent — no warn once per render
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it("r9: name owns a row; Header Details+Hero Style 2-col; header its own row", async () => {
    const el = await renderEditor();
    const grids = flattenSchema(getForm(el).schema ?? []).filter(
      (entry) => entry.type === "grid",
    ) as Array<{ schema?: Array<{ name?: string }> }>;
    const names = (g: { schema?: Array<{ name?: string }> }) =>
      (g.schema ?? []).map((e) => e.name);
    const nameGrid = grids.find((g) => names(g)[0] === "name");
    const pairGrid = grids.find(
      (g) => names(g).includes("stats") && names(g).includes("header"),
    );
    expect(nameGrid, "name solo grid").toBeDefined();
    expect(nameGrid!.schema).toHaveLength(1);
    // stats+header pair; NO solo header grid, NO variant field
    expect(pairGrid, "stats+header pair").toBeDefined();
    expect(pairGrid!.schema).toHaveLength(2);
    expect(grids.some((g) => names(g)[0] === "header")).toBe(false);
    // The Header Variant label lives on; the details field is gone
    expect(FIELD_LABELS.header).toBe("Header Variant");
    expect(schemaEntry(el, "variant")).toBeUndefined();
    const statsEntry = flattenSchema(getForm(el).schema ?? []).find(
      (entry) => entry.name === "stats",
    );
    expect(
      (
        statsEntry!.selector!.select!.options as Array<{ label: string }>
      )[0].label,
    ).toBe("None"); // the r9 ladder leads with None
  });

  it("r9: header normalizes on load; writes center only (absent = left)", async () => {
    const el = await renderEditor();
    el.setConfig({ type: "custom:jolt-device-card", header: "center" } as never);
    await el.updateComplete;
    expect(getForm(el).data?.header).toBe("center");
    el.setConfig({
      type: "custom:jolt-device-card",
      header: "sideways",
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.header).toBe("left");
    const seen: Array<{ config?: { header?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { header?: string } }>).detail),
    );
    changeForm(el, { header: "center" });
    expect(seen.at(-1)?.config?.header).toBe("center");
    // left ⇒ the key is dropped entirely (legacy-byte-equal configs)
    changeForm(el, { header: "left" });
    const last = seen.at(-1)?.config ?? {};
    expect("header" in last).toBe(false);
  });

  it("r9 unified: the hero style is the single density source (E5 retired)", async () => {
    const el = await renderEditor();
    const seen: Array<{
      config?: { stats?: string; variant?: unknown };
    }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{ config?: { stats?: string; variant?: unknown } }>
        ).detail,
      ),
    );
    const settle = async () => {
      await el.updateComplete;
      await new Promise((resolve) => setTimeout(resolve, 0));
    };
    await settle();
    // legacy density in, hero style out — one round-trip retires variant
    el.setConfig({
      type: "custom:jolt-device-card",
      variant: "detailed",
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.stats).toBe("bars");
    changeForm(el, { stats: "circles" });
    expect(seen.at(-1)?.config?.stats).toBe("circles");
    // the write carries NO variant key — the hero style replaced it
    expect("variant" in (seen.at(-1)?.config ?? {})).toBe(false);
    await settle();
    // …and the form shows the hero style, not the stale legacy density
    expect(getForm(el).data?.stats).toBe("circles");
  });

  it("round 7: chart entity pickers are section-filtered to the device", async () => {
    const el = await renderEditor();
    // The pickers reveal with the section switch
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_temperature: true },
    });
    await el.updateComplete; // the pickers reveal with the switch
    const form = getForm(el);
    const tempEntry = flattenSchema(form.schema ?? []).find(
      (entry) => entry.name === "chart_temperature_entity",
    );
    const include = tempEntry!.selector!.entity!.include_entities as string[];
    // only the device's temperature-class sensors
    expect(include.length).toBeGreaterThan(0);
    for (const id of include) {
      expect(id).toMatch(/^sensor\.jetson_orin_nx_16gb_temperature_/);
    }
    // the fan pickers reveal on their own switch — same dance
    changeForm(el, {
      charts: { ...(getForm(el).data?.charts ?? {}), chart_fan: true },
    });
    await el.updateComplete;
    const fanEntry = flattenSchema(getForm(el).schema ?? []).find(
      (entry) => entry.name === "chart_fan_entity",
    );
    const fanInclude = fanEntry!.selector!.entity!.include_entities as string[];
    expect(fanInclude).toContain("fan.jetson_orin_nx_16gb_fan");
    expect(fanInclude.some((id) => id.includes("temperature"))).toBe(false);
  });

  it("schema cache invalidates when registry arrives and state candidates change", async () => {
    const base = makeHass({ inference: true });
    let resolveRegistry!: (value: unknown) => void;
    const pendingRegistry = new Promise<unknown>((resolve) => {
      resolveRegistry = resolve;
    });
    const bare: HassLike = {
      ...base,
      entities: {},
      callWS: () => pendingRegistry,
    };
    const el = document.createElement(
      "jolt-device-card-editor",
    ) as JoltDeviceCardEditor;
    el.hass = bare;
    el.setConfig({
      type: "custom:jolt-device-card",
      device: DEVICE_ID,
      charts: { temperature: true },
    });
    document.body.appendChild(el);
    await el.updateComplete;
    await el.updateComplete;
    const entityInclude = (): string[] =>
      flattenSchema(getForm(el).schema ?? []).find(
        (entry) => entry.name === "chart_temperature_entity",
      )!.selector!.entity!.include_entities as string[];
    // mounted before registry data: override picker is empty
    expect(entityInclude()).toEqual([]);

    // registry lands → schema signature changes and pickers populate
    resolveRegistry(base.registry);
    await pendingRegistry;
    await new Promise((resolve) => setTimeout(resolve, 0));
    await el.updateComplete;
    expect(entityInclude()).toContain(
      "sensor.jetson_orin_nx_16gb_temperature_cpu",
    );

    // entity/state changes invalidate the cached schema too
    const cpu = "sensor.jetson_orin_nx_16gb_temperature_cpu";
    base.states[cpu]!.attributes = {
      ...base.states[cpu]!.attributes,
      device_class: "humidity",
      unit_of_measurement: "x",
    };
    el.hass = bare;
    await el.updateComplete;
    expect(entityInclude()).not.toContain(cpu);
  });

  it("panel toggle dispatches a wrapped config-changed (legacy contract preserved on the card side)", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { sections?: string[] } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { sections?: string[] } }>).detail,
      ),
    );
    // all sections selected by default; dropping one emits the list w/o it
    changeForm(el, {
      sections: (getForm(el).data?.sections ?? []).filter((k) => k !== "fan"),
    });
    const last = seen[seen.length - 1];
    expect(last.config?.sections).toEqual(
      expect.arrayContaining(["temperature", "clocks", "network", "diagnostics"]),
    );
    expect(last.config?.sections).not.toContain("fan");
  });

  it("name override and accent project through", async () => {
    const el = await renderEditor();
    const seen: Array<{
      config?: { name?: string; accent?: string };
    }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { name?: string; accent?: string } }>)
          .detail,
      ),
    );
    changeForm(el, { name: "My Jetson", accent: "#ff0000" });
    const last = seen[seen.length - 1];
    expect(last.config?.name).toBe("My Jetson");
    expect(last.config?.accent).toBe("#ff0000");
  });

  it("setConfig merges defaults", async () => {
    const el = await renderEditor();
    el.setConfig({ type: "custom:jolt-device-card", accent: "#ff0000" });
    expect(el.config.accent).toBe("#ff0000");
    expect(el.config.type).toBe("custom:jolt-device-card");
    expect(el.config.compact).toBeUndefined();
  });
});
describe("image_plate editor round-trip", () => {
  const plateEvents = (
    el: JoltDeviceCardEditor,
  ): Array<{ config?: { image_plate?: boolean; name?: string } }> => {
    const seen: Array<{
      config?: { image_plate?: boolean; name?: string };
    }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{
            config?: { image_plate?: boolean; name?: string };
          }>
        ).detail,
      ),
    );
    return seen;
  };

  it("form data seeds the effective default (plate OFF, bare hero)", async () => {
    const el = await renderEditor();
    expect(getForm(el).data?.image_plate).toBe(false);
  });

  it("checking persists image_plate true; unchecking false", async () => {
    const el = await renderEditor();
    const seen = plateEvents(el);
    changeForm(el, { image_plate: true });
    expect(seen[0]?.config?.image_plate).toBe(true);
    // the editor's own state carries it too — after the re-render lands
    await el.updateComplete;
    expect(getForm(el).data?.image_plate).toBe(true);
    changeForm(el, { image_plate: false });
    expect(seen[1]?.config?.image_plate).toBe(false);
  });

  it("an unrelated edit keeps the stored plate value", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: DEVICE_ID,
      image_plate: true,
    });
    await el.updateComplete;
    const seen = plateEvents(el);
    changeForm(el, { name: "renamed" });
    expect(seen[0]?.config?.image_plate).toBe(true);
    expect(seen[0]?.config?.name).toBe("renamed");
  });
});

describe("T44 editor gauge keys", () => {
  it("exposes temperature and phase gauges with labels and canonical round-trip", async () => {
    const el = await renderEditor();
    const gauges = schemaEntry(el, "gauges")!;
    const options = (
      gauges.selector!.select!.options as Array<{
        value: string;
        label: string;
      }>
    ).map((option) => [option.value, option.label]);
    expect(options).toEqual(
      expect.arrayContaining([
        ["gpu_temp", "GPU temperature"],
        ["cpu_temp", "CPU temperature"],
        ["prefill", "Prefill tok/s"],
        ["decode", "Decode tok/s"],
      ]),
    );

    el.setConfig({
      type: "custom:jolt-device-card",
      device: DEVICE_ID,
      gauges: ["prefill", "gpu_temp", "cpu_temp", "decode"],
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.gauges).toEqual([
      "prefill",
      "gpu_temp",
      "cpu_temp",
      "decode",
    ]);

    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    changeForm(el, {
      gauges: ["decode", "cpu_temp", "nope", "gpu_temp", "prefill"],
    });
    expect(seen[seen.length - 1].config?.gauges).toEqual([
      "decode",
      "cpu_temp",
      "gpu_temp",
      "prefill",
    ]);
  });

  it("legacy gauge map keeps extras opt-in and honors explicit true/false", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-device-card",
      device: DEVICE_ID,
      gauges: { gpu_temp: true, cpu_temp: false, prefill: true, decode: false },
    } as never);
    await el.updateComplete;
    const selection = getForm(el).data?.gauges ?? [];
    expect(selection).toEqual([
      "gpu",
      "cpu",
      "memory",
      "power",
      "fan",
      "gpu_temp",
      "prefill",
    ]);
  });

  it("default gauges selection is the five hero defaults", async () => {
    const el = await renderEditor();
    expect(getForm(el).data?.gauges).toEqual([
      "gpu",
      "cpu",
      "memory",
      "power",
      "fan",
    ]);
  });
});
