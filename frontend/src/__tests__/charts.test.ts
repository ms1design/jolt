/**
 * Chart-density pipeline: the decimation contract and the config
 * normalization. The decimation is THE visual-density lever — its
 * guarantees (budget, peak survival, time honesty, endpoint order)
 * are load-bearing for the sparkline render.
 */
import { describe, expect, it } from "vitest";
import {
  CHART_DENSITY_POINTS,
  DEFAULT_CHART_DENSITY,
  decimatePoints,
  defaultChartEntity,
  nearestChartPoint,
  normalizeDensity,
  parseHistory,
  resolveChart,
  type ChartPoint,
} from "../charts";
import { DEVICE_ID, makeHass } from "./mock-hass";
import { resolveDevice } from "../ha-data";

/** Sine-ish series with sharp spikes: `n` points, 1 s apart, spikes at
 * every 50th — the dense-recorder shape the decimation must tame. */
function dense(n: number): ChartPoint[] {
  return Array.from({ length: n }, (_, i) => {
    const base = 50 + 10 * Math.sin(i / 7);
    const spike = i % 50 === 0 ? 40 : 0;
    return { t: 1_700_000_000 + i, v: base + spike };
  });
}

describe("chart density", () => {
  it("normalizes: valid keys pass, everything else is balanced", () => {
    expect(normalizeDensity("low")).toBe("low");
    expect(normalizeDensity("full")).toBe("full");
    expect(normalizeDensity(undefined)).toBe(DEFAULT_CHART_DENSITY);
    expect(normalizeDensity("nonsense")).toBe(DEFAULT_CHART_DENSITY);
    expect(normalizeDensity(42)).toBe(DEFAULT_CHART_DENSITY);
  });

  it("passes short series through untouched", () => {
    const pts = dense(10);
    const out = decimatePoints(pts, 100);
    expect(out).toEqual(pts);
    expect(out).not.toBe(pts); // copy — callers may sort/mutate
  });

  it("caps the output at the budget", () => {
    for (const budget of [
      CHART_DENSITY_POINTS.low,
      CHART_DENSITY_POINTS.balanced,
      CHART_DENSITY_POINTS.high,
    ]) {
      expect(decimatePoints(dense(5_000), budget).length).toBeLessThanOrEqual(
        budget,
      );
    }
  });

  it("preserves the global extremes (peaks survive decimation)", () => {
    const pts = dense(2_000);
    const out = decimatePoints(pts, 100);
    const values = out.map((p) => p.v);
    expect(Math.max(...values)).toBe(Math.max(...pts.map((p) => p.v)));
    expect(Math.min(...values)).toBe(Math.min(...pts.map((p) => p.v)));
  });

  // dense() spikes every 50th point; a 2000-point window has 40 of them —
  // far more than the ~50 buckets of a 100 budget, so some bucket must
  // contribute its max = a spike point.
  it("keeps spike points, not just smooth averages", () => {
    const pts = dense(2_000);
    const out = decimatePoints(pts, 100);
    const spikeValues = pts.filter((p) => p.v > 90).map((p) => p.v);
    expect(spikeValues.length).toBeGreaterThan(10);
    const outMax = Math.max(...out.map((p) => p.v));
    expect(outMax).toBeGreaterThanOrEqual(Math.min(...spikeValues));
  });

  it("stays chronological and covers both endpoints", () => {
    const pts = dense(3_000);
    const out = decimatePoints(pts, 90);
    for (let i = 1; i < out.length; i++)
      expect(out[i]!.t).toBeGreaterThanOrEqual(out[i - 1]!.t);
    expect(out[0]!.t).toBe(pts[0]!.t);
    expect(out[out.length - 1]!.t).toBe(pts[pts.length - 1]!.t);
  });

  it("is deterministic", () => {
    const pts = dense(1_500);
    const a = decimatePoints(pts, 120);
    const b = decimatePoints(pts, 120);
    expect(a).toEqual(b);
  });
});


describe("nearestChartPoint", () => {
  const pts: ChartPoint[] = [
    { t: 0, v: 1 },
    { t: 10, v: 2 },
    { t: 100, v: 3 },
  ];

  it("returns null for an empty series", () => {
    expect(nearestChartPoint([], 0.5)).toBeNull();
  });

  it("finds the nearest point by timestamp distance (uneven gaps honest)", () => {
    // fraction 0.1 ⇒ target t=10 (the second point)
    expect(nearestChartPoint(pts, 0.1)).toEqual({
      index: 1,
      point: pts[1],
    });
    // fraction 0.6 ⇒ target t=60; t=100 is closer than t=10
    expect(nearestChartPoint(pts, 0.6)).toEqual({
      index: 2,
      point: pts[2],
    });
  });

  it("clamps out-of-range/non-finite fractions to the endpoints", () => {
    expect(nearestChartPoint(pts, -2)).toEqual({ index: 0, point: pts[0] });
    expect(nearestChartPoint(pts, 2)).toEqual({ index: 2, point: pts[2] });
    expect(nearestChartPoint(pts, Number.NaN)).toEqual({
      index: 0,
      point: pts[0],
    });
  });

  it("ties resolve to the earlier point", () => {
    // target t=5 is equidistant from t=0 and t=10
    expect(nearestChartPoint(pts, 0.05)).toEqual({
      index: 0,
      point: pts[0],
    });
  });

  it("binary-searches dense sorted series to the same point as a linear scan", () => {
    const series = dense(2_000);
    for (const fraction of [0, 0.001, 0.1, 0.333, 0.5, 0.777, 1]) {
      const t0 = series[0]!.t;
      const t1 = series[series.length - 1]!.t;
      const target = t0 + fraction * (t1 - t0);
      let expected = 0;
      let expectedDistance = Number.POSITIVE_INFINITY;
      for (let i = 0; i < series.length; i++) {
        const distance = Math.abs(series[i]!.t - target);
        if (distance < expectedDistance) {
          expectedDistance = distance;
          expected = i;
        }
      }
      expect(nearestChartPoint(series, fraction)).toEqual({
        index: expected,
        point: series[expected],
      });
    }
  });

  it("resolves duplicate timestamps to the earliest tied point", () => {
    const dupes: ChartPoint[] = [
      { t: 0, v: 1 },
      { t: 10, v: 2 },
      { t: 10, v: 3 },
      { t: 20, v: 4 },
    ];
    expect(nearestChartPoint(dupes, 0.5)).toEqual({
      index: 1,
      point: dupes[1],
    });
    // target t=15 ties between the t=10 duplicate run and t=20
    expect(nearestChartPoint(dupes, 0.75)).toEqual({
      index: 1,
      point: dupes[1],
    });
  });

  it("falls back to the linear scan for unsorted timestamps", () => {
    const unsorted: ChartPoint[] = [
      { t: 0, v: 1 },
      { t: 100, v: 2 },
      { t: 10, v: 3 },
    ];
    expect(nearestChartPoint(unsorted, 0.9)).toEqual({
      index: 2,
      point: unsorted[2],
    });
  });
});

