/**
 * Resolver tests: suffix mapping, service parsing, missing-entity collapse.
 */

import { describe, expect, it } from "vitest";
import {
  CLUSTER_DEVICE_ID,
  CLUSTER_UUID,
  DEVICE_ID,
  TWIN_DEVICE_IDS,
  makeClusterHass,
  makeHass,
  makeTwinHass,
  type MockHass,
} from "./mock-hass";
import { deviceImage } from "../device-images";
import {
  chartCandidates,
  clusterDevices,
  clusterSuffix,
  inferencePhaseTotal,
  loadEntityRegistry,
  parseInferenceModelsSuffix,
  parseInferencePhaseSuffix,
  parseInferenceReachabilitySuffix,
  resolveCluster,
  resolveDevice,
  roleSuffix,
} from "../ha-data";
import type { HaDevice, HaEntityRegistryEntry } from "../types";

describe("resolveDevice", () => {
  it("maps canonical entity suffixes to card roles", () => {
    const hass = makeHass({ fan: true });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry);
    expect(resolved).not.toBeNull();
    expect(resolved!.cpu?.entity_id).toBe("sensor.jetson_orin_nx_16gb_cpu_utilization");
    expect(resolved!.gpu?.entity_id).toBe("sensor.jetson_orin_nx_16gb_gpu_utilization");
    expect(resolved!.memory?.entity_id).toBe("sensor.jetson_orin_nx_16gb_memory_used");
    expect(resolved!.power?.entity_id).toBe("sensor.jetson_orin_nx_16gb_power_total");
    expect(resolved!.powerMode?.entity_id).toBe("select.jetson_orin_nx_16gb_power_mode");
    expect(resolved!.dropCache?.entity_id).toBe("button.jetson_orin_nx_16gb_drop_cache");
    expect(resolved!.restart?.entity_id).toBe("button.jetson_orin_nx_16gb_restart");
    expect(resolved!.fan?.entity_id).toBe("fan.jetson_orin_nx_16gb_fan");
    expect(resolved!.online).toBe(true);
  });

  it("collectes the round-3 section roles: zones, rails, board, switch, governor", () => {
    const hass = makeHass({ fan: true });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    // Every temperature zone, entity_id order (the section renders one row
    // per entity — never a hardcoded zone list).
    expect(resolved.temperatures.map((e) => e.entity_id)).toEqual([
      "sensor.jetson_orin_nx_16gb_temperature_composite",
      "sensor.jetson_orin_nx_16gb_temperature_cpu",
      "sensor.jetson_orin_nx_16gb_temperature_gpu",
      "sensor.jetson_orin_nx_16gb_temperature_tj",
    ]);
    // the tj zone is pinned for the round-6 chart default
    expect(resolved.temperatureTj?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_tj",
    );
    // Power rails: `power_*` minus the `power_total` hero stat.
    expect(resolved.powerRails.map((e) => e.entity_id)).toEqual([
      "sensor.jetson_orin_nx_16gb_power_vdd_cpu_soc_mss",
      "sensor.jetson_orin_nx_16gb_power_vdd_gpu",
      "sensor.jetson_orin_nx_16gb_power_vin_sys_5v0",
    ]);
    expect(resolved.cpuGovernor?.state).toBe("schedutil");
    expect(resolved.cpuGovernor?.attributes["frequencies"]).toEqual({
      0: 2601000,
      1: 2601000,
      2: 2601000,
      3: 2601000,
    });
    expect(resolved.gpuFrequency?.state).toBe("1575");
    expect(resolved.jetsonClocksSwitch?.entity_id).toBe(
      "switch.jetson_orin_nx_16gb_jetson_clocks_switch",
    );
    // The mirror sensors are gone — single
    // source per datum (jc ⇒ switch, mode ⇒ select, preset ⇒ fan attr);
    // the resolver no longer binds jetson_clocks / fan_profile paths
    expect(
      Object.keys(hass.states).some((id) => id.endsWith("_jetson_clocks")),
    ).toBe(false);
    expect(
      Object.keys(hass.states).some((id) => id.endsWith("_fan_profile")),
    ).toBe(false);
    expect(
      Object.keys(hass.states).some((id) => id.endsWith("_nvpmodel")),
    ).toBe(false);
    expect(resolved.hostname?.state).toBe("jetsonnx");
    expect(resolved.ip?.state).toBe("192.168.0.11");
    expect(resolved.system?.state).toBe("Linux");
    expect(resolved.jetpack?.state).toBe("6.2");
    expect(resolved.l4t?.state).toBe("36.4.3");
    // the tj zone doubles as the temperature chart default
    expect(resolved.temperatureTj?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_tj",
    );
    expect(resolved.temperatures.length).toBe(4);
    // Uptime travels as seconds (device_class duration) — the header
    // formatter's contract.
    expect(resolved.uptime?.state).toBe("599400");
  });

  it("missing entities collapse to undefined (never throw)", () => {
    const hass = makeHass({
      omit: [
        "sensor.jetson_orin_nx_16gb_power_total",
        "sensor.jetson_orin_nx_16gb_temperature_cpu",
        "button.jetson_orin_nx_16gb_drop_cache",
      ],
    });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry);
    expect(resolved).not.toBeNull();
    expect(resolved!.power).toBeUndefined();
    expect(resolved!.temperatures).toHaveLength(3); // the other zones stand
    expect(resolved!.dropCache).toBeUndefined();
    expect(resolved!.cpu).toBeDefined();
  });

  it("disabled entities (registry entry, no state) collapse", () => {
    const hass = makeHass({ omit: ["select.jetson_orin_nx_16gb_power_mode"] });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry);
    expect(resolved!.powerMode).toBeUndefined();
    expect(resolved!.jetsonClocksSwitch).toBeDefined();
  });

  it("offline flips availability", () => {
    const hass = makeHass({ connectivity: "off" });
    expect(resolveDevice(hass, DEVICE_ID, hass.registry)!.online).toBe(false);
  });

  it("unknown device id returns null", () => {
    const hass = makeHass();
    expect(resolveDevice(hass, "nope", hass.registry)).toBeNull();
  });

  it("unavailable agent_connected maps to unknown availability", () => {
    const hass = makeHass({ connectivity: "unavailable" });
    expect(resolveDevice(hass, DEVICE_ID, hass.registry)!.online).toBeNull();
  });
});

