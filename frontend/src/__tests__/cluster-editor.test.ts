/**
 * Cluster-editor tests: the native ha-form rendering, the DEVICE picker
 * parity (integration-filtered, member→cluster via-resolution), the
 * canonical multi-select writes (gauges order-bearing / sections list,
 * legacy panels dropped), and the config-changed dispatch (same CR
 * contract as the device editor).
 */

import { beforeEach, describe, expect, it } from "vitest";
import "./../cluster-editor";
import type { JoltClusterCardEditor } from "../cluster-editor";
import type {
  ClusterEditorFormData,
  HaFormSchemaEntry,
  HassLike,
} from "../types";
import {
  CLUSTER_DEVICE_ID,
  DEVICE_ID,
  makeClusterHass,
  type MockHass,
} from "./mock-hass";
import type {
  HaDevice,
  HaEntityRegistryEntry,
} from "../types";

/** The frontend-bound surface of the (undefined-in-tests) ha-form tag. */
interface BoundForm extends HTMLElement {
  schema?: readonly HaFormSchemaEntry[];
  data?: ClusterEditorFormData;
  hass?: HassLike;
}

function getForm(el: JoltClusterCardEditor): BoundForm {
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
  el: JoltClusterCardEditor,
  name: string,
): HaFormSchemaEntry | undefined {
  return flattenSchema(getForm(el).schema ?? []).find(
    (entry) => entry.name === name,
  );
}

/** Simulate a ha-form user edit — the real element fires value-changed. */
function changeForm(
  el: JoltClusterCardEditor,
  patch: Partial<ClusterEditorFormData>,
): void {
  const form = getForm(el);
  const data = { ...form.data, ...patch };
  form.dispatchEvent(
    new CustomEvent("value-changed", { detail: { value: data } }),
  );
}

/** The editor's identity row picker (ha-generic-picker surface). */
interface IdentityPicker extends HTMLElement {
  label?: string;
  value?: string;
  getItems?: () => Array<{
    id: string;
    primary: string;
    secondary?: string;
    image?: string;
    units?: number;
  }>;
}

function identityPicker(el: JoltClusterCardEditor): IdentityPicker {
  return el.shadowRoot!.querySelector(
    "ha-generic-picker",
  ) as unknown as IdentityPicker;
}

async function renderEditor(
  hass: MockHass = makeClusterHass({ interconnect: true }),
): Promise<JoltClusterCardEditor> {
  const el = document.createElement(
    "jolt-cluster-card-editor",
  ) as JoltClusterCardEditor;
  el.hass = hass;
  el.setConfig({
    type: "custom:jolt-cluster-card",
    cluster: CLUSTER_DEVICE_ID,
  });
  document.body.appendChild(el);
  await el.updateComplete;
  await el.updateComplete;
  await settle();
  await el.updateComplete;
  return el;
}

/**
 * The registry fetch resolves a few microtasks past the second
 * `updateComplete`; one macrotask drains it, the final `updateComplete`
 * picks up the re-render (b11).
 */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

beforeEach(() => {
  document.body.innerHTML = "";
});