describe("new device chart sections: defaults + resolution", () => {
  it("power defaults to power_total", () => {
    const hass = makeHass();
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    expect(defaultChartEntity("power", resolved)).toBe(
      "sensor.jetson_orin_nx_16gb_power_total",
    );
    expect(resolveChart("power", true, resolved, () => true)).toEqual({
      entityId: "sensor.jetson_orin_nx_16gb_power_total",
      source: "default",
    });
  });

  it("engines defaults to the first measured engine load, else the first measured codec block", () => {
    const withEngines = makeHass({ health: true });
    const resolved = resolveDevice(
      withEngines,
      DEVICE_ID,
      withEngines.registry,
    )!;
    // engine_ape_load is unavailable in the fixture; vic is the measured one.
    expect(defaultChartEntity("engines", resolved)).toBe(
      "sensor.jetson_orin_nx_16gb_engine_vic_load",
    );

    const noEngines = makeHass({
      health: true,
      omit: [
        "sensor.jetson_orin_nx_16gb_engine_ape_load",
        "sensor.jetson_orin_nx_16gb_engine_vic_load",
      ],
    });
    const codecOnly = resolveDevice(
      noEngines,
      DEVICE_ID,
      noEngines.registry,
    )!;
    expect(codecOnly.engines).toEqual([]);
    expect(defaultChartEntity("engines", codecOnly)).toBe(
      "sensor.jetson_orin_nx_16gb_codec_decoder_utilization",
    );

    const onlyUnavailableEngine = makeHass({
      health: true,
      omit: ["sensor.jetson_orin_nx_16gb_engine_vic_load"],
    });
    const unavailableOnly = resolveDevice(
      onlyUnavailableEngine,
      DEVICE_ID,
      onlyUnavailableEngine.registry,
    )!;
    expect(defaultChartEntity("engines", unavailableOnly)).toBe(
      "sensor.jetson_orin_nx_16gb_codec_decoder_utilization",
    );
  });

  it("inference defaults to the first measured server combined tps; none without measured servers", () => {
    const withInference = makeHass({ inference: true });
    const resolved = resolveDevice(
      withInference,
      DEVICE_ID,
      withInference.registry,
    )!;
    expect(defaultChartEntity("inference", resolved)).toBe(
      "sensor.jetson_orin_nx_16gb_llm_ollama_11434_tokens_per_second",
    );
    // A leading unknown/unavailable server must not shadow a measured one.
    const ollama = resolved.inferenceServers.find(
      (server) => server.kind === "ollama",
    )!;
    const vllm = resolved.inferenceServers.find(
      (server) => server.kind === "vllm",
    )!;
    expect(vllm.state.state).toBe("unknown");
    const unknownFirst = {
      ...resolved,
      inferenceServers: [vllm, ollama],
    };
    expect(defaultChartEntity("inference", unknownFirst)).toBe(
      ollama.state.entity_id,
    );
    const noInferenceHass = makeHass();
    const noInference = resolveDevice(
      noInferenceHass,
      DEVICE_ID,
      noInferenceHass.registry,
    )!;
    expect(defaultChartEntity("inference", noInference)).toBeUndefined();
  });

  it("invalid overrides fall back to the default with a warning", () => {
    const hass = makeHass();
    const resolved = resolveDevice(hass, DEVICE_ID, hass.registry)!;
    const warnings: string[] = [];
    expect(
      resolveChart(
        "power",
        "sensor.foreign_power",
        resolved,
        () => false,
        (message) => warnings.push(message),
      ),
    ).toEqual({
      entityId: "sensor.jetson_orin_nx_16gb_power_total",
      source: "default",
    });
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toContain("charts.power override");
  });
});

describe("parseHistory", () => {
  const stamp = "2026-01-01T00:00:00.000Z";

  it("skips empty/whitespace/unparseable states instead of coercing to 0", () => {
    const points = parseHistory([
      [
        { state: "", last_updated: stamp },
        { state: "   ", last_updated: stamp },
        { state: "unknown", last_updated: stamp },
        { state: "42.5", last_updated: stamp },
        ["7", stamp],
      ],
    ]);
    expect(points.map((point) => point.v)).toEqual([42.5, 7]);
    expect(points.every((point) => point.v !== 0)).toBe(true);
  });

  it("returns [] for non-array/unusable responses", () => {
    expect(parseHistory(undefined)).toEqual([]);
    expect(parseHistory({})).toEqual([]);
    expect(parseHistory([[]])).toEqual([]);
  });
});