describe("r11 inference side-channels (legacy / degrade coverage)", () => {
  it.each([
    // ported form
    ["llm_ollama_11434", { kind: "ollama", port: 11434 }],
    // the CR's digit/underscore kind: the LAST digit-run is the port
    ["llm_a_1_2", { kind: "a_1", port: 2 }],
    // legacy port-less deployment shape (the live stack's `llm_litellm`)
    ["llm_litellm", { kind: "litellm" }],
  ])("reachability suffix %s parses", (suffix, expected) => {
    expect(parseInferenceReachabilitySuffix(suffix)).toEqual(expected);
  });
  it.each([
    ["agent_connected", null],
    ["gpu_not_detected", null],
    ["cpu_utilization", null],
    ["", null],
  ])("non-role binary suffix %s → null", (suffix, expected) => {
    expect(parseInferenceReachabilitySuffix(suffix)).toEqual(expected);
  });

  it.each([
    ["llm_ollama_11434_models", { kind: "ollama", port: 11434 }],
    ["llm_a_1_2_models", { kind: "a_1", port: 2 }],
    ["llm_litellm_models", { kind: "litellm" }], // legacy port-less
  ])("model-count suffix %s parses", (suffix, expected) => {
    expect(parseInferenceModelsSuffix(suffix)).toEqual(expected);
  });
  it.each([
    ["llm_ollama_11434_tokens_per_second", null], // the tps tail is not a count
    ["agent_connected", null],
    ["", null],
  ])("non-count sensor suffix %s → null", (suffix, expected) => {
    expect(parseInferenceModelsSuffix(suffix)).toEqual(expected);
  });

  it("attaches port-less binaries by kind; counts degrade to the attrs", () => {
    const hass = makeHass({ inference: "legacy" });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    const byKind = new Map(
      resolved.inferenceServers.map((server) => [server.kind, server]),
    );
    // the port-less binary is the reachability truth — attached by kind
    const ollama = byKind.get("ollama")!;
    expect(ollama.reachability?.state).toBe("on");
    expect(ollama.reachability?.attributes["auth_required"]).toBe(false);
    expect(ollama.modelsCount).toBeUndefined(); // no count sensors here
    const vllm = byKind.get("vllm")!;
    expect(vllm.reachability?.attributes["auth_required"]).toBe(true);
    // the server with no binary at all degrades to undefined
    expect(byKind.get("sglang")!.reachability).toBeUndefined();
  });
});

describe("roleSuffix (unique_id resolution)", () => {
  it("extracts the role suffix after the agent device id", () => {
    expect(roleSuffix("dev-1-cpu_utilization")).toBe("cpu_utilization");
    expect(roleSuffix("1426025000001-agent_connected")).toBe(
      "agent_connected",
    );
    expect(roleSuffix("dev-1-board_hostname")).toBe("board_hostname");
  });

  it("anchors through hyphenated agent ids (uuid4)", () => {
    // A uuid4 device id: no hex chunk can spell a role word, so the first
    // role-anchored hyphen is the real suffix boundary.
    expect(
      roleSuffix("123e4567-e89b-42d3-a456-426614174000-temperature_cpu"),
    ).toBe("temperature_cpu");
    expect(
      roleSuffix("123e4567-e89b-42d3-a456-426614174000-power_vdd_gpu"),
    ).toBe("power_vdd_gpu");
  });

  it("returns null for undefined / roleless ids", () => {
    expect(roleSuffix(undefined)).toBeNull();
    expect(roleSuffix("")).toBeNull();
    expect(roleSuffix("nohyphenhere")).toBeNull();
    // Non-role integration entities carry no role pattern → the resolver
    // skips them (as their entity_id tails never matched a role before).
    expect(roleSuffix("dev-1-cpu_core_0_utilization")).toBeNull();
    // The llm family is a role start — the legacy loaded-model
    // suffix resolves (the tps pattern is the section's row source)
    expect(roleSuffix("dev-1-llm_ollama_11434_loaded_model")).toBe(
      "llm_ollama_11434_loaded_model",
    );
  });
});

describe("duplicate-name hosts (registry dedup)", () => {
  it("binds every role on BOTH same-name hosts", () => {
    const hass = makeTwinHass();
    const first = resolveDevice(hass, TWIN_DEVICE_IDS[0], hass.registry);
    const second = resolveDevice(hass, TWIN_DEVICE_IDS[1], hass.registry);
    expect(first).not.toBeNull();
    expect(second).not.toBeNull();

    // Fixture sanity: HA dedup suffixes the second host's entity_ids …
    expect(second!.cpu?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_cpu_utilization_2",
    );
    expect(first!.cpu?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_cpu_utilization",
    );
    // … while the unique_ids stay per-device and collision-free.
    // Before the fix, every exact-match role on the `_2` host unbound.
    for (const resolved of [first!, second!]) {
      expect(resolved.cpu).toBeDefined();
      expect(resolved.gpu).toBeDefined();
      expect(resolved.memory).toBeDefined();
      expect(resolved.power).toBeDefined();
      expect(resolved.temperatures.length).toBeGreaterThan(0);
      // post-dedupe: the jcSENSOR is gone — the switch is the single source
      expect(resolved.jetsonClocksSwitch).toBeDefined();
      expect(resolved.powerRails.length).toBeGreaterThan(0);
      expect(resolved.uptime).toBeDefined();
      expect(resolved.powerMode).toBeDefined();
      expect(resolved.dropCache).toBeDefined();
      expect(resolved.restart).toBeDefined();
      expect(resolved.shutdown).toBeDefined();
      expect(resolved.agentConnected).toBeDefined();
      expect(resolved.online).toBe(true);
    }
  });
});

