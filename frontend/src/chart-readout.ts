/**
 * Chart hover/keyboard readout: pure tooltip placement plus the imperative
 * controller that owns the crosshair/marker/tooltip/live-region updates.
 * Kept outside the `sectionChart` template so the placement math and the
 * cached DOM references are independently testable.
 */

import { nearestChartPoint, type ChartPoint } from "./charts";
import { fmtChartTime } from "./format";

export interface ChartReadoutCoord {
  /** Viewbox x (0..100). */
  x: number;
  /** Viewbox y (0..40). */
  y: number;
}

interface ReadoutRefs {
  crosshair: SVGLineElement | null;
  marker: HTMLElement | null;
  tooltip: HTMLElement | null;
  timeEl: HTMLElement | null;
  valueEl: HTMLElement | null;
  live: HTMLElement | null;
}

/**
 * Left offset (px) for the visual tooltip: centred on the point, clamped
 * inside the chart box with a 4 px edge pad. When the tooltip is wider
 * than the chart (or the chart is very narrow) the left edge pins to 0 so
 * the maximum amount stays visible; a zero-width/unmeasured chart returns
 * null so the caller can fall back to percentage positioning.
 */
export function chartTooltipLeft(
  xPercent: number,
  chartWidth: number,
  tipWidth: number,
): number | null {
  if (!(chartWidth > 0)) return null;
  const pad = 4;
  const width = Math.max(0, tipWidth);
  const desired = (xPercent / 100) * chartWidth - width / 2;
  const maxLeft = Math.max(0, chartWidth - width - pad);
  const minLeft = Math.min(pad, maxLeft);
  return Math.max(minLeft, Math.min(maxLeft, desired));
}

/**
 * Imperative readout controller for one rendered chart instance. DOM
 * references are resolved once per root and reused for every update; the
 * visual tooltip is revealed before measuring so its first show uses the
 * real rendered width (not the `display:none` width of 0).
 */
export class ChartReadout {
  private boundRoot: HTMLElement | null = null;
  private refs: ReadoutRefs | null = null;

  constructor(
    private readonly points: readonly ChartPoint[],
    private readonly coords: readonly ChartReadoutCoord[],
    private readonly formatValue: (value: number) => string,
  ) {}

  private refsFor(root: HTMLElement): ReadoutRefs {
    if (this.refs !== null && this.boundRoot === root) return this.refs;
    this.boundRoot = root;
    this.refs = {
      crosshair: root.querySelector<SVGLineElement>(".chart-crosshair"),
      marker: root.querySelector<HTMLElement>(".chart-marker"),
      tooltip: root.querySelector<HTMLElement>(".chart-tooltip"),
      timeEl: root.querySelector<HTMLElement>(".chart-tip-time"),
      valueEl: root.querySelector<HTMLElement>(".chart-tip-value"),
      live:
        root.parentElement?.querySelector<HTMLElement>(".chart-live") ?? null,
    };
    return this.refs;
  }

  clear(root: HTMLElement): void {
    const refs = this.refsFor(root);
    refs.crosshair?.setAttribute("hidden", "");
    refs.marker?.setAttribute("hidden", "");
    if (refs.tooltip !== null) {
      refs.tooltip.setAttribute("hidden", "");
      refs.tooltip.style.visibility = "";
    }
    if (refs.live !== null) refs.live.textContent = "";
    delete root.dataset.chartCursor;
  }

  showIndex(root: HTMLElement, index: number): void {
    const point = this.points[index];
    const coord = this.coords[index];
    if (point === undefined || coord === undefined) return;
    const refs = this.refsFor(root);
    const timeText = fmtChartTime(point.t);
    const valueText = this.formatValue(point.v);
    if (refs.crosshair !== null) {
      refs.crosshair.setAttribute("x1", coord.x.toFixed(2));
      refs.crosshair.setAttribute("x2", coord.x.toFixed(2));
      refs.crosshair.removeAttribute("hidden");
    }
    if (refs.marker !== null) {
      // Keep the marker (8px + 1.5px border) fully inside the chart.
      refs.marker.style.left = `clamp(6px, ${coord.x}%, calc(100% - 6px))`;
      refs.marker.style.top = `${(coord.y / 40) * 100}%`;
      refs.marker.removeAttribute("hidden");
    }
    if (refs.tooltip !== null) {
      if (refs.timeEl !== null) refs.timeEl.textContent = timeText;
      if (refs.valueEl !== null) refs.valueEl.textContent = valueText;
      refs.tooltip.dataset.chartTime = String(point.t);
      refs.tooltip.dataset.chartValue = String(point.v);
      // `[hidden]` is display:none, so offsetWidth is 0 until revealed.
      // Unhide invisibly, measure the real width, clamp, then show.
      refs.tooltip.style.visibility = "hidden";
      refs.tooltip.removeAttribute("hidden");
      const rect = root.getBoundingClientRect();
      const tipWidth = refs.tooltip.offsetWidth || 0;
      if (rect.width > 0) {
        const left = chartTooltipLeft(coord.x, rect.width, tipWidth);
        refs.tooltip.style.left =
          left === null ? `${coord.x}%` : `${left}px`;
      } else {
        refs.tooltip.style.left = `${coord.x}%`;
      }
      refs.tooltip.style.visibility = "";
    }
    if (refs.live !== null) refs.live.textContent = `${timeText} — ${valueText}`;
    root.dataset.chartCursor = String(index);
  }

  showFromPointer(root: HTMLElement, clientX: number): void {
    const rect = root.getBoundingClientRect();
    if (rect.width <= 0) return;
    const fraction = (clientX - rect.left) / rect.width;
    const nearest = nearestChartPoint(this.points, fraction);
    if (nearest === null) return;
    this.showIndex(root, nearest.index);
  }

  handleKeyDown(root: HTMLElement, event: KeyboardEvent): void {
    const last = this.points.length - 1;
    const currentRaw = root.dataset.chartCursor;
    const current = currentRaw === undefined ? null : Number(currentRaw);
    let next: number | null = null;
    switch (event.key) {
      case "ArrowRight":
        next = current === null ? 0 : Math.min(last, current + 1);
        break;
      case "ArrowLeft":
        next = current === null ? last : Math.max(0, current - 1);
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = last;
        break;
      case "Escape":
        event.preventDefault();
        this.clear(root);
        return;
    }
    if (next === null) return;
    event.preventDefault();
    this.showIndex(root, Math.max(0, Math.min(last, next)));
  }
}
