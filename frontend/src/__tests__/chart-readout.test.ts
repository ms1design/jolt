import { afterEach, describe, expect, it } from "vitest";
import { ChartReadout, chartTooltipLeft } from "../chart-readout";

describe("chartTooltipLeft", () => {
  it("centres the tooltip and clamps to the left/right 4px pads", () => {
    expect(chartTooltipLeft(50, 460, 100)).toBe(180);
    expect(chartTooltipLeft(0, 460, 100)).toBe(4);
    expect(chartTooltipLeft(100, 460, 100)).toBe(356);
    expect(chartTooltipLeft(100, 460, 154)).toBe(302);
  });

  it("pins to the left edge when the tooltip cannot fit (narrow chart)", () => {
    expect(chartTooltipLeft(100, 100, 154)).toBe(0);
    expect(chartTooltipLeft(50, 100, 154)).toBe(0);
    expect(chartTooltipLeft(0, 100, 154)).toBe(0);
    expect(chartTooltipLeft(100, 120, 130)).toBe(0);
  });

  it("returns null for an unmeasured/zero-width chart", () => {
    expect(chartTooltipLeft(50, 0, 100)).toBeNull();
    expect(chartTooltipLeft(50, -1, 100)).toBeNull();
  });

  it("stays inside the chart when the tooltip fits", () => {
    for (const x of [0, 12.5, 50, 99, 100]) {
      const left = chartTooltipLeft(x, 460, 154);
      expect(left).not.toBeNull();
      expect(left!).toBeGreaterThanOrEqual(4);
      expect(left! + 154).toBeLessThanOrEqual(460 - 4);
    }
  });
});

interface ReadoutFixture {
  shell: HTMLDivElement;
  root: HTMLButtonElement;
  tooltip: HTMLElement;
  timeEl: HTMLElement;
  valueEl: HTMLElement;
  marker: HTMLElement;
  crosshair: SVGLineElement;
  live: HTMLElement;
}

function buildFixture(tipWidth: number, chartWidth: number): ReadoutFixture {
  const shell = document.createElement("div");
  shell.className = "section-chart-shell";
  const root = document.createElement("button");
  root.className = "section-chart section-chart-activate";
  const crosshair = document.createElementNS(
    "http://www.w3.org/2000/svg",
    "line",
  );
  crosshair.setAttribute("class", "chart-crosshair");
  crosshair.setAttribute("hidden", "");
  const marker = document.createElement("span");
  marker.className = "chart-marker";
  marker.setAttribute("hidden", "");
  const tooltip = document.createElement("span");
  tooltip.className = "chart-tooltip";
  tooltip.setAttribute("hidden", "");
  const timeEl = document.createElement("span");
  timeEl.className = "chart-tip-time";
  const valueEl = document.createElement("span");
  valueEl.className = "chart-tip-value";
  tooltip.append(timeEl, valueEl);
  const live = document.createElement("span");
  live.className = "chart-live sr-only";
  live.setAttribute("role", "status");
  root.append(crosshair, marker, tooltip);
  shell.append(root, live);
  document.body.append(shell);
  root.getBoundingClientRect = () =>
    ({
      left: 0,
      top: 0,
      width: chartWidth,
      height: 56,
      right: chartWidth,
      bottom: 56,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    }) as DOMRect;
  Object.defineProperty(tooltip, "offsetWidth", {
    configurable: true,
    get: () => (tooltip.hasAttribute("hidden") ? 0 : tipWidth),
  });
  return { shell, root, tooltip, timeEl, valueEl, marker, crosshair, live };
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("ChartReadout hidden-to-visible first show", () => {
  const points = [
    { t: 0, v: 1 },
    { t: 10, v: 2 },
  ];
  const coords = [
    { x: 0, y: 10 },
    { x: 100, y: 20 },
  ];

  it("reveals, measures the real width, clamps right-edge, then shows", () => {
    const f = buildFixture(154, 458);
    // Hidden tooltips report 0 width (the old bug measured here).
    expect(f.tooltip.offsetWidth).toBe(0);
    const readout = new ChartReadout(points, coords, (v) => `${v} °C`);
    readout.showIndex(f.root, 1);
    expect(f.tooltip.hasAttribute("hidden")).toBe(false);
    expect(f.tooltip.style.visibility).toBe("");
    expect(f.tooltip.style.left).toBe(`${458 - 154 - 4}px`);
    expect(f.crosshair.getAttribute("x1")).toBe("100.00");
    expect(f.live.textContent).toContain("2 °C");
  });

  it("clears the readout and hides on pointerleave", () => {
    const f = buildFixture(154, 458);
    const readout = new ChartReadout(points, coords, (v) => String(v));
    readout.showIndex(f.root, 0);
    expect(f.tooltip.hasAttribute("hidden")).toBe(false);
    readout.clear(f.root);
    expect(f.tooltip.hasAttribute("hidden")).toBe(true);
    expect(f.marker.hasAttribute("hidden")).toBe(true);
    expect(f.crosshair.hasAttribute("hidden")).toBe(true);
    expect(f.live.textContent).toBe("");
  });
});