describe("health resolution", () => {
  it("maps the oc/codec families and the throttle binary", () => {
    const hass = makeHass({ health: true });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(resolved.throttleActive?.entity_id).toBe(
      "binary_sensor.jetson_orin_nx_16gb_throttle_active",
    );
    expect(resolved.ocCounters.map((oc) => oc.entity_id)).toEqual([
      "sensor.jetson_orin_nx_16gb_oc_oc1_events",
      "sensor.jetson_orin_nx_16gb_oc_oc3_events",
    ]);
    expect(resolved.codecUtilization.map((c) => c.entity_id)).toEqual([
      "sensor.jetson_orin_nx_16gb_codec_decoder_utilization",
      "sensor.jetson_orin_nx_16gb_codec_encoder_utilization",
    ]);
    expect(resolved.engines.map((e) => e.entity_id)).toEqual([
      "sensor.jetson_orin_nx_16gb_engine_ape_load",
      "sensor.jetson_orin_nx_16gb_engine_vic_load",
    ]);
  });

  it("omits the health fields entirely without the fixture", () => {
    const hass = makeHass();
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(resolved.throttleActive).toBeUndefined();
    expect(resolved.ocCounters).toEqual([]);
    expect(resolved.codecUtilization).toEqual([]);
    expect(resolved.engines).toEqual([]);
  });
});

describe("post-registration rename", () => {
  it("keeps binding when the device is renamed after registration", () => {
    const hass = makeHass({ fan: true });
    // Rename AFTER the entities registered: entity_ids keep the old slug,
    // unique_ids are immutable — roles must keep binding off the old slug.
    const devices = hass.devices as Record<string, HaDevice>;
    devices[DEVICE_ID]!.name = "Office Board";
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(resolved.cpu?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_cpu_utilization",
    );
    expect(resolved.gpu).toBeDefined();
    expect(resolved.powerMode).toBeDefined();
    expect(resolved.fan).toBeDefined();
    expect(resolved.agentConnected).toBeDefined();
    expect(resolved.online).toBe(true);
    expect(resolved.title).toBe("Office Board");
  });

});

describe("registry binding (b11 — the live-frontend fix)", () => {
  it("collects every DGX Spark native fan entity (no fan_speed sensor)", () => {
    const hass = makeHass({ sparkFans: true });
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(resolved.fanSpeed).toBeUndefined();
    expect(resolved.fans.map((fan) => fan.entity_id)).toEqual([
      "fan.jetson_orin_nx_16gb_fan_1",
      "fan.jetson_orin_nx_16gb_fan_2",
    ]);
    expect(resolved.fan?.entity_id).toBe("fan.jetson_orin_nx_16gb_fan_1");
    expect(resolved.fan?.attributes["percentage"]).toBe(54);
    expect(resolved.fan?.attributes["rpm"]).toBe(2784);
  });

  it("binds roles from the WS registry while hass.entities are display entries", async () => {
    const hass = makeHass();
    // Fixture sanity: `entities` mirrors the frontend's
    // EntityRegistryDisplayEntry — NO unique_id (the old implementation
    // read it from there and bound nothing on a live frontend).
    const entities = hass.entities as Record<string, HaEntityRegistryEntry>;
    expect(
      entities["sensor.jetson_orin_nx_16gb_cpu_utilization"]!.unique_id,
    ).toBeUndefined();
    // Resolution consumes the registry the card fetches once per connection.
    const registry = await loadEntityRegistry(hass);
    expect(registry).not.toBeNull();
    const resolved = resolveDevice(hass, DEVICE_ID, registry ?? undefined)!;
    expect(resolved.cpu?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_cpu_utilization",
    );
    expect(resolved.agentConnected).toBeDefined();
    expect(resolved.online).toBe(true);
  });

  it("callWS serves per-device unique_ids through the deduped entity_ids", async () => {
    const registry = await loadEntityRegistry(makeTwinHass());
    const cpu = (registry ?? []).find(
      (entry) =>
        entry.entity_id === "sensor.jetson_orin_nx_16gb_cpu_utilization_2",
    );
    expect(cpu?.unique_id).toBe("twin-2-cpu_utilization");
  });

  it("falls back to hass.entities when the hass surface has no callWS", async () => {
    const hass = makeHass();
    (hass as { callWS?: unknown }).callWS = undefined;
    expect(await loadEntityRegistry(hass)).toBeNull();
    // Pre-b11 hosts expose registry-shaped entries on hass.entities; the
    // resolver consumes their unique_id unchanged.
    const entities = hass.entities as Record<string, HaEntityRegistryEntry>;
    entities["sensor.jetson_orin_nx_16gb_cpu_utilization"]!.unique_id =
      "dev-1-cpu_utilization";
    expect(resolveDevice(hass, DEVICE_ID)!.cpu).toBeDefined();
  });

  it("a failing callWS degrades to the fallback (null, never throws)", async () => {
    const hass = makeHass();
    hass.callWS = async () => {
      throw new Error("ws down");
    };
    await expect(loadEntityRegistry(hass)).resolves.toBeNull();
  });
});

