/**
 * Formatter unit pins — the currency placement table.
 */

import { describe, expect, it } from "vitest";
import {
  fmtChartTime,
  fmtChartValue,
  fmtMoney,
  modelDisplayName,
  parseFiniteNumber,
} from "../format";

describe("fmtMoney placement (r14b)", () => {
  // [code, expected] for the same amount — prefix vs suffix per locale
  it.each([
    ["USD", "$0.050"],
    ["EUR", "€0.050"],
    ["GBP", "£0.050"],
    ["JPY", "¥0.050"],
    ["CNY", "¥0.050"],
    ["INR", "₹0.050"],
    ["CHF", "CHF0.050"],
    ["AUD", "A$0.050"],
    ["CAD", "C$0.050"],
    ["BRL", "R$0.050"],
    // suffix conventions — the symbol follows, space-separated
    ["PLN", "0.050 zł"],
    ["SEK", "0.050 kr"],
    ["DKK", "0.050 kr"],
    ["NOK", "0.050 kr"],
    ["HUF", "0.050 Ft"],
    ["CZK", "0.050 Kč"],
    ["RUB", "0.050 ₽"],
    ["TRY", "0.050 ₺"],
    ["KRW", "₩0.050"],
    ["ILS", "₪0.050"],
    // unknown codes suffix the RAW code — never a wrong-side symbol
    ["XYZ", "0.050 XYZ"],
  ])("%s ⇒ %s", (code, expected) => {
    expect(fmtMoney("0.050", code)).toBe(expected);
  });

  it("lower-case codes normalize; no code leaves the amount bare", () => {
    expect(fmtMoney("0.050", "pln")).toBe("0.050 zł");
    expect(fmtMoney("0.050", undefined)).toBe("0.050");
    expect(fmtMoney("0.050", "")).toBe("0.050");
  });
});


describe("chart tooltip formatters", () => {
  it("renders units honestly for temperature, power, percent and tok/s", () => {
    expect(fmtChartValue(43.1, "°C")).toBe("43.1 °C");
    expect(fmtChartValue(38, "W")).toBe("38 W");
    expect(fmtChartValue(12.5, "%")).toBe("12.5 %");
    expect(fmtChartValue(12.4, "tok/s")).toBe("12.4 tok/s");
    // four significant digits, no fabricated trailing precision
    expect(fmtChartValue(12.3456, "W")).toBe("12.35 W");
  });

  it("uses placement-aware money for currency-like units and keeps rate suffixes", () => {
    expect(fmtChartValue(0.25, undefined, "EUR")).toBe("€0.25");
    expect(fmtChartValue(0.25, "   ", "EUR")).toBe("€0.25");
    expect(fmtChartValue(0.25, "EUR", "EUR")).toBe("€0.25");
    expect(fmtChartValue(0.25, "eur", "eur")).toBe("€0.25");
    expect(fmtChartValue(0.02, "USD/1M tokens", "USD")).toBe(
      "$0.02/1M tokens",
    );
    expect(fmtChartValue(0.02, "USD/MWh", "USD")).toBe("$0.02/MWh");
    expect(fmtChartValue(0.05, "PLN", "PLN")).toBe("0.05 zł");
  });

  it("keeps non-money override units literal even when a currency is present", () => {
    expect(fmtChartValue(38, "W", "EUR")).toBe("38 W");
    expect(fmtChartValue(2.5, "°C", "EUR")).toBe("2.5 °C");
    expect(fmtChartValue(12.4, "tok/s", "EUR")).toBe("12.4 tok/s");
    expect(fmtChartValue(12.5, "%", "EUR")).toBe("12.5 %");
    expect(fmtChartValue(4200, "RPM", "EUR")).toBe("4200 RPM");
    // A different currency code is a literal unit, not the hub currency.
    expect(fmtChartValue(0.05, "GBP", "USD")).toBe("0.05 GBP");
  });

  it("handles unknown and missing units without guessing", () => {
    expect(fmtChartValue(7, "widgets")).toBe("7 widgets");
    expect(fmtChartValue(38, undefined)).toBe("38");
    expect(fmtChartValue(38, "   ")).toBe("38");
    expect(fmtChartValue(Number.NaN, "W")).toBe("— W");
    expect(fmtChartValue(Number.NaN, undefined, "EUR")).toBe("—");
    expect(fmtChartValue(Number.NaN, "USD", "USD")).toBe("—");
  });

  it("timestamps format locally and degrade invalid epochs", () => {
    expect(fmtChartTime(Number.NaN)).toBe("—");
    const text = fmtChartTime(1_700_000_000);
    expect(text).not.toBe("—");
    expect(text).not.toContain("Invalid");
  });
});

describe("parseFiniteNumber", () => {
  it("accepts finite numbers and trimmed numeric strings", () => {
    expect(parseFiniteNumber(0)).toBe(0);
    expect(parseFiniteNumber(42.5)).toBe(42.5);
    expect(parseFiniteNumber(" 12.5 ")).toBe(12.5);
    expect(parseFiniteNumber("0")).toBe(0);
    expect(parseFiniteNumber("-3")).toBe(-3);
  });

  it("rejects null/undefined/empty/whitespace/non-numeric/non-finite", () => {
    expect(parseFiniteNumber(null)).toBeNull();
    expect(parseFiniteNumber(undefined)).toBeNull();
    expect(parseFiniteNumber("")).toBeNull();
    expect(parseFiniteNumber("   \t ")).toBeNull();
    expect(parseFiniteNumber("unknown")).toBeNull();
    expect(parseFiniteNumber("unavailable")).toBeNull();
    expect(parseFiniteNumber(Number.NaN)).toBeNull();
    expect(parseFiniteNumber(Number.POSITIVE_INFINITY)).toBeNull();
    expect(parseFiniteNumber(true)).toBeNull();
    expect(parseFiniteNumber({})).toBeNull();
  });
});

describe("modelDisplayName", () => {
  it("prefers a non-empty backend display_name", () => {
    expect(modelDisplayName("raw-DERISKED", " Preferred Name ")).toBe(
      "Preferred Name",
    );
  });

  it("falls back when display_name is missing, empty, or not a string", () => {
    expect(modelDisplayName("raw-DERISKED", undefined)).toBe("raw");
    expect(modelDisplayName("raw-DERISKED", "")).toBe("raw");
    expect(modelDisplayName("raw-DERISKED", "   ")).toBe("raw");
    expect(modelDisplayName("raw-DERISKED", null)).toBe("raw");
    expect(modelDisplayName("raw-DERISKED", 42)).toBe("raw");
  });

  it("strips repeated trailing deployment suffixes case-insensitively", () => {
    expect(modelDisplayName("DeepSeek-V4.1-DERISKED")).toBe("DeepSeek-V4.1");
    expect(modelDisplayName("DeepSeek-V4.1-abliterated")).toBe("DeepSeek-V4.1");
    expect(
      modelDisplayName("DeepSeek-V4.1-DERISKED-ABLITERATED-derisked"),
    ).toBe("DeepSeek-V4.1");
  });

  it("preserves non-suffix names, case, and trims whitespace", () => {
    expect(modelDisplayName("qwen2.5-coder:7b")).toBe("qwen2.5-coder:7b");
    expect(modelDisplayName("  MiXeD-Case-Model  ")).toBe("MiXeD-Case-Model");
    expect(modelDisplayName("Model-DERISK")).toBe("Model-DERISK");
  });
});
