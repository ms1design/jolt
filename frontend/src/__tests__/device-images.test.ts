/**
 * Device-image tests: the slug matcher (exact / contains / priority /
 * fallback), the inline data-URI assets, and the cluster stack box
 * (depth = member count, transform/opacity cascade, sane cap).
 */

import { describe, expect, it } from "vitest";
import { render } from "lit";
import { DEVICE_IMAGES, deviceImage, slugify } from "../device-images";
import { STACK_MAX, stackBox } from "../card-ui";

describe("slugify", () => {
  it("lowercases and collapses separators", () => {
    expect(slugify("NVIDIA Jetson AGX Thor  (Developer kit)")).toBe(
      "nvidia_jetson_agx_thor_developer_kit_",
    );
    expect(slugify(null)).toBe("");
    expect(slugify(undefined)).toBe("");
  });
});

describe("deviceImage (contains-match over name/model/title)", () => {
  it("matches the exact device families", () => {
    expect(deviceImage("NVIDIA Jetson AGX Thor  (Developer kit)")).toBe(
      DEVICE_IMAGES.agxThor,
    );
    expect(deviceImage("Jetson AGX Orin 64GB")).toBe(DEVICE_IMAGES.agxOrin);
    expect(deviceImage("Orin Nano 8GB")).toBe(DEVICE_IMAGES.orinNano);
    expect(deviceImage("DGX Spark")).toBe(DEVICE_IMAGES.dgxSpark);
  });

  it("matches on any source (name, model, user title) combined", () => {
    // The dev agent's model carries the P-number only — the name matches.
    expect(deviceImage("699-13834-0008-400 G.5", null, "Thor box")).toBe(
      DEVICE_IMAGES.agxThor,
    );
    expect(deviceImage(undefined, "P3768 Orin Nano", null)).toBe(
      DEVICE_IMAGES.orinNano,
    );
  });

  it("prioritizes Thor over the generic AGX rule", () => {
    // "AGX Thor" contains agx AND thor — the Thor render must win.
    expect(deviceImage("Jetson AGX Thor")).toBe(DEVICE_IMAGES.agxThor);
  });

  it("falls back to null for unmatched models (silhouette keeps)", () => {
    expect(deviceImage("Jetson Orin NX 16GB")).toBeNull();
    expect(deviceImage("mystery appliance")).toBeNull();
    expect(deviceImage()).toBeNull();
    expect(deviceImage("", "")).toBeNull();
  });

  it("ships real PNG data URIs", () => {
    for (const src of Object.values(DEVICE_IMAGES)) {
      expect(src.startsWith("data:image/png;base64,")).toBe(true);
      expect(src.length).toBeGreaterThan(1000); // not a stub
    }
  });
});

describe("stackBox (cluster hero)", () => {
  function htmlOf(count: number): string {
    const container = document.createElement("div");
    render(stackBox("data:image/png;base64,x", count), container);
    return container.innerHTML;
  }

  it("stacks once per member", () => {
    for (const count of [1, 2, 3]) {
      const html = htmlOf(count);
      const box = document.createElement("div");
      box.innerHTML = html;
      expect(box.querySelector(".icon-box")?.getAttribute("data-stack")).toBe(
        String(count),
      );
      expect(box.querySelectorAll("img")).toHaveLength(count);
    }
  });

  it("caps the visible depth (STACK_MAX) — 9 members render 4 layers", () => {
    const box = document.createElement("div");
    box.innerHTML = htmlOf(9);
    expect(box.querySelectorAll("img")).toHaveLength(STACK_MAX);
    expect(box.querySelector(".icon-box")?.getAttribute("data-stack")).toBe(
      "4",
    );
  });

  it("centers the tower; base lifted by the pad, constant step above", () => {
    const box = document.createElement("div");
    box.innerHTML = htmlOf(3);
    const imgs = Array.from(box.querySelectorAll("img"));
    // Constant Y offset; z-order rises with the pile — upper units
    // overlap the ones below (camera-above occlusion). The tower is
    // vertically centered: base lifted by the symmetric pad (3px).
    expect(imgs[0]?.getAttribute("style")).toBe("bottom:3px;z-index:1;");
    expect(imgs[1]?.getAttribute("style")).toContain("bottom:11px");
    expect(imgs[1]?.getAttribute("style")).toContain("z-index:2");
    expect(imgs[2]?.getAttribute("style")).toContain("bottom:20px");
    expect(imgs[2]?.getAttribute("style")).toContain("z-index:3");
    // tile = tower + 2*3px pad (52px base, 0.16 pitch — tight isometric
    // stack, layers occlude): tighter than the old bottom-anchored tile
    // and symmetric about the tower.
    expect(box.querySelector(".icon-box")?.getAttribute("style")).toBe(
      "min-height:67px;",
    );
  });

  it("never renders an empty stack", () => {
    const box = document.createElement("div");
    box.innerHTML = htmlOf(0);
    expect(box.querySelectorAll("img")).toHaveLength(1); // clamps to 1
  });

  it("scales the tower pitch and tile for the 144px center hero", () => {
    const container = document.createElement("div");
    render(
      stackBox("data:image/png;base64,x", 3, true, true, true),
      container,
    );
    const imgs = Array.from(container.querySelectorAll("img"));
    expect(imgs.map((img) => img.getAttribute("style"))).toEqual([
      "bottom:8px;z-index:1;",
      "bottom:31px;z-index:2;",
      "bottom:54px;z-index:3;",
    ]);
    // 144px tile = 52px tower geometry × 144/52: 23px per layer, not 8px
    expect(
      container.querySelector(".icon-box")?.getAttribute("style"),
    ).toBe("min-height:186px;");
  });
});