describe("clusterSuffix", () => {
  it("extracts the role suffix from a cluster unique id", () => {
    // cluster-<uuid36>-<suffix>: uuid is 8-4-4-4-12 = 36 chars.
    const uuid = "123e4567-e89b-42d3-a456-426614174000";
    expect(clusterSuffix(`cluster-${uuid}-cpu_utilization`)).toBe(
      "cpu_utilization",
    );
    expect(clusterSuffix(`cluster-${uuid}-degraded`)).toBe("degraded");
  });

  it("rejects non-cluster / malformed unique ids", () => {
    expect(clusterSuffix(`${DEVICE_ID}-cpu_utilization`)).toBeNull();
    expect(clusterSuffix(undefined)).toBeNull();
    expect(clusterSuffix("cluster-tooshort-x")).toBeNull();
    // Wrong separator at the uuid boundary.
    expect(clusterSuffix("cluster-123e4567-e89b-42d3-a456-42661417400Xcpu")).toBeNull();
  });
});

describe("resolveCluster", () => {
  it("maps aggregate suffixes + resolves members via via_device", () => {
    const hass = makeClusterHass();
    const resolved = resolveCluster(hass, CLUSTER_DEVICE_ID, hass.registry);
    expect(resolved).not.toBeNull();
    expect(resolved!.title).toBe("DGX Spark Cluster (3 members)");
    expect(resolved!.cpu?.entity_id).toBe(
      "sensor.dgx_spark_cluster_3_members_cpu_utilization",
    );
    expect(resolved!.gpu?.state).toBe("55");
    expect(resolved!.memory?.attributes["total_gib"]).toBe(128);
    expect(resolved!.power?.entity_id).toBe(
      "sensor.dgx_spark_cluster_3_members_total_power",
    );
    expect(resolved!.gpuPower?.state).toBe("110");
    expect(resolved!.membersOnline?.state).toBe("3/3");
    expect(resolved!.degraded?.state).toBe("off");
    // Members sorted by title, each anchored on its agent_connected.
    expect(resolved!.members.map((m) => m.title)).toEqual([
      "DGX Spark Alpha",
      "DGX Spark Beta",
      "DGX Spark Gamma",
    ]);
    expect(resolved!.members.every((m) => m.online === true)).toBe(true);
    expect(resolved!.members[0]?.moreInfoEntity).toBe(
      "binary_sensor.dgx_spark_alpha_agent_connected",
    );
  });

  it("flips members offline + degraded, keeps the offline attr truth", () => {
    const hass = makeClusterHass({ offline: 1 });
    const resolved = resolveCluster(hass, CLUSTER_DEVICE_ID, hass.registry)!;
    expect(resolved.degraded?.state).toBe("on");
    expect(resolved.membersOnline?.state).toBe("2/3");
    expect(resolved.membersOnline?.attributes["offline"]).toEqual([
      "DGX Spark Gamma",
    ]);
    const gamma = resolved.members.find((m) => m.title === "DGX Spark Gamma")!;
    expect(gamma.online).toBe(false);
    expect(resolved.members.filter((m) => m.online !== false)).toHaveLength(2);
  });

  it("interconnect is Ⓓ — absent unless the entity exists", () => {
    const plain = makeClusterHass();
    expect(
      resolveCluster(plain, CLUSTER_DEVICE_ID, plain.registry)!
        .interconnect,
    ).toBeUndefined();
    const withIt = makeClusterHass({ interconnect: true });
    expect(
      resolveCluster(withIt, CLUSTER_DEVICE_ID, withIt.registry)!
        .interconnect?.state,
    ).toBe("3/3 QSFP up");
  });

  it("unknown cluster id returns null", () => {
    const hass = makeClusterHass();
    expect(resolveCluster(hass, "nope", hass.registry)).toBeNull();
  });

  it("clusterDevices lists only devices with cluster entities", () => {
    const hass = makeClusterHass();
    const devices = clusterDevices(hass, hass.registry);
    expect(devices.map((d) => d.id)).toEqual([CLUSTER_DEVICE_ID]);
  });
});

describe("deviceImage fallback", () => {
  it("every catalogued family renders; unknown models degrade to null", () => {
    expect(deviceImage("Jetson Orin Nano 8GB")).not.toBeNull();
    expect(deviceImage("Jetson AGX Orin 64GB")).not.toBeNull();
    expect(deviceImage("Jetson AGX Thor")).not.toBeNull();
    expect(deviceImage("DGX Spark")).not.toBeNull();
    // Orin NX ships no render yet — the caller shows the generic glyph.
    expect(deviceImage("Jetson Orin NX 16GB")).toBeNull();
    expect(deviceImage("mystery board")).toBeNull();
  });
});