describe("jolt-cluster-card-editor", () => {
  it("renders the native ha-form with hass wired", async () => {
    const hass = makeClusterHass({ interconnect: true });
    const el = await renderEditor(hass);
    const form = getForm(el);
    expect(form).not.toBeNull();
    expect(form.hass).toBe(hass);
    expect(form.schema?.length).toBeGreaterThan(0);
  });

  it("cluster picker lists CLUSTER devices only (tower-stacked image rows)", async () => {
    const el = await renderEditor();
    const picker = identityPicker(el);
    expect(picker.label).toBe("Cluster device");
    // The card's own detection (`clusterDevices` → cluster-<uuid> suffixes):
    // the cluster device alone — members/standalones never appear — as a
    // tower-stacked row, one unit per member.
    const items = picker.getItems!();
    expect(items.map((item) => item.id)).toEqual([CLUSTER_DEVICE_ID]);
    expect(items[0]!.units).toBe(3);
    expect(items[0]!.image).toMatch(/^data:image/);
    // The form schema carries no cluster row.
    expect(schemaEntry(el, "cluster")).toBeUndefined();
  });

  it("picker stays fed without callWS (via-link); empty registries list nothing", async () => {
    const hass = makeClusterHass({ interconnect: true });
    const naked: HassLike = { ...hass };
    delete naked.callWS; // no registry round trip ⇒ display entities only
    const el = document.createElement(
      "jolt-cluster-card-editor",
    ) as JoltClusterCardEditor;
    el.hass = naked;
    el.setConfig({ type: "custom:jolt-cluster-card", cluster: CLUSTER_DEVICE_ID });
    document.body.appendChild(el);
    await el.updateComplete;
    await el.updateComplete;
    // The via-link fallback in `clusterDevices` resolves the cluster from
    // the display-shape path alone — the list survives registry-less hosts.
    expect(
      identityPicker(el).getItems!().map((item) => item.id),
    ).toEqual([CLUSTER_DEVICE_ID]);
    // No devices at all ⇒ an empty list, the picker stays renderable.
    const empty: HassLike = { ...naked, entities: {}, devices: {} };
    const bare = document.createElement(
      "jolt-cluster-card-editor",
    ) as JoltClusterCardEditor;
    bare.hass = empty;
    bare.setConfig({ type: "custom:jolt-cluster-card" });
    document.body.appendChild(bare);
    await bare.updateComplete;
    await bare.updateComplete;
    expect(identityPicker(bare).getItems!()).toEqual([]);
  });

  it("the picker value binds config.cluster; picks dispatch wrapped", async () => {
    const el = await renderEditor();
    const picker = identityPicker(el);
    expect(picker.value).toBe(CLUSTER_DEVICE_ID);
    const seen: Array<{ config?: { cluster?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { cluster?: string } }>).detail,
      ),
    );
    picker.dispatchEvent(
      new CustomEvent("value-changed", {
        detail: { value: CLUSTER_DEVICE_ID },
      }),
    );
    expect(seen).toHaveLength(1);
    expect(seen[0]?.config?.cluster).toBe(CLUSTER_DEVICE_ID);
    // Form edits carry no cluster key — the picker's value survives.
    changeForm(el, { stats: "bars" });
    const last = seen[seen.length - 1] as { config?: { cluster?: string } };
    expect(last.config?.cluster).toBe(CLUSTER_DEVICE_ID);
  });

  it("a clear pick empties the cluster binding", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { cluster?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { cluster?: string } }>).detail,
      ),
    );
    identityPicker(el).dispatchEvent(
      new CustomEvent("value-changed", { detail: {} }),
    );
    expect(seen).toHaveLength(1);
    expect(seen[0]?.config?.cluster).toBe("");
  });

  it("clearing the picker clears the cluster", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { cluster?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (event as CustomEvent<{ config?: { cluster?: string } }>).detail,
      ),
    );
    identityPicker(el).dispatchEvent(
      new CustomEvent("value-changed", { detail: { value: "" } }),
    );
    expect(seen).toHaveLength(1);
    expect(seen[0]?.config?.cluster).toBe("");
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

  it("r9: hero style is the full parity ladder; no variant field remains", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { stats?: string; variant?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{ config?: { stats?: string; variant?: unknown } }>
        ).detail,
      ),
    );
    const stats = schemaEntry(el, "stats");
    const options = stats!.selector!.select!.options as Array<{
      value: string;
    }>;
    // PARITY: the full device-editor ladder — circles renders as bars
    // card-side, the editor no longer special-cases it away.
    expect(options.map((option) => option.value)).toEqual([
      "none",
      "bars",
      "circles",
      "chips",
    ]);
    expect(schemaEntry(el, "variant")).toBeUndefined();
    // legacy density maps on load; the write strips the key
    el.setConfig({ type: "custom:jolt-cluster-card", variant: "chip" } as never);
    await el.updateComplete;
    expect(getForm(el).data?.stats).toBe("chips");
    changeForm(el, { stats: "bars" });
    expect(seen.at(-1)?.config?.stats).toBe("bars");
    expect("variant" in (seen.at(-1)?.config ?? {})).toBe(false);
  });

  // Center→left must not resurrect a stale header via the
  // {...old,...patch} merge — mirrors the device editor's
  // delete-on-left guard (editor.ts, `_onFormValueChanged`).
  it("r9 CR: header center→left round-trips; the stale key is stripped", async () => {
    const el = await renderEditor();
    el.setConfig({ type: "custom:jolt-cluster-card", header: "center" } as never);
    await el.updateComplete;
    expect(getForm(el).data?.header).toBe("center");
    const seen: Array<{ config?: { header?: string } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { header?: string } }>).detail),
    );
    changeForm(el, { header: "center" });
    expect(seen.at(-1)?.config?.header).toBe("center");
    // back to left: the YAML center is stripped, not resurrected
    changeForm(el, { header: "left" });
    const last = seen.at(-1)?.config ?? {};
    expect("header" in last).toBe(false);
    // and the editor's own config carries no residue for the next round
    expect(
      "header" in (el.config as unknown as Record<string, unknown>),
    ).toBe(false);
  });

  it("panels load from the legacy map and write the canonical sections list", async () => {
    // legacy panels map on load…
    {
      const el = await renderEditor();
      el.setConfig({
        type: "custom:jolt-cluster-card",
        cluster: CLUSTER_DEVICE_ID,
        panels: { members: false },
      } as never);
      await el.updateComplete;
      // …members hidden, the rest selected in canonical order
      // temperature/fan/inference/diagnostics are canonical panels
      expect(getForm(el).data?.sections).toEqual([
        "power",
        "clocks",
        "temperature",
        "fan",
        "inference",
        "diagnostics",
      ]);
    }
    // …and the write is the canonical list, legacy key dropped
    const el = await renderEditor();
    const seen: Array<{ config?: { sections?: string[]; panels?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{
            config?: { sections?: string[]; panels?: unknown };
          }>
        ).detail,
      ),
    );
    changeForm(el, { sections: ["members", "power"] });
    const last = seen[seen.length - 1];
    expect(last.config?.sections).toEqual(["members", "power"]);
    expect("panels" in (last.config ?? {})).toBe(false);
  });

  it("gauges selection is order-bearing on write", async () => {
    const el = await renderEditor();
    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    changeForm(el, { gauges: ["power", "cpu"] });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["power", "cpu"]);
    // unknown keys prune, known keys keep SELECTION order
    changeForm(el, { gauges: ["gpu", "power", "nope"] });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["gpu", "power"]);
  });

  it("r19: an array gauges config keeps its order through unrelated edits", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-cluster-card",
      cluster: CLUSTER_DEVICE_ID,
      gauges: ["power", "cpu"],
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.gauges).toEqual(["power", "cpu"]);
    const seen: Array<{ config?: { gauges?: unknown } }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push((event as CustomEvent<{ config?: { gauges?: unknown } }>).detail),
    );
    // unrelated edit: order survives verbatim
    changeForm(el, { name: "renamed" });
    expect(seen[seen.length - 1].config?.gauges).toEqual(["power", "cpu"]);
  });

  it("setConfig merges defaults", async () => {
    const el = await renderEditor();
    el.setConfig({ type: "custom:jolt-cluster-card", accent: "#ff0000" });
    expect(el.config.accent).toBe("#ff0000");
    expect(el.config.type).toBe("custom:jolt-cluster-card");
    expect(el.config.compact).toBeUndefined();
  });

  it("legacy gauges map loads default five minus hidden; extras stay opt-in", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-cluster-card",
      cluster: CLUSTER_DEVICE_ID,
      gauges: { cpu: false },
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.gauges).toEqual([
      "gpu",
      "memory",
      "power",
      "fan",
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

// The plain (non-cluster) host fixture — picker scope: the registry-derived
// option list carries the CLUSTER alone; standalone Jetsons (same
// integration) and foreign devices never appear.
it("cluster picker excludes standalone and foreign devices", async () => {
  const hass = makeClusterHass({ interconnect: true });
  const devices = hass.devices as Record<string, HaDevice>;
  const entities = hass.entities as Record<string, HaEntityRegistryEntry>;
  devices[DEVICE_ID] = { id: DEVICE_ID, name: "Jetson Orin NX 16GB" };
  entities["sensor.jetson_orin_nx_16gb_cpu_utilization"] = {
    entity_id: "sensor.jetson_orin_nx_16gb_cpu_utilization",
    platform: "jolt",
    device_id: DEVICE_ID,
  };
  const el = await renderEditor(hass as MockHass);
  const values = identityPicker(el)
    .getItems!()
    .map((item) => item.id);
  expect(values).toEqual([CLUSTER_DEVICE_ID]);
  expect(values).not.toContain(DEVICE_ID);
});

describe("T44 cluster editor gauge keys", () => {
  it("exposes temperature and phase gauges with labels and canonical round-trip", async () => {
    const el = await renderEditor();
    const gauges = schemaEntry(el, "gauges")!;
    const options = (
      gauges.selector!.select!.options as Array<{
        value: string;
        label: string;
      }>
    ).map((option) => [option.value, option.label]);
    expect(options).toEqual([
      ["cpu", "CPU"],
      ["gpu", "GPU"],
      ["memory", "Memory"],
      ["power", "Power"],
      ["fan", "Fan"],
      ["gpu_temp", "GPU temperature"],
      ["cpu_temp", "CPU temperature"],
      ["prefill", "Prefill tok/s"],
      ["decode", "Decode tok/s"],
    ]);

    el.setConfig({
      type: "custom:jolt-cluster-card",
      cluster: CLUSTER_DEVICE_ID,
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
      type: "custom:jolt-cluster-card",
      cluster: CLUSTER_DEVICE_ID,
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
});

describe("T39 cluster editor section keys", () => {
  const CANONICAL_SECTIONS = [
    "members",
    "power",
    "clocks",
    "temperature",
    "fan",
    "inference",
    "diagnostics",
  ];

  it("exposes temperature and fan section options and loads the seven-key canonical default", async () => {
    const el = await renderEditor();
    const sections = schemaEntry(el, "sections")!;
    const options = (
      sections.selector!.select!.options as Array<{
        value: string;
        label: string;
      }>
    ).map((option) => [option.value, option.label]);
    expect(options).toEqual([
      ["members", "Members"],
      ["power", "Power"],
      ["clocks", "CPU & GPU clocks"],
      ["temperature", "Temperature"],
      ["fan", "Fan & Cooling"],
      ["inference", "Inference"],
      ["diagnostics", "Diagnostics"],
    ]);
    expect(getForm(el).data?.sections).toEqual(CANONICAL_SECTIONS);
  });

  it("writes the canonical seven-key sections array and drops legacy panels", async () => {
    const el = await renderEditor();
    const seen: Array<{
      config?: { sections?: string[]; panels?: unknown };
    }> = [];
    el.addEventListener("config-changed", (event) =>
      seen.push(
        (
          event as CustomEvent<{
            config?: { sections?: string[]; panels?: unknown };
          }>
        ).detail,
      ),
    );
    changeForm(el, {
      sections: [...CANONICAL_SECTIONS, "nope"],
    });
    const last = seen[seen.length - 1];
    expect(last.config?.sections).toEqual(CANONICAL_SECTIONS);
    expect("panels" in (last.config ?? {})).toBe(false);
  });

  it("legacy panels map hides temperature/fan on load", async () => {
    const el = await renderEditor();
    el.setConfig({
      type: "custom:jolt-cluster-card",
      cluster: CLUSTER_DEVICE_ID,
      panels: { temperature: false, fan: false },
    } as never);
    await el.updateComplete;
    expect(getForm(el).data?.sections).toEqual([
      "members",
      "power",
      "clocks",
      "inference",
      "diagnostics",
    ]);
  });
});
