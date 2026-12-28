/**
 * Display-smoothing: EMA math, chain lifecycle, isolation.
 */

import { beforeEach, describe, expect, it } from "vitest";
import { CPU_EMA_ALPHA } from "../const";
import { dropEma, ema, emaSample, resetEmaChains } from "../smoothing";

describe("ema (pure)", () => {
  it("weighting: alpha splits prev/next linearly", () => {
    expect(ema(10, 20, 0.35)).toBe(13.5);
    expect(ema(10, 20, 1)).toBe(20); // alpha 1 ⇒ the new sample
    expect(ema(10, 20, 0)).toBe(10); // alpha 0 ⇒ frozen
  });

  it("convergence: a constant input settles exactly, a step closes 1−α per tick", () => {
    let value = 0;
    for (let index = 0; index < 50; index++) value = ema(value, 100, CPU_EMA_ALPHA);
    expect(value).toBeCloseTo(100, 6);
    // after ONE step from far below: 35 % of the gap closed
    expect(ema(0, 100, CPU_EMA_ALPHA)).toBe(35);
  });
});

describe("emaSample chains", () => {
  beforeEach(() => resetEmaChains());

  it("seeds on the first sample — no fake ramp-up", () => {
    expect(emaSample("e1", 5, CPU_EMA_ALPHA, 1000)).toBe(5);
  });

  it("smooths consecutive samples; the render pin holds", () => {
    const t = 1000;
    expect(emaSample("e1", 5, CPU_EMA_ALPHA, t)).toBe(5);
    // the sawtooth killer: 5 → 16 renders ~8.85, neither extreme
    expect(emaSample("e1", 16, CPU_EMA_ALPHA, t + 1000)).toBeCloseTo(8.85, 6);
  });

  it("unknown/unavailable resets the chain — the next value seeds fresh", () => {
    const t = 1000;
    emaSample("e1", 5, CPU_EMA_ALPHA, t);
    emaSample("e1", 16, CPU_EMA_ALPHA, t + 1000);
    expect(emaSample("e1", null, CPU_EMA_ALPHA, t + 2000)).toBeNull();
    // post-gap sample = the seed, not a blend with the pre-gap chain
    expect(emaSample("e1", 90, CPU_EMA_ALPHA, t + 3000)).toBe(90);
  });

  it("a >10 s gap resets; within the window it blends", () => {
    const t = 1000;
    emaSample("e1", 5, CPU_EMA_ALPHA, t);
    // 9 s later: inside the window ⇒ blend (the lag is bounded)
    expect(emaSample("e1", 50, CPU_EMA_ALPHA, t + 9000)).toBeCloseTo(5 + 45 * 0.35, 6);
    // 20 s later: stale ⇒ seed
    expect(emaSample("e1", 50, CPU_EMA_ALPHA, t + 21_000)).toBe(50);
    // exactly 10 s: the window is inclusive (`>` in the guard) ⇒ blends
    emaSample("e2", 5, CPU_EMA_ALPHA, t);
    expect(emaSample("e2", 50, CPU_EMA_ALPHA, t + 10_000)).toBeCloseTo(5 + 45 * 0.35, 6);
  });

  it("dropEma clears one chain — the absent-entity path", () => {
    const t = 1000;
    emaSample("e1", 5, CPU_EMA_ALPHA, t);
    dropEma("e1");
    // chain gone ⇒ next sample seeds, not blends
    expect(emaSample("e1", 50, CPU_EMA_ALPHA, t + 1000)).toBe(50);
  });

  it("keys isolate entities — no cross-device bleed", () => {
    const t = 1000;
    emaSample("a", 5, CPU_EMA_ALPHA, t);
    expect(emaSample("b", 80, CPU_EMA_ALPHA, t + 1000)).toBe(80); // b seeds alone
    expect(emaSample("a", 6, CPU_EMA_ALPHA, t + 2000)).toBeCloseTo(5.35, 6);
  });

  it("non-finite raw values reset like null", () => {
    emaSample("e1", 5, CPU_EMA_ALPHA, 1000);
    expect(emaSample("e1", Number.NaN, CPU_EMA_ALPHA, 2000)).toBeNull();
    expect(emaSample("e1", 7, CPU_EMA_ALPHA, 3000)).toBe(7);
  });
});