describe("chartCandidates (round-7 CR: per-branch table)", () => {
  /** Minimal hass: registry-shaped display entries + attribute states. */
  const fixture = () => {
    const dev = (id: string, device_id: string): HaEntityRegistryEntry => ({
      entity_id: id,
      device_id,
    });
    const state = (attrs: Record<string, unknown>) => ({
      entity_id: "x",
      state: "1",
      attributes: attrs,
    });
    const D = "dev-1";
    const entities = [
      dev("sensor.a_temp_dc", D),
      dev("sensor.b_temp_unit_c", D),
      dev("sensor.c_temp_unit_f", D),
      dev("sensor.d_power_dc_odd_unit", D),
      dev("sensor.e_unit_w_lower", D),
      dev("sensor.f_unit_kw_upper", D),
      dev("sensor.g_unit_mw_mixed", D),
      dev("sensor.h_freq_dc", D),
      dev("sensor.i_unit_mhz_mixed", D),
      dev("sensor.j Volt_dc", D),
      dev("sensor.j_volt_dc", D),
      dev("sensor.k_unit_mv_lower", D),
      dev("sensor.l_energy_dc_no_unit", D),
      dev("sensor.m_plain", D),
      dev("fan.n_fan0", D),
      dev("sensor.o_rpm", D),
      dev("sensor.p_percent", D),
      dev("sensor.q_engine_vic_load", D),
      dev("sensor.r_engine_ape_load", D),
      dev("sensor.s_codec_encoder_utilization", D),
      dev("sensor.t_engine_wrong_unit_load", D),
      dev("sensor.u_codec_no_unit_utilization", D),
      dev("sensor.v_llm_ollama_11434_tokens_per_second", D),
      dev("sensor.w_llm_vllm_8000_prefill_tokens_per_second", D),
      dev("sensor.x_llm_vllm_8000_decode_tokens_per_second", D),
      dev("sensor.y_llm_ollama_11434_tokens_total", D),
      dev("sensor.z_llm_bad_unit_tokens_per_second", D),
      // a second device — never leaks into dev-1's lists
      dev("sensor.z_foreign_temp", "dev-2"),
      dev("fan.z_foreign_fan", "dev-2"),
      dev("sensor.z_foreign_engine_load", "dev-2"),
      dev("sensor.z_foreign_llm_tokens_per_second", "dev-2"),
    ];
    const attr: Record<string, Record<string, unknown>> = {
      "sensor.a_temp_dc": { device_class: "temperature" },
      "sensor.b_temp_unit_c": { unit_of_measurement: "°C" },
      "sensor.c_temp_unit_f": { unit_of_measurement: "°F" },
      // device_class wins: included despite a unit no regex matches
      "sensor.d_power_dc_odd_unit": { device_class: "power", unit_of_measurement: "foo" },
      // unit families, case-insensitive across the board
      "sensor.e_unit_w_lower": { unit_of_measurement: "w" },
      "sensor.f_unit_kw_upper": { unit_of_measurement: "KW" },
      "sensor.g_unit_mw_mixed": { unit_of_measurement: "mW" },
      "sensor.h_freq_dc": { device_class: "frequency" },
      "sensor.i_unit_mhz_mixed": { unit_of_measurement: "Hz" },
      "sensor.j_volt_dc": { device_class: "voltage" },
      "sensor.k_unit_mv_lower": { unit_of_measurement: "mV" },
      // energy class is NOT a clocks class; without a unit ⇒ excluded
      "sensor.l_energy_dc_no_unit": { device_class: "energy" },
      "sensor.m_plain": {},
      "fan.n_fan0": {},
      "sensor.o_rpm": { unit_of_measurement: "RPM" },
      "sensor.p_percent": { unit_of_measurement: "%" },
      "sensor.q_engine_vic_load": { unit_of_measurement: "%" },
      "sensor.r_engine_ape_load": { unit_of_measurement: "%" },
      "sensor.s_codec_encoder_utilization": { unit_of_measurement: "%" },
      // matches the engine name pattern but not the % unit ⇒ excluded
      "sensor.t_engine_wrong_unit_load": { unit_of_measurement: "pct" },
      "sensor.u_codec_no_unit_utilization": {},
      "sensor.v_llm_ollama_11434_tokens_per_second": {
        unit_of_measurement: "tok/s",
      },
      "sensor.w_llm_vllm_8000_prefill_tokens_per_second": {
        unit_of_measurement: "tok/s",
      },
      "sensor.x_llm_vllm_8000_decode_tokens_per_second": {
        unit_of_measurement: "tok/s",
      },
      // not a tok/s rate (lifetime total) ⇒ excluded
      "sensor.y_llm_ollama_11434_tokens_total": {
        unit_of_measurement: "tokens",
      },
      "sensor.z_llm_bad_unit_tokens_per_second": {
        unit_of_measurement: "tokens/s",
      },
      "sensor.z_foreign_temp": { device_class: "temperature" },
      "sensor.z_foreign_engine_load": { unit_of_measurement: "%" },
      "sensor.z_foreign_llm_tokens_per_second": {
        unit_of_measurement: "tok/s",
      },
    };
    const states: Record<string, { entity_id: string; state: string; attributes: Record<string, unknown> }> = {};
    for (const entry of entities) {
      states[entry.entity_id] = state(attr[entry.entity_id] ?? {});
    }
    const hass = {
      states,
      entities: Object.fromEntries(entities.map((e) => [e.entity_id, e])),
    };
    const foreign = {
      temp: "sensor.z_foreign_temp",
      fan: "fan.z_foreign_fan",
      engine: "sensor.z_foreign_engine_load",
      inference: "sensor.z_foreign_llm_tokens_per_second",
    } as const;
    return {
      hass: hass as unknown as Parameters<typeof chartCandidates>[0],
      foreign,
    };
  };

  it("temperature: device_class OR °C/°F unit, sensors only", () => {
    const { hass, foreign } = fixture();
    expect(chartCandidates(hass, "dev-1", "temperature")).toEqual([
      "sensor.a_temp_dc",
      "sensor.b_temp_unit_c",
      "sensor.c_temp_unit_f",
    ]);
    // the foreign device's temperature sensor is excluded
    expect(
      chartCandidates(hass, "dev-1", "temperature"),
    ).not.toContain(foreign.temp);
  });

  it("clocks: the three classes OR W/Hz/V families, case-insensitive; dc wins over exotic units", () => {
    const { hass } = fixture();
    expect(chartCandidates(hass, "dev-1", "clocks")).toEqual([
      // dc power with unit "foo" — the class branch carries it
      "sensor.d_power_dc_odd_unit",
      "sensor.e_unit_w_lower",
      "sensor.f_unit_kw_upper",
      "sensor.g_unit_mw_mixed",
      "sensor.h_freq_dc",
      "sensor.i_unit_mhz_mixed",
      "sensor.j_volt_dc",
      "sensor.k_unit_mv_lower",
    ]);
    // energy class without a matching unit ⇒ NOT a clocks candidate
    expect(chartCandidates(hass, "dev-1", "clocks")).not.toContain(
      "sensor.l_energy_dc_no_unit",
    );
  });

  it("power: device_class power OR W/kW/mW units only", () => {
    const { hass } = fixture();
    expect(chartCandidates(hass, "dev-1", "power")).toEqual([
      "sensor.d_power_dc_odd_unit",
      "sensor.e_unit_w_lower",
      "sensor.f_unit_kw_upper",
      "sensor.g_unit_mw_mixed",
    ]);
    // voltage/frequency sensors are not power candidates
    expect(chartCandidates(hass, "dev-1", "power")).not.toContain(
      "sensor.j_volt_dc",
    );
    expect(chartCandidates(hass, "dev-1", "power")).not.toContain(
      "sensor.h_freq_dc",
    );
  });

  it("engines: engine_*_load/codec_*_utilization entities with % unit only", () => {
    const { hass, foreign } = fixture();
    expect(chartCandidates(hass, "dev-1", "engines")).toEqual([
      "sensor.q_engine_vic_load",
      "sensor.r_engine_ape_load",
      "sensor.s_codec_encoder_utilization",
    ]);
    // name matches but unit isn't %, or no unit ⇒ excluded
    expect(chartCandidates(hass, "dev-1", "engines")).not.toContain(
      "sensor.t_engine_wrong_unit_load",
    );
    expect(chartCandidates(hass, "dev-1", "engines")).not.toContain(
      "sensor.u_codec_no_unit_utilization",
    );
    // plain % sensor is not an engine/codec entity
    expect(chartCandidates(hass, "dev-1", "engines")).not.toContain(
      "sensor.p_percent",
    );
    expect(chartCandidates(hass, "dev-1", "engines")).not.toContain(
      foreign.engine,
    );
  });

  it("inference: llm_*_tokens_per_second rate entities (phase rates included) with tok/s unit", () => {
    const { hass, foreign } = fixture();
    expect(chartCandidates(hass, "dev-1", "inference")).toEqual([
      "sensor.v_llm_ollama_11434_tokens_per_second",
      "sensor.w_llm_vllm_8000_prefill_tokens_per_second",
      "sensor.x_llm_vllm_8000_decode_tokens_per_second",
    ]);
    // lifetime totals and non-tok/s units are not rate candidates
    expect(chartCandidates(hass, "dev-1", "inference")).not.toContain(
      "sensor.y_llm_ollama_11434_tokens_total",
    );
    expect(chartCandidates(hass, "dev-1", "inference")).not.toContain(
      "sensor.z_llm_bad_unit_tokens_per_second",
    );
    expect(chartCandidates(hass, "dev-1", "inference")).not.toContain(
      foreign.inference,
    );
  });

  it("fan: the fan domain plus RPM/% sensors", () => {
    const { hass, foreign } = fixture();
    expect(chartCandidates(hass, "dev-1", "fan")).toEqual([
      "fan.n_fan0",
      "sensor.o_rpm",
      "sensor.p_percent",
      "sensor.q_engine_vic_load",
      "sensor.r_engine_ape_load",
      "sensor.s_codec_encoder_utilization",
    ]);
    expect(chartCandidates(hass, "dev-1", "fan")).not.toContain(
      foreign.fan,
    );
  });

  it("output is sorted; empty for unknown devices; plain sensors fit nothing", () => {
    const { hass } = fixture();
    const clocks = chartCandidates(hass, "dev-1", "clocks");
    expect([...clocks].sort((a, b) => a.localeCompare(b))).toEqual(clocks);
    for (const section of [
      "temperature",
      "clocks",
      "power",
      "engines",
      "fan",
      "inference",
      "costs",
    ] as const) {
      expect(chartCandidates(hass, "dev-404", section)).toEqual([]);
    }
    // m_plain carries no class/unit ⇒ fits no section
    for (const section of [
      "temperature",
      "clocks",
      "power",
      "engines",
      "fan",
      "inference",
    ] as const) {
      expect(chartCandidates(hass, "dev-1", section)).not.toContain(
        "sensor.m_plain",
      );
    }
  });
});

function addDeviceSensor(
  hass: MockHass,
  suffix: string,
  value: string,
  attributes: Record<string, unknown> = {},
  deviceId = DEVICE_ID,
): string {
  const entityId = `sensor.${deviceId.replace(/[^a-z0-9_]/gi, "_")}_${suffix}`;
  hass.states[entityId] = {
    entity_id: entityId,
    state: value,
    attributes,
  };
  (hass.entities as Record<string, HaEntityRegistryEntry>)[entityId] = {
    entity_id: entityId,
    platform: "jolt",
    device_id: deviceId,
  };
  hass.registry.push({
    entity_id: entityId,
    platform: "jolt",
    device_id: deviceId,
    unique_id: `${deviceId}-${suffix}`,
  });
  return entityId;
}

function addClusterSensor(
  hass: MockHass,
  suffix: string,
  value: string,
  attributes: Record<string, unknown> = {},
): string {
  const entityId = `sensor.cluster_${suffix}`;
  hass.states[entityId] = {
    entity_id: entityId,
    state: value,
    attributes,
  };
  (hass.entities as Record<string, HaEntityRegistryEntry>)[entityId] = {
    entity_id: entityId,
    platform: "jolt",
    device_id: CLUSTER_DEVICE_ID,
  };
  hass.registry.push({
    entity_id: entityId,
    platform: "jolt",
    device_id: CLUSTER_DEVICE_ID,
    unique_id: `cluster-${CLUSTER_UUID}-${suffix}`,
  });
  return entityId;
}

describe("T44 phase inference + temperature roles", () => {
  it.each([
    [
      "llm_ollama_11434_prefill_tokens_per_second",
      { kind: "ollama", port: 11434, phase: "prefill", metric: "tps" },
    ],
    [
      "llm_a_1_2_decode_tokens_per_second",
      { kind: "a_1", port: 2, phase: "decode", metric: "tps" },
    ],
    [
      "llm_vllm_8000_prefill_tokens_total",
      { kind: "vllm", port: 8000, phase: "prefill", metric: "total" },
    ],
    [
      "llm_vllm_8000_decode_tokens_total",
      { kind: "vllm", port: 8000, phase: "decode", metric: "total" },
    ],
  ])("phase suffix %s parses", (suffix, expected) => {
    expect(parseInferencePhaseSuffix(suffix)).toEqual(expected);
  });

  it.each([
    "llm_ollama_11434_tokens_per_second",
    "llm_ollama_11434_models",
    "llm_ollama_11434",
    "temperature_cpu",
    "",
  ])("non-phase suffix %s returns null", (suffix) => {
    expect(parseInferencePhaseSuffix(suffix)).toBeNull();
  });

  it("attaches phase entities to their server row regardless of registry order", () => {
    const hass = makeHass({ inference: true });
    addDeviceSensor(
      hass,
      "llm_ollama_11434_prefill_tokens_per_second",
      "7.5",
    );
    addDeviceSensor(hass, "llm_ollama_11434_decode_tokens_total", "1234");
    addDeviceSensor(hass, "llm_vllm_8000_decode_tokens_per_second", "2.5");
    hass.registry.reverse();
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(resolved.inferenceServers.map((s) => s.kind)).toEqual([
      "ollama",
      "vllm",
    ]);
    const ollama = resolved.inferenceServers.find((s) => s.kind === "ollama")!;
    expect(ollama.state.entity_id).toContain(
      "llm_ollama_11434_tokens_per_second",
    );
    expect(ollama.prefillTps?.state).toBe("7.5");
    // phase totals are not attached (the hero only consumes phase rates)
    expect(ollama.decodeTps).toBeUndefined();
    const vllm = resolved.inferenceServers.find((s) => s.kind === "vllm")!;
    expect(vllm.decodeTps?.state).toBe("2.5");
    expect(vllm.prefillTps).toBeUndefined();
  });

  it("phase totals prefer phase entities and fall back only when absent", () => {
    const hass = makeHass({ inference: true });
    // combined attrs are the legacy fallback only
    hass.states[
      "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second"
    ]!.attributes = {
      ...hass.states[
        "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second"
      ]!.attributes,
      prompt_tps: 50,
      completion_tps: 60,
    };
    hass.states[
      "sensor.jetson_orin_nx_16gb_llm_vllm_8000_tokens_per_second"
    ]!.attributes = { prompt_tps: 3.3, completion_tps: 4.4 };
    // combined sensors report a numeric state when available
    hass.states[
      "sensor.jetson_orin_nx_16gb_llm_vllm_8000_tokens_per_second"
    ]!.state = "4.4";
    addDeviceSensor(
      hass,
      "llm_ollama_11434_prefill_tokens_per_second",
      "7.5",
    );
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    // prefill: ollama phase entity 7.5 beats 50; vllm lacks phase ⇒ 3.3
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "prefill"),
    ).toBeCloseTo(10.8);
    // decode: ollama lacks phase ⇒ 60; vllm lacks phase ⇒ 4.4
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "decode"),
    ).toBeCloseTo(64.4);
  });

  it("unknown phase entities skip without legacy fallback; no finite ⇒ null", () => {
    const hass = makeHass({ inference: true });
    hass.states[
      "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second"
    ]!.attributes = {
      prompt_tps: 50,
      completion_tps: 60,
    };
    hass.states[
      "sensor.jetson_orin_nx_16gb_llm_vllm_8000_tokens_per_second"
    ]!.attributes = { prompt_tps: 3.3, completion_tps: 4.4 };
    addDeviceSensor(
      hass,
      "llm_ollama_11434_decode_tokens_per_second",
      "unknown",
    );
    addDeviceSensor(
      hass,
      "llm_vllm_8000_decode_tokens_per_second",
      "unavailable",
    );
    addDeviceSensor(hass, "llm_ollama_11434_prefill_tokens_per_second", "2.0");
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "decode"),
    ).toBeNull();
    // vllm's combined state is `unknown` in this fixture ⇒ its legacy
    // attrs are skipped; only ollama's phase entity contributes.
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "prefill"),
    ).toBeCloseTo(2);
  });

  it("legacy combined fallback requires an available combined entity", () => {
    const hass = makeHass({ inference: true });
    const ollama =
      hass.states[
        "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second"
      ]!;
    ollama.state = "unavailable";
    ollama.attributes = { prompt_tps: 50, completion_tps: 60 };
    const vllm =
      hass.states[
        "sensor.jetson_orin_nx_16gb_llm_vllm_8000_tokens_per_second"
      ]!;
    vllm.state = "unknown";
    vllm.attributes = { prompt_tps: 3.3, completion_tps: 4.4 };
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "prefill"),
    ).toBeNull();
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "decode"),
    ).toBeNull();

    // A numeric "0.0" combined state is available and contributes 0.
    ollama.state = "0.0";
    ollama.attributes = { prompt_tps: 0, completion_tps: 0 };
    const zeros = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(inferencePhaseTotal(zeros.inferenceServers, "prefill")).toBe(0);
    expect(inferencePhaseTotal(zeros.inferenceServers, "decode")).toBe(0);
  });

  it("skips negative phase readings", () => {
    const hass = makeHass({ inference: true });
    addDeviceSensor(hass, "llm_ollama_11434_prefill_tokens_per_second", "-3");
    addDeviceSensor(hass, "llm_vllm_8000_prefill_tokens_per_second", "5");
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "prefill"),
    ).toBe(5);

    const negatives = makeHass({ inference: true });
    addDeviceSensor(
      negatives,
      "llm_ollama_11434_decode_tokens_per_second",
      "-1.5",
    );
    addDeviceSensor(
      negatives,
      "llm_vllm_8000_decode_tokens_per_second",
      "-2",
    );
    const allNegative = resolveDevice(
      negatives,
      DEVICE_ID,
      negatives.registry,
    )!;
    expect(
      inferencePhaseTotal(allNegative.inferenceServers, "decode"),
    ).toBeNull();
  });

  it("returns null when the phase sum overflows", () => {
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
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(
      inferencePhaseTotal(resolved.inferenceServers, "prefill"),
    ).toBeNull();

    const single = makeHass({ inference: true });
    addDeviceSensor(
      single,
      "llm_ollama_11434_prefill_tokens_per_second",
      String(Number.MAX_VALUE),
    );
    const finite = resolveDevice(single, DEVICE_ID, single.registry)!;
    expect(
      inferencePhaseTotal(finite.inferenceServers, "prefill"),
    ).toBe(Number.MAX_VALUE);
  });

  it("binds GPU/CPU temperature roles with suffix preference and SoC fallback", () => {
    const base = makeHass();
    const primary = resolveDevice(base, DEVICE_ID, base.registry)!;
    expect(primary.gpuTemperature?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_gpu",
    );
    expect(primary.cpuTemperature?.entity_id).toBe(
      "sensor.jetson_orin_nx_16gb_temperature_cpu",
    );
    expect(primary.cpuTemperatureSource).toBe("cpu");

    const fallback = makeHass({
      omit: [
        "sensor.jetson_orin_nx_16gb_temperature_gpu",
        "sensor.jetson_orin_nx_16gb_temperature_cpu",
      ],
    });
    addDeviceSensor(fallback, "temperature_tgpu", "61.5");
    addDeviceSensor(fallback, "temperature_tsoc", "47.2");
    const soc = resolveDevice(fallback, DEVICE_ID, fallback.registry)!;
    expect(soc.gpuTemperature?.state).toBe("61.5");
    expect(soc.cpuTemperature?.state).toBe("47.2");
    expect(soc.cpuTemperatureSource).toBe("soc");

    const both = makeHass();
    addDeviceSensor(both, "temperature_tgpu", "61.5");
    addDeviceSensor(both, "temperature_tsoc", "47.2");
    const preferred = resolveDevice(both, DEVICE_ID, both.registry)!;
    expect(preferred.gpuTemperature?.state).toBe("42.5");
    expect(preferred.cpuTemperature?.state).toBe("52");
    expect(preferred.cpuTemperatureSource).toBe("cpu");
  });

  it("computes the per-device temperature scale from the highest positive limit", () => {
    const plain = makeHass();
    expect(
      resolveDevice(plain, DEVICE_ID, plain.registry)!.temperatureScaleC,
    ).toBeNull();

    const hass = makeHass();
    hass.states["sensor.jetson_orin_nx_16gb_temperature_composite"]!.attributes[
      "max_temp_c"
    ] = 95;
    hass.states["sensor.jetson_orin_nx_16gb_temperature_gpu"]!.attributes[
      "crit_temp_c"
    ] = 104.8;
    hass.states["sensor.jetson_orin_nx_16gb_temperature_cpu"]!.attributes[
      "max_temp_c"
    ] = 0;
    hass.states["sensor.jetson_orin_nx_16gb_temperature_tj"]!.attributes[
      "max_temp_c"
    ] = -5;
    expect(
      resolveDevice(hass, DEVICE_ID, hass.registry)!.temperatureScaleC,
    ).toBe(104.8);
  });

  it("binds cluster temperature aggregate suffixes", () => {
    const hass = makeClusterHass();
    addClusterSensor(hass, "gpu_temperature", "62.5", { max_temp_c: 104.8 });
    addClusterSensor(hass, "cpu_temperature", "55");
    const resolved = resolveCluster(hass, CLUSTER_DEVICE_ID, hass.registry)!;
    expect(resolved.gpuTemperature?.state).toBe("62.5");
    expect(resolved.cpuTemperature?.state).toBe("55");
  });

  it("binds max_temperature, fan_rpm and fan_percent aggregate suffixes", () => {
    const hass = makeClusterHass();
    addClusterSensor(hass, "max_temperature", "68.5", {
      min: 55,
      max: 68.5,
    });
    addClusterSensor(hass, "fan_rpm", "2400", { min: 1800, max: 2400 });
    addClusterSensor(hass, "fan_percent", "45", { min: 30, max: 45 });
    addClusterSensor(hass, "gpu_temperature", "62.5");
    addClusterSensor(hass, "cpu_temperature", "55");
    const resolved = resolveCluster(hass, CLUSTER_DEVICE_ID, hass.registry)!;
    expect(resolved.maxTemperature?.state).toBe("68.5");
    expect(resolved.fanRpm?.state).toBe("2400");
    expect(resolved.fanPercent?.state).toBe("45");
    // existing cluster roles stay unchanged
    expect(resolved.gpuTemperature?.state).toBe("62.5");
    expect(resolved.cpuTemperature?.state).toBe("55");
    expect(resolved.membersOnline?.state).toBe("3/3");
  });
});
