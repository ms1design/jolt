/**
 * Render-snapshot + action-dispatch tests for `jolt-cluster-card`
 * (state matrix: all-online / degraded / member-offline / partial /
 * variants).
 *
 * Visual language: HA-PC-control-card — chip default (hero + mini-stats),
 * collapsed member/interconnect panels, always-visible degraded banner.
 */

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import "./../jolt-cluster-card";
import { JoltClusterCard } from "../jolt-cluster-card";
import { JoltClusterCardEditor } from "../cluster-editor";
import type {
  HaEntityRegistryEntry,
  HassLike,
  JoltClusterCardConfig,
} from "../types";
import {
  CLUSTER_DEVICE_ID,
  CLUSTER_UUID,
  MEMBER_DEVICE_IDS,
  makeClusterHass,
} from "./mock-hass";
import { TIPS } from "../card-ui";

async function render(
  config: Partial<JoltClusterCardConfig>,
  hass: HassLike,
): Promise<JoltClusterCard> {
  const el = document.createElement("jolt-cluster-card") as JoltClusterCard;
  el.setConfig({
    // the KEYLESS hero default is circles; these tests pin the
    // chip-density chrome — default in, unless the test sets its own hero
    ...(config.stats === undefined &&
    config.variant === undefined &&
    config.compact === undefined
      ? { stats: "chips" as const }
      : {}),
    type: "custom:jolt-cluster-card",
    cluster: CLUSTER_DEVICE_ID,
    ...config,
  });
  el.hass = hass;
  document.body.appendChild(el);
  await el.updateComplete;
  await el.updateComplete;
  return el;
}

function shadow(el: JoltClusterCard): ShadowRoot {
  const root = el.shadowRoot;
  if (root === null) throw new Error("no shadow root");
  return root;
}

function text(el: JoltClusterCard): string {
  return shadow(el).textContent ?? "";
}


/** A cluster whose member via_device links are gone — hero falls back. */
function noMemberHass() {
  const hass = makeClusterHass();
  for (const device of Object.values(
    hass.devices as Record<string, { via_device_id?: string }>,
  )) {
    device.via_device_id = undefined;
  }
  return hass;
}

function cardRoot(el: JoltClusterCard): HTMLElement {
  return shadow(el).querySelector<HTMLElement>(".card")!;
}

/** lit embeds a per-instance random part id (lit$<n>$) — strip for snapshots. */
function snapshotHtml(el: JoltClusterCard): string {
  return shadow(el).innerHTML.replace(/lit\$\d+\$/g, "lit");
}

function panel(
  el: JoltClusterCard,
  key: string,
): HTMLDetailsElement | null {
  return shadow(el).querySelector<HTMLDetailsElement>(
    `details[data-panel="${key}"]`,
  );
}

function memberRows(el: JoltClusterCard): HTMLElement[] {
  const details = panel(el, "members");
  if (details === null) return [];
  // both arms — the clickable button.row and the plain div.row (members
  // without a more-info anchor render non-clickable)
  return Array.from(details.querySelectorAll<HTMLElement>(".row"));
}

beforeEach(() => {
  document.body.innerHTML = "";
});

const moreInfoCleanups: Array<() => void> = [];

function captureMoreInfo(): CustomEvent[] {
  const events: CustomEvent[] = [];
  const handler = (event: Event): void => {
    events.push(event as CustomEvent);
  };
  document.addEventListener("hass-more-info", handler);
  moreInfoCleanups.push(() =>
    document.removeEventListener("hass-more-info", handler),
  );
  return events;
}

afterEach(() => {
  for (const cleanup of moreInfoCleanups.splice(0)) cleanup();
});

function moreInfoEntityId(event: CustomEvent | undefined): string | undefined {
  return (event?.detail as { entityId?: string } | undefined)?.entityId;
}

function capturePageNav(): {
  pushes: string[];
  events: string[];
  restore: () => void;
} {
  const pushes: string[] = [];
  const events: string[] = [];
  const originalPush = window.history.pushState;
  window.history.pushState = ((
    data: unknown,
    unused: string,
    url?: string | URL | null,
  ) => {
    pushes.push(String(url));
    originalPush.call(window.history, data, unused, url ?? "");
  }) as typeof window.history.pushState;
  const handler = (): void => {
    events.push("location-changed");
  };
  window.addEventListener("location-changed", handler);
  return {
    pushes,
    events,
    restore: () => {
      window.history.pushState = originalPush;
      window.removeEventListener("location-changed", handler);
    },
  };
}

describe("cluster card — state matrix (chip default)", () => {
  it("all-online: hero, aggregate mini-stats, member panel, no banner", async () => {
    const el = await render({}, makeClusterHass());
    const t = text(el);
    expect(t).toContain("DGX Spark Cluster (3 members)");
    expect(t).toContain("3/3"); // members_online status
    expect(t).toContain("34%"); // cpu avg (34.2 rounds)
    expect(t).toContain("55%"); // gpu avg
    expect(t).toContain("64.0G/128.0G"); // mem sum + total attrs
    expect(t).toContain("120 W"); // power sum
    expect(shadow(el).querySelector(".banner")).toBeNull();
    // Members live in the collapsed panel; every member row present.
    const members = panel(el, "members");
    expect(members).not.toBeNull();
    expect(members?.open).toBe(false);
    expect(memberRows(el)).toHaveLength(3);
    expect(t).toContain("DGX Spark Alpha");
    expect(el.getCardSize()).toBe(4);
    expect(cardRoot(el).getAttribute("data-variant")).toBe("chip");
    expect(shadow(el).querySelector(".actions")).toBeNull(); // no controls
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("r19: gauges order drives the aggregate hero; unlisted hides", async () => {
    const el = await render({ gauges: ["power", "cpu"] }, makeClusterHass());
    const keys = [
      ...(el.shadowRoot?.querySelectorAll(".mini-stat[data-stat]") ?? []),
    ].map((tile) => (tile as Element).getAttribute("data-stat") ?? "");
    expect(keys).toEqual(["power", "cpu"]);
  });

  it("degraded: banner names the offline member, row dot flips", async () => {
    const el = await render({}, makeClusterHass({ offline: 1 }));
    const banner = shadow(el).querySelector(".banner");
    expect(banner).not.toBeNull();
    expect(text(el)).toContain("1 offline: DGX Spark Gamma");
    expect(text(el)).toContain("2/3");
    const gamma = memberRows(el).find((row) =>
      row.textContent?.includes("Gamma"),
    )!;
    expect(gamma.querySelector(".dot")?.classList.contains("alert")).toBe(true);
    const alpha = memberRows(el).find((row) =>
      row.textContent?.includes("Alpha"),
    )!;
    expect(alpha.querySelector(".dot")?.classList.contains("live")).toBe(true);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("member unavailable (not off): offline attr still drives banner + row", async () => {
    const el = await render(
      {},
      makeClusterHass({ offline: 1, unavailableMembers: true }),
    );
    expect(text(el)).toContain("1 offline: DGX Spark Gamma");
    const gamma = memberRows(el).find((row) =>
      row.textContent?.includes("Gamma"),
    )!;
    expect(gamma.querySelector(".dot")?.classList.contains("alert")).toBe(true);
  });

  it("degraded on without resolvable members: generic banner, click disabled", async () => {
    const el = await render({}, makeClusterHass({ degraded: "on" }));
    expect(text(el)).toContain("cluster degraded");
    const bannerButton = shadow(el).querySelector<HTMLButtonElement>(
      ".banner button",
    )!;
    expect(bannerButton.disabled).toBe(true);
  });

  it("degraded off: never a banner even with all entities", async () => {
    const el = await render({}, makeClusterHass({ degraded: "off" }));
    expect(shadow(el).querySelector(".banner")).toBeNull();
  });

  it("partial: missing aggregates/members_online/degraded collapse cleanly", async () => {
    const el = await render(
      {},
      makeClusterHass({
        omitAggregates: true,
        omitMembersOnline: true,
        omitDegraded: true,
      }),
    );
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
    expect(shadow(el).querySelector(".banner")).toBeNull();
    // No members_online sensor: the header falls back to member counts
    // (B6 — availability from the members themselves).
    expect(text(el)).toContain("3/3 active");
    // Members still render from via_device links.
    expect(memberRows(el)).toHaveLength(3);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("interconnect folds into Members: link detail rides the row sub-line", async () => {
    const withIt = await render({}, makeClusterHass({ interconnect: true }));
    const members = panel(withIt, "members");
    expect(members).not.toBeNull();
    // one row per member; Alpha carries the fixture's link truth
    const alpha = memberRows(withIt).find((row) =>
      row.textContent?.includes("Alpha"),
    )!;
    expect(alpha?.textContent).toContain("200 Gb");
    document.body.innerHTML = "";
    // without the entity the roster remains, honestly link-less
    const withoutIt = await render({}, makeClusterHass());
    expect(panel(withoutIt, "members")).not.toBeNull();
    const gamma = memberRows(withoutIt).find((row) =>
      row.textContent?.includes("Gamma"),
    )!;
    expect(gamma?.textContent).toContain("no link data");
    expect(gamma?.textContent).toContain("—"); // no speed, no lie
  });

  it("join contract: entry-title keys + hostname — per-member truth, no cross-assignment", async () => {
    const el = await render({}, makeClusterHass({ interconnect: true }));
    panel(el, "members")!.open = true;
    await el.updateComplete;
    const sub = (name: string): string => {
      const row = memberRows(el).find((row) =>
        row.textContent?.includes(name),
      )!;
      return row.querySelector(".sub")!.textContent!.trim();
    };
    // each member carries its OWN fw — the fixture's per-member link
    // truth proves the join, a shared value would prove nothing
    expect(sub("Alpha")).toContain("28.45.4028");
    expect(sub("Beta")).toContain("28.45.4033");
    expect(sub("Gamma")).toContain("28.45.4041");
  });

  it("join contract: legacy agents (no hostname attr) — unique title-prefix fallback", async () => {
    const hass = makeClusterHass({ interconnect: true });
    const inter = "sensor.dgx_spark_cluster_3_members_interconnect";
    const stripped: Record<string, Record<string, unknown>> = {};
    for (const [key, detail] of Object.entries(
      hass.states[inter]!.attributes as Record<
        string,
        Record<string, unknown>
      >,
    )) {
      const rest = { ...detail! };
      delete rest.hostname;
      stripped[key] = rest;
    }
    hass.states[inter]!.attributes = stripped;
    const el = await render({}, hass);
    panel(el, "members")!.open = true;
    await el.updateComplete;
    // keys are entry-title shaped (`<name> <id>`): the unique prefix
    // path resolves; data still lands, never a fabricated row
    const alpha = memberRows(el).find((row) =>
      row.textContent?.includes("Alpha"),
    )!;
    expect(alpha.querySelector(".sub")!.textContent).toContain("28.45.4028");
  });

  it("join contract: duplicate hostnames narrow by title prefix", async () => {
    const hass = makeClusterHass({ interconnect: true });
    const inter = "sensor.dgx_spark_cluster_3_members_interconnect";
    const attrs = {
      ...(hass.states[inter]!.attributes as Record<
        string,
        Record<string, unknown>
      >),
    };
    // clone the hostname onto the Alpha/Beta pair (cloned images) —
    // gamma keeps its unique one
    attrs["DGX Spark Alpha F1B2C001"]!["hostname"] = "shared";
    attrs["DGX Spark Beta F1B2C002"]!["hostname"] = "shared";
    for (const member of ["alpha", "beta"]) {
      const host = `sensor.dgx_spark_${member}_board_hostname`;
      hass.states[host]!.state = "shared";
    }
    hass.states[inter]!.attributes = attrs;
    const el = await render({}, hass);
    panel(el, "members")!.open = true;
    await el.updateComplete;
    const sub = (name: string): string =>
      memberRows(el)
        .find((row) => row.textContent?.includes(name))!
        .querySelector(".sub")!.textContent!.trim();
    // the title-prefix narrowing disambiguates the shared-hostname pair
    expect(sub("Alpha")).toContain("28.45.4028");
    expect(sub("Beta")).toContain("28.45.4033");
    expect(sub("Gamma")).toContain("28.45.4041");
  });

  it("member names drop the NVIDIA prefix, untruncated", async () => {
    const hass = makeClusterHass({ interconnect: true });
    // rename a member with the vendor prefix the registry serves
    const devices = hass.devices as Record<string, { name?: string }>;
    devices[MEMBER_DEVICE_IDS[0]!]!.name = "NVIDIA DGX Spark Alpha";
    const el = await render({}, hass);
    panel(el, "members")!.open = true;
    await el.updateComplete;
    const row = memberRows(el).find((row) =>
      row.textContent?.includes("DGX Spark Alpha"),
    )!;
    expect(row?.querySelector(".rlabel")?.textContent?.trim()).toBe(
      "DGX Spark Alpha · jetson-alpha",
    );
    expect(row?.textContent).not.toContain("NVIDIA DGX");
  });

  it("missing cluster device: placeholder, never an error", async () => {
    const el = await render({ cluster: "ghost" }, makeClusterHass());
    expect(text(el)).toContain("not found");
  });

  it("no cluster configured: editor hint", async () => {
    const el = await render({ cluster: undefined }, makeClusterHass());
    expect(text(el)).toContain("pick a cluster device");
  });

  it("compact variant (legacy tile name): hero only, panels intact", async () => {
    const el = await render(
      { variant: "compact" },
      makeClusterHass({ interconnect: true }),
    );
    expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
    expect(shadow(el).querySelector(".metrics")).toBeNull();
    expect(panel(el, "members")).not.toBeNull();
    expect(el.getCardSize()).toBe(2);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("legacy compact: true reads as the compact variant", async () => {
    const el = await render({ compact: true }, makeClusterHass());
    expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
    expect(shadow(el).querySelector(".mini-stats")).toBeNull();
    expect(el.getCardSize()).toBe(2);
  });

  it("detailed variant: metric bars, no actions row", async () => {
    const el = await render({ variant: "detailed" }, makeClusterHass());
    expect(cardRoot(el).getAttribute("data-variant")).toBe("detailed");
    expect(shadow(el).querySelectorAll(".metric")).toHaveLength(4);
    expect(shadow(el).querySelector(".uptime")).toBeNull(); // no uptime entity
    expect(shadow(el).querySelector(".actions")).toBeNull();
    expect(el.getCardSize()).toBe(5);
    expect(snapshotHtml(el)).toMatchSnapshot();
  });

  it("aggregate toggles hide individual stats", async () => {
    const el = await render(
      { gauges: { cpu: false, power: false } },
      makeClusterHass(),
    );
    const t = text(el);
    expect(shadow(el).querySelector('[data-stat="cpu"]')).toBeNull();
    expect(shadow(el).querySelector('[data-stat="power"]')).toBeNull();
    expect(t).toContain("55%"); // gpu still on
  });

  it("inference panel aggregates member servers with member attribution", async () => {
    const el = await render({}, makeClusterHass({ inference: "first" }));
    const section = panel(el, "inference");
    expect(section).not.toBeNull();
    expect(section?.querySelector(".panel-summary")?.textContent).toContain(
      "2 servers",
    );
    section!.open = true;
    await el.updateComplete;
    const rows = [...section!.querySelectorAll<HTMLElement>(".inf-row")];
    expect(rows.map((r) => r.getAttribute("data-server"))).toEqual([
      "ollama:11434",
      "vllm:8000",
    ]);
    // rank-0 only: every row carries Alpha's member label in the sub line
    const ollama = rows[0]!;
    expect(ollama.getAttribute("data-member")).toBe(MEMBER_DEVICE_IDS[0]);
    expect(ollama.textContent).toContain("ollama · 11434");
    expect(ollama.querySelector(".sub")?.textContent).toContain(
      "DGX Spark Alpha",
    );
    expect(ollama.querySelector(".rval")?.textContent).toContain(
      "3.3 tok/s",
    );
    // no member inference ⇒ no panel
    const bare = await render({}, makeClusterHass());
    expect(panel(bare, "inference")).toBeNull();
  });

  it("inference panel hides via sections gate; all members aggregate", async () => {
    const pruned = await render(
      { sections: ["members", "power"] },
      makeClusterHass({ inference: "first" }),
    );
    expect(panel(pruned, "inference")).toBeNull();
    const everyone = await render(
      {},
      makeClusterHass({ inference: "all", members: 2 }),
    );
    const section = panel(everyone, "inference")!;
    expect(section.querySelector(".panel-summary")?.textContent).toContain(
      "4 servers",
    );
    expect(
      [...section.querySelectorAll<HTMLElement>(".inf-row")].map((r) =>
        r.getAttribute("data-member"),
      ),
    ).toEqual([
      MEMBER_DEVICE_IDS[0],
      MEMBER_DEVICE_IDS[0],
      MEMBER_DEVICE_IDS[1],
      MEMBER_DEVICE_IDS[1],
    ]);
  });

  it("diagnostics panel: per-member GiB/s via the staged join; no-data honest", async () => {
    const el = await render({}, makeClusterHass({ dataRate: true }));
    panel(el, "diagnostics")!.open = true;
    await el.updateComplete;
    const row = (name: string) =>
      [...shadow(el).querySelectorAll("details[data-panel=diagnostics] .row")].find(
        (r) => r.textContent?.includes(name),
      )!;
    expect(row("Alpha")?.textContent).toContain("23.28 GiB/s");
    expect(row("Beta")?.textContent).toContain("23.28 GiB/s");
    // Gamma joins by hostname but carries no rate: em-dash, never 0
    expect(row("Gamma")?.textContent).toContain("—");
    // without the entity: no panel at all
    document.body.innerHTML = "";
    const bare = await render({}, makeClusterHass());
    expect(panel(bare, "diagnostics")).toBeNull();
  });

  it("circles hero renders real rings (not bars)", async () => {
    const el = await render({ stats: "circles" }, makeClusterHass());
    expect(shadow(el).querySelector(".circles")).not.toBeNull();
    expect(shadow(el).querySelectorAll(".circle-stat").length).toBeGreaterThan(0);
    expect(shadow(el).querySelector(".metrics")).toBeNull();
    // rings carry percents, not the GiB pair
    const ring = shadow(el).querySelector(".circle-stat");
    expect(ring?.textContent).toContain("%");
  });

  it("stacked hero: one Spark render per member, capped; fallback bare", async () => {
    const three = await render({}, makeClusterHass());
    const stack = shadow(three).querySelector<HTMLElement>(".icon-box.stack");
    expect(stack).not.toBeNull();
    expect(stack!.getAttribute("data-stack")).toBe("3");
    expect(stack!.querySelectorAll("img")).toHaveLength(3);
    for (const img of stack!.querySelectorAll("img")) {
      expect((img as HTMLImageElement).src.startsWith("data:image/png;base64,")).toBe(
        true,
      );
    }
    // A single-member cluster: one unit, no cascade.
    const solo = await render({}, makeClusterHass({ members: 1 }));
    const soloStack = shadow(solo).querySelector<HTMLElement>(".icon-box.stack");
    expect(soloStack!.getAttribute("data-stack")).toBe("1");
    expect(soloStack!.querySelectorAll("img")).toHaveLength(1);
    // No members at all: the line-art fallback box (no stack class).
    const bare = await render({}, noMemberHass());
    expect(shadow(bare).querySelector(".icon-box.stack")).toBeNull();
    expect(shadow(bare).querySelector(".icon-box svg")).not.toBeNull();
  });

  it("image_plate: bare tower by default; the plate returns opt-in", async () => {
    const bare = await render({}, makeClusterHass());
    const stack = shadow(bare).querySelector<HTMLElement>(".icon-box.stack");
    expect(stack).not.toBeNull();
    expect(stack!.className).toContain("bare");
    expect(stack!.querySelectorAll("img")).toHaveLength(3); // stack intact
    // opt-in: the accent tile plates the tower again
    const plated = await render({ image_plate: true }, makeClusterHass());
    expect(
      shadow(plated).querySelector(".icon-box.stack")!.className,
    ).not.toContain("bare");
  });

  it("panels: false hides a panel", async () => {
    const el = await render(
      { panels: { members: false } },
      makeClusterHass({ interconnect: true }),
    );
    expect(panel(el, "members")).toBeNull();
  });

  it("power rail rows hide when no member reports them (spark: no rails)", async () => {
    const hass = makeClusterHass();
    const gpuPower = "sensor.dgx_spark_cluster_3_members_gpu_power";
    // unknown aggregate ⇒ the GPU row vanishes, the total stays
    hass.states[gpuPower]!.state = "unavailable";
    const unknown = await render({}, hass);
    const unknownPanel = panel(unknown, "power")!.textContent ?? "";
    expect(unknownPanel).toContain("Total power");
    expect(unknownPanel).toContain("120 W");
    expect(unknownPanel).not.toContain("GPU power");
    expect(unknownPanel).not.toContain("CPU power");
    // a number on the aggregate ⇒ the row returns
    const known = await render({}, makeClusterHass());
    expect(panel(known, "power")!.textContent).toContain("GPU power");
  });

  it("multiple offline members: banner names all, status reflects the count", async () => {
    const el = await render({}, makeClusterHass({ offline: 2 }));
    const t = text(el);
    expect(t).toContain("1/3"); // 2 of 3 offline → 1 online
    expect(t).toContain("DGX Spark Beta");
    expect(t).toContain("DGX Spark Gamma");
    expect(t).toContain("2 offline:");
    // Only the surviving member keeps the live dot.
    const live = memberRows(el).filter((row) =>
      row.querySelector(".dot")?.classList.contains("live"),
    );
    expect(live).toHaveLength(1);
    expect(live[0].textContent).toContain("Alpha");
  });
});

describe("cluster card — config", () => {
  it("accent sets the --jolt-accent theme var on the card", async () => {
    const el = await render({ accent: "#ff0000" }, makeClusterHass());
    const card = cardRoot(el);
    expect(card.getAttribute("style")).toContain("--jolt-accent: #ff0000");
  });

  it("no accent: card carries no inline style", async () => {
    const el = await render({}, makeClusterHass());
    expect(cardRoot(el).getAttribute("style") ?? "").toBe("");
  });

  it("name override replaces the cluster title", async () => {
    const el = await render({ name: "Lab Cluster" }, makeClusterHass());
    expect(text(el)).toContain("Lab Cluster");
    expect(text(el)).not.toContain("DGX Spark Cluster (3 members)");
  });
});

describe("cluster card — actions", () => {
  it("member row → hass-more-info on the member's agent_connected", async () => {
    const el = await render({}, makeClusterHass());
    const seen: CustomEvent[] = [];
    el.addEventListener("hass-more-info", (event) =>
      seen.push(event as CustomEvent),
    );
    const members = panel(el, "members")!;
    members.open = true;
    await el.updateComplete;
    const alpha = memberRows(el).find((row) =>
      row.textContent?.includes("Alpha"),
    )!;
    alpha.click();
    expect(seen).toHaveLength(1);
    expect(seen[0].detail.entityId).toBe(
      "binary_sensor.dgx_spark_alpha_agent_connected",
    );
  });

  it("degraded banner → more-info on the offline member", async () => {
    const el = await render({}, makeClusterHass({ offline: 1 }));
    const seen: CustomEvent[] = [];
    el.addEventListener("hass-more-info", (event) =>
      seen.push(event as CustomEvent),
    );
    shadow(el)
      .querySelector<HTMLButtonElement>(".banner button")!
      .click();
    expect(seen).toHaveLength(1);
    expect(seen[0].detail.entityId).toBe(
      "binary_sensor.dgx_spark_gamma_agent_connected",
    );
  });

  it("member without entities: row renders, click is a no-op", async () => {
    const hass = makeClusterHass();
    // Strip Gamma's whole entity set — the row must survive on the
    // registry device alone, and its click must not throw.
    const entities = hass.entities as Record<string, HaEntityRegistryEntry>;
    for (const entityId of Object.keys(entities)) {
      if (entities[entityId]?.device_id === MEMBER_DEVICE_IDS[2]) {
        delete hass.states[entityId];
        delete entities[entityId];
      }
    }
    // The WS registry mirrors the strip — Gamma keeps no anchor at all.
    // In place: `callWS` serves the very array the fixture closes over.
    const kept = hass.registry.filter(
      (entry) => entry.device_id !== MEMBER_DEVICE_IDS[2],
    );
    hass.registry.length = 0;
    hass.registry.push(...kept);
    const el = await render({}, hass);
    const seen: CustomEvent[] = [];
    el.addEventListener("hass-more-info", (event) =>
      seen.push(event as CustomEvent),
    );
    const gamma = memberRows(el).find((row) =>
      row.textContent?.includes("Gamma"),
    )!;
    expect(gamma).toBeDefined();
    gamma.click();
    expect(seen).toHaveLength(0);
  });

  it("editor config-changed (wrapped detail) updates the card", async () => {
    const el = await render({}, makeClusterHass());
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: {
          config: {
            type: "custom:jolt-cluster-card",
            cluster: CLUSTER_DEVICE_ID,
            variant: "compact",
          },
        },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBe("compact");
    expect(cardRoot(el).getAttribute("data-variant")).toBe("compact");
  });

  it("card listener consumes the HA shell shape (detail.config)", async () => {
    const el = await render({}, makeClusterHass());
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { type: "custom:jolt-cluster-card", variant: "feature" },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBeUndefined(); // bare detail: no update
    el.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: {
          config: {
            type: "custom:jolt-cluster-card",
            cluster: CLUSTER_DEVICE_ID,
            variant: "feature",
          },
        },
      }),
    );
    await el.updateComplete;
    expect(el.config.variant).toBe("feature");
  });
});

describe("cluster card — registration", () => {
  it("registers window.customCards + stub config from cluster devices", () => {
    // Picker contract: the descriptor type is the BARE tag — HA's card
    // picker prepends `custom:` itself (see the device-card test).
    const descriptor = window.customCards?.find(
      (card) => card.type === "jolt-cluster-card",
    );
    expect(descriptor).toBeDefined();
    expect(descriptor?.preview).toBe(true);
    expect(
      window.customCards?.some(
        (card) => card.type === "custom:jolt-cluster-card",
      ),
    ).toBe(false);
    // The sync stub-pick reads `hass.entities` only (no WS round trip):
    // display-shape entries carry no unique_id, so the cluster resolves
    // through the via-link fallback (member → `via_device_id`) — the
    // picker preview renders instead of the "add a cluster" placeholder.
    const stub = JoltClusterCard.getStubConfig(makeClusterHass());
    expect(stub.type).toBe("custom:jolt-cluster-card");
    expect(stub.cluster).toBe(CLUSTER_DEVICE_ID);
    // Registry-shaped hosts (unique ids on `entities`) pick through the
    // suffix path — same answer.
    const legacy = makeClusterHass();
    const uniqueByEntity = new Map(
      legacy.registry.map((entry) => [entry.entity_id, entry.unique_id]),
    );
    for (const [entityId, entry] of Object.entries(
      legacy.entities as Record<string, HaEntityRegistryEntry>,
    )) {
      entry.unique_id = uniqueByEntity.get(entityId);
    }
    expect(JoltClusterCard.getStubConfig(legacy).cluster).toBe(
      CLUSTER_DEVICE_ID,
    );
  });

  it("exposes the GUI editor via getConfigElement (lovelace hook)", async () => {
    const editor = await JoltClusterCard.getConfigElement();
    expect(editor).toBeInstanceOf(JoltClusterCardEditor);
    expect(editor.localName).toBe("jolt-cluster-card-editor");
  });
});


describe("r9: header center (cluster)", () => {
  it("stacks media/name/members-line with hooks; left stays classic", async () => {
    const center = await render({ header: "center" }, makeClusterHass());
    const root = cardRoot(center);
    expect(root.getAttribute("data-header")).toBe("center");
    expect(shadow(center).querySelector(".head.center")).not.toBeNull();
    const media = shadow(center).querySelector("[data-hero-media]")!;
    const name = shadow(center).querySelector("[data-hero-name]")!;
    const meta = shadow(center).querySelector("[data-hero-meta]")!;
    const follows = (a: Element, b: Element) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(media, name)).toBe(true);
    expect(follows(name, meta)).toBe(true);
    // row 3 = the members line (N/TOTAL), the cluster's own truth
    expect(meta.textContent).toContain("active");
    // stacked-unit hero media present
    expect(media.querySelector("img, svg")).not.toBeNull();

    const left = await render({}, makeClusterHass());
    expect(cardRoot(left).getAttribute("data-header")).toBe("left");
    expect(shadow(left).querySelector(".head.center")).toBeNull();
    expect(shadow(left).querySelector(".head .meta")).not.toBeNull();
    expect(shadow(left).querySelector("[data-hero-media]")).toBeNull();
  });

  it("invalid header normalizes to left", async () => {
    const el = await render({ header: "up" } as never, makeClusterHass());
    expect(cardRoot(el).getAttribute("data-header")).toBe("left");
  });

  it("scales the stacked tower pitch and tile in center header", async () => {
    const center = await render({ header: "center" }, makeClusterHass());
    const stack = shadow(center).querySelector<HTMLElement>(".icon-box.stack")!;
    expect(stack.getAttribute("style")).toBe("min-height:186px;");
    expect(
      Array.from(stack.querySelectorAll("img")).map((img) =>
        img.getAttribute("style"),
      ),
    ).toEqual([
      "bottom:8px;z-index:1;",
      "bottom:31px;z-index:2;",
      "bottom:54px;z-index:3;",
    ]);
    // Left-header tower keeps its 52px geometry (3px / 11px / 20px).
    const left = await render({}, makeClusterHass());
    const leftStack = shadow(left).querySelector<HTMLElement>(".icon-box.stack")!;
    expect(leftStack.getAttribute("style")).toBe("min-height:67px;");
    expect(
      Array.from(leftStack.querySelectorAll("img")).map((img) =>
        img.getAttribute("style"),
      ),
    ).toEqual([
      "bottom:3px;z-index:1;",
      "bottom:11px;z-index:2;",
      "bottom:20px;z-index:3;",
    ]);
  });
});

describe("cluster card — clocks panel (r21)", () => {
  const memberRow = (el: JoltClusterCard, name: string): HTMLElement | null =>
    [
      ...(panel(el, "clocks")?.querySelectorAll<HTMLElement>(".row") ?? []),
    ].find((row) => row.textContent?.includes(name)) ?? null;

  it("one row per member with the select, after power; summary counts capped", async () => {
    const hass = makeClusterHass({ gpuClock: true });
    const el = await render({}, hass);
    const clocks = panel(el, "clocks");
    expect(clocks).not.toBeNull();
    // panel order: after power (interconnect absent in the bare fixture)
    const keys = [
      ...(shadow(el).querySelectorAll<HTMLDetailsElement>("details.panel") ?? []),
    ].map((details) => details.getAttribute("data-panel"));
    expect(keys).toEqual(["members", "power", "clocks"]);
    // one row per member, roster order; each select binds THAT member.
    // CR3 label: `<name> · <hostname>` — the boards share model names.
    const rows = [...clocks!.querySelectorAll<HTMLElement>(".row")];
    expect(rows.map((row) => row.querySelector(".rlabel")?.textContent)).toEqual([
      "DGX Spark Alpha · jetson-alpha",
      "DGX Spark Beta · jetson-beta",
      "DGX Spark Gamma · jetson-gamma",
    ]);
    const alpha = rows[0]!.querySelector<HTMLSelectElement>("select")!;
    expect([...alpha.options].map((option) => option.value)).toEqual([
      "672 MHz",
      "1372 MHz",
      "default",
    ]);
    // summary: every member capped (state != "default")
    expect(clocks!.querySelector(".panel-summary")?.textContent).toBe(
      "3 capped",
    );
    // a defaulted member (mode cap, no preset) drops out of the count —
    // and its select marks the default option selected
    hass.states["select.dgx_spark_alpha_gpu_clock"]!.state = "default";
    const again = await render({}, hass);
    expect(
      panel(again, "clocks")!.querySelector(".panel-summary")?.textContent,
    ).toBe("2 capped");
    const alphaAgain = panel(again, "clocks")!.querySelectorAll<
      HTMLSelectElement
    >("select")[0]!;
    expect(
      alphaAgain.querySelector<HTMLOptionElement>("option[selected]")!.value,
    ).toBe("default");
  });

  it("row dot mirrors the members panel; an offline member's select disables", async () => {
    const el = await render(
      {},
      makeClusterHass({ gpuClock: true, offline: 1 }),
    );
    const gamma = memberRow(el, "Gamma")!;
    expect(gamma.querySelector(".dot")?.classList.contains("alert")).toBe(true);
    expect(gamma.querySelector<HTMLSelectElement>("select")!.disabled).toBe(
      true,
    );
    const alpha = memberRow(el, "Alpha")!;
    expect(alpha.querySelector(".dot")?.classList.contains("live")).toBe(true);
    expect(alpha.querySelector<HTMLSelectElement>("select")!.disabled).toBe(
      false,
    );
  });

  it("change → select.select_option on that member's entity", async () => {
    const hass = makeClusterHass({ gpuClock: true });
    const el = await render({}, hass);
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    const alpha = memberRow(el, "Alpha")!.querySelector<HTMLSelectElement>(
      "select",
    )!;
    alpha.value = "672 MHz";
    alpha.dispatchEvent(new Event("change"));
    await el.updateComplete;
    expect(hass.calls).toEqual([
      {
        domain: "select",
        service: "select_option",
        data: {
          entity_id: "select.dgx_spark_alpha_gpu_clock",
          option: "672 MHz",
        },
      },
    ]);
  });

  it("gates: no member select ⇒ no panel; panels.clocks hides", async () => {
    const bare = await render({}, makeClusterHass());
    expect(panel(bare, "clocks")).toBeNull();
    const hidden = await render(
      { panels: { clocks: false } },
      makeClusterHass({ gpuClock: true }),
    );
    expect(panel(hidden, "clocks")).toBeNull();
  });
});

describe("cluster kebab — outside dismiss", () => {
  const shadow = (el: JoltClusterCard): ShadowRoot => el.shadowRoot!;
  async function openMenu() {
    const el = await render({}, makeClusterHass());
    shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
    await el.updateComplete;
    return el;
  }

  it("closes on a pointerdown outside menu and button", async () => {
    const el = await openMenu();
    expect(shadow(el).querySelector(".menu")).not.toBeNull();
    document.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, composed: true }),
    );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
  });

  it("stays open for a pointerdown on the menu itself", async () => {
    const el = await openMenu();
    shadow(el)
      .querySelector(".menu")!
      .dispatchEvent(
        new PointerEvent("pointerdown", { bubbles: true, composed: true }),
      );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).not.toBeNull();
  });

  it("short card: menu-open lifts the overflow clip so the dropdown is not clipped", async () => {
    const el = await render({ stats: "none", sections: [] }, makeClusterHass());
    const card = cardRoot(el);
    expect(getComputedStyle(card).overflow).toBe("hidden");
    shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).not.toBeNull();
    expect(card.classList.contains("menu-open")).toBe(true);
    expect(getComputedStyle(card).overflow).toBe("visible");
    document.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, composed: true }),
    );
    await el.updateComplete;
    expect(shadow(el).querySelector(".menu")).toBeNull();
    expect(card.classList.contains("menu-open")).toBe(false);
    expect(getComputedStyle(card).overflow).toBe("hidden");
  });

  it("parity: Device Page ┊ Clear Cache ┊ power trio, iconified, no About", async () => {
    const el = await openMenu();
    const items = [
      ...shadow(el).querySelectorAll<HTMLButtonElement>("[role=menuitem]"),
    ];
    expect(items.map((item) => item.textContent?.trim())).toEqual([
      "Device Page",
      "Clear Cache",
      "Shutdown",
      "Suspend",
      "Restart",
    ]);
    for (const item of items) {
      expect(item.querySelector("svg"), item.textContent ?? "").not.toBeNull();
    }
    expect(shadow(el).querySelector(".about")).toBeNull();
  });

  it("Clear Cache fans the drop_cache press over every member", async () => {
    const hass = makeClusterHass();
    const el = await render({}, hass);
    shadow(el).querySelector<HTMLButtonElement>(".menu-btn")!.click();
    await el.updateComplete;
    const press = (id: string) => ({
      domain: "button",
      service: "press",
      data: { entity_id: id },
    });
    [
      ...shadow(el).querySelectorAll<HTMLButtonElement>("[role=menuitem]"),
    ]
      .find((item) => item.textContent?.includes("Clear Cache"))!
      .click();
    await el.updateComplete;
    expect(hass.calls).toEqual([
      press("button.dgx_spark_alpha_drop_cache"),
      press("button.dgx_spark_beta_drop_cache"),
      press("button.dgx_spark_gamma_drop_cache"),
    ]);
  });
});

describe("entity more-info click-through", () => {
  beforeEach(() => {
    localStorage.clear();
  });
  const CP = "dgx_spark_cluster_3_members_";

  const expectEvent = (events: CustomEvent[], entityId: string): void => {
    expect(events).toHaveLength(1);
    expect(moreInfoEntityId(events[0])).toBe(entityId);
    expect(events[0]!.bubbles).toBe(true);
    expect(events[0]!.composed).toBe(true);
  };

  it("hero aggregate gauges open their cluster entities in every hero style", async () => {
    const events = captureMoreInfo();
    for (const stats of ["chips", "bars", "circles"] as const) {
      document.body.innerHTML = "";
      const el = await render({ stats }, makeClusterHass());
      const expected: Record<string, string> = {
        cpu: `sensor.${CP}cpu_utilization`,
        gpu: `sensor.${CP}gpu_utilization`,
        memory: `sensor.${CP}memory_used`,
        power: `sensor.${CP}total_power`,
      };
      for (const [key, entityId] of Object.entries(expected)) {
        const cell = shadow(el).querySelector<HTMLButtonElement>(
          `[data-stat="${key}"]`,
        )!;
        expect(cell, `${stats} ${key}`).not.toBeNull();
        expect(cell.tagName).toBe("BUTTON");
        expect(cell.type).toBe("button");
        expect(cell.getAttribute("data-entity-id")).toBe(entityId);
        events.length = 0;
        cell.click();
        expectEvent(events, entityId);
      }
    }
  });

  it("power gauge and total row fall back to gpu_power when total_power has no value", async () => {
    const hass = makeClusterHass();
    hass.states[`sensor.${CP}total_power`]!.state = "unavailable";
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const gpuPower = `sensor.${CP}gpu_power`;

    const cell = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="power"]',
    )!;
    expect(cell.getAttribute("data-entity-id")).toBe(gpuPower);
    cell.click();
    expectEvent(events, gpuPower);

    events.length = 0;
    const power = panel(el, "power")!;
    const totalRow = [
      ...power.querySelectorAll<HTMLButtonElement>("button.row"),
    ].find((row) => row.textContent?.includes("Total power"))!;
    expect(totalRow.getAttribute("data-entity-id")).toBe(gpuPower);
    totalRow.click();
    expectEvent(events, gpuPower);
  });

  it("header status opens members_online; missing sensor stays inert", async () => {
    const el = await render({}, makeClusterHass());
    const events = captureMoreInfo();
    const statusButton = shadow(el).querySelector<HTMLButtonElement>(
      `.status button[data-entity-id="sensor.${CP}members_online"]`,
    )!;
    expect(statusButton).not.toBeNull();
    expect(statusButton.type).toBe("button");
    statusButton.click();
    expectEvent(events, `sensor.${CP}members_online`);

    document.body.innerHTML = "";
    const bare = await render({}, makeClusterHass({ omitMembersOnline: true }));
    const bareEvents = captureMoreInfo();
    const status = shadow(bare).querySelector<HTMLElement>(".status")!;
    expect(status.querySelector("button")).toBeNull();
    status.click();
    expect(bareEvents).toHaveLength(0);
  });

  it("degraded banner and member rows preserve click-through with bubbling events", async () => {
    const el = await render({}, makeClusterHass({ offline: 1 }));
    const events = captureMoreInfo();
    const gammaAnchor = "binary_sensor.dgx_spark_gamma_agent_connected";
    const banner = shadow(el).querySelector<HTMLButtonElement>(
      ".banner button",
    )!;
    expect(banner.type).toBe("button");
    expect(banner.getAttribute("data-entity-id")).toBe(gammaAnchor);
    banner.click();
    expectEvent(events, gammaAnchor);

    events.length = 0;
    const members = panel(el, "members")!;
    members.open = true;
    await el.updateComplete;
    const alpha = [
      ...members.querySelectorAll<HTMLButtonElement>("button.row"),
    ].find((row) => row.textContent?.includes("Alpha"))!;
    const alphaAnchor = "binary_sensor.dgx_spark_alpha_agent_connected";
    expect(alpha.type).toBe("button");
    expect(alpha.getAttribute("data-entity-id")).toBe(alphaAnchor);
    alpha.click();
    expectEvent(events, alphaAnchor);
  });

  it("degraded banner without an offline anchor dispatches nothing", async () => {
    const el = await render({}, makeClusterHass({ degraded: "on" }));
    const events = captureMoreInfo();
    const banner = shadow(el).querySelector<HTMLButtonElement>(
      ".banner button",
    )!;
    expect(banner.disabled).toBe(true);
    expect(banner.getAttribute("data-entity-id")).toBeNull();
    banner.click();
    expect(events).toHaveLength(0);
  });

  it("power rows open total, GPU, and CPU aggregates", async () => {
    const hass = makeClusterHass();
    const cpuPowerId = `sensor.${CP}cpu_power`;
    hass.states[cpuPowerId] = {
      entity_id: cpuPowerId,
      state: "7.5",
      attributes: {},
    };
    const entities = hass.entities as Record<string, HaEntityRegistryEntry>;
    entities[cpuPowerId] = {
      entity_id: cpuPowerId,
      platform: "jolt",
      device_id: CLUSTER_DEVICE_ID,
    };
    hass.registry.push({
      entity_id: cpuPowerId,
      platform: "jolt",
      device_id: CLUSTER_DEVICE_ID,
      unique_id: `cluster-${CLUSTER_UUID}-cpu_power`,
    });

    const el = await render({}, hass);
    const events = captureMoreInfo();
    const power = panel(el, "power")!;
    const rows = [...power.querySelectorAll<HTMLButtonElement>("button.row")];
    expect(rows.map((row) => row.getAttribute("data-entity-id"))).toEqual([
      `sensor.${CP}total_power`,
      `sensor.${CP}gpu_power`,
      cpuPowerId,
    ]);
    for (const row of rows) {
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }
  });

  it("power panel collapses when no aggregate power entity exists", async () => {
    const hass = makeClusterHass({ omitAggregates: true });
    const el = await render({}, hass);
    // No total/gpu/cpu power entities ⇒ no inert "Total power —" row and
    // no empty power panel.
    expect(panel(el, "power")).toBeNull();
  });

  it("clocks member rows open gpu_clock; selects remain usable without more-info", async () => {
    const hass = makeClusterHass({ gpuClock: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;

    const rows = [...clocks.querySelectorAll<HTMLElement>(".row")];
    expect(rows).toHaveLength(3);
    const names = ["alpha", "beta", "gamma"];
    rows.forEach((row, index) => {
      const entityId = `select.dgx_spark_${names[index]}_gpu_clock`;
      const label = row.querySelector<HTMLButtonElement>("button.rlabel")!;
      expect(label.type).toBe("button");
      expect(label.getAttribute("data-entity-id")).toBe(entityId);
      expect(row.querySelector("select")!.closest("button")).toBeNull();
      events.length = 0;
      label.click();
      expectEvent(events, entityId);
    });
    expect(clocks.querySelector("button select")).toBeNull();

    const select = clocks.querySelector<HTMLSelectElement>("select")!;
    events.length = 0;
    select.value = "672 MHz";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    select.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await el.updateComplete;
    expect(events).toHaveLength(0);
    expect(hass.calls[0]).toEqual({
      domain: "select",
      service: "select_option",
      data: {
        entity_id: "select.dgx_spark_alpha_gpu_clock",
        option: "672 MHz",
      },
    });
  });

  it("inference rows open each member server's tokens-per-second sensor", async () => {
    const el = await render({}, makeClusterHass({ inference: "first" }));
    const events = captureMoreInfo();
    const section = panel(el, "inference")!;
    section.open = true;
    await el.updateComplete;
    const rows = [
      ...section.querySelectorAll<HTMLButtonElement>(".inf-row"),
    ];
    expect(rows.map((row) => row.getAttribute("data-entity-id"))).toEqual([
      "sensor.dgx_spark_alpha_llm_ollama_11434_tokens_per_second",
      "sensor.dgx_spark_alpha_llm_vllm_8000_tokens_per_second",
    ]);
    for (const row of rows) {
      expect(row.tagName).toBe("BUTTON");
      expect(row.type).toBe("button");
      events.length = 0;
      row.click();
      expectEvent(events, row.getAttribute("data-entity-id")!);
    }
  });

  it("diagnostics per-member data-rate rows open members_data_rate", async () => {
    const hass = makeClusterHass({ dataRate: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const diag = panel(el, "diagnostics")!;
    diag.open = true;
    await el.updateComplete;
    const rows = [...diag.querySelectorAll<HTMLButtonElement>("button.row")];
    const dataRateId = `sensor.${CP}members_data_rate`;
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(row.type).toBe("button");
      expect(row.getAttribute("data-entity-id")).toBe(dataRateId);
      events.length = 0;
      row.click();
      expectEvent(events, dataRateId);
    }
  });

  it("entity-backed panel summaries open more-info without toggling", async () => {
    const hass = makeClusterHass({ dataRate: true });
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const expectations: Array<[string, string]> = [
      ["power", `sensor.${CP}total_power`],
      ["diagnostics", `sensor.${CP}members_data_rate`],
    ];
    for (const [key, entityId] of expectations) {
      const details = panel(el, key)!;
      expect(details.open, key).toBe(false);
      const button = details.querySelector<HTMLButtonElement>(
        "summary button.panel-summary-activate",
      )!;
      expect(button, key).not.toBeNull();
      expect(button.type, key).toBe("button");
      expect(button.getAttribute("data-entity-id"), key).toBe(entityId);
      events.length = 0;
      const click = new MouseEvent("click", { bubbles: true, cancelable: true });
      button.dispatchEvent(click);
      expect(click.defaultPrevented, key).toBe(true);
      expect(details.open, key).toBe(false);
      expectEvent(events, entityId);
    }
  });

  it("power summary follows the gpu_power fallback when total has no value", async () => {
    const hass = makeClusterHass();
    hass.states[`sensor.${CP}total_power`]!.state = "unavailable";
    const el = await render({}, hass);
    const events = captureMoreInfo();
    const power = panel(el, "power")!;
    const button = power.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(button.getAttribute("data-entity-id")).toBe(
      `sensor.${CP}gpu_power`,
    );
    button.click();
    expectEvent(events, `sensor.${CP}gpu_power`);
    expect(power.open).toBe(false);
  });

  it("synthetic summaries stay inert; summary toggling still works", async () => {
    const el = await render(
      {},
      makeClusterHass({ gpuClock: true, inference: "first" }),
    );
    for (const key of ["members", "clocks", "inference"]) {
      const details = panel(el, key)!;
      expect(details.querySelector(".panel-summary")?.tagName, key).toBe(
        "SPAN",
      );
      expect(details.querySelector("summary button"), key).toBeNull();
    }
    const members = panel(el, "members")!;
    members.querySelector("summary")!.click();
    await el.updateComplete;
    expect(members.open).toBe(true);
  });

  it("data-rate rows disclose the members_data_rate aggregate target", async () => {
    const hass = makeClusterHass({ dataRate: true });
    const el = await render({}, hass);
    const diag = panel(el, "diagnostics")!;
    const rows = [
      ...diag.querySelectorAll<HTMLButtonElement>(".panel-body button.row"),
    ];
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(row.getAttribute("data-entity-id")).toBe(
        `sensor.${CP}members_data_rate`,
      );
      expect(row.getAttribute("title")).toContain(
        "members_data_rate aggregate",
      );
      expect(row.getAttribute("aria-label")).toContain(
        "Open members_data_rate aggregate details for",
      );
    }
  });

  it("member rows describe the member-detail click target honestly", async () => {
    const el = await render({}, makeClusterHass({ interconnect: true }));
    const members = panel(el, "members")!;
    members.open = true;
    await el.updateComplete;
    const alpha = [
      ...members.querySelectorAll<HTMLButtonElement>("button.row"),
    ].find((row) => row.textContent?.includes("Alpha"))!;
    expect(alpha.getAttribute("title")).toContain("opens this member's details");
    expect(alpha.getAttribute("title")).not.toContain("Per-link state");
  });

  it("clocks row buttons have distinct accessible names from their selects", async () => {
    const el = await render({}, makeClusterHass({ gpuClock: true }));
    const clocks = panel(el, "clocks")!;
    clocks.open = true;
    await el.updateComplete;
    const rows = [...clocks.querySelectorAll<HTMLElement>(".row")];
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      const button = row.querySelector<HTMLButtonElement>("button.rlabel")!;
      const select = row.querySelector<HTMLSelectElement>("select")!;
      expect(button.getAttribute("aria-label")).toContain("Open details for");
      expect(select.getAttribute("aria-label")).toContain(
        "GPU clock limit",
      );
      expect(button.getAttribute("aria-label")).not.toBe(
        select.getAttribute("aria-label"),
      );
    }
  });

  it("status and banner live regions carry no focusable controls", async () => {
    const el = await render({}, makeClusterHass({ offline: 1 }));
    const statusLive = shadow(el).querySelector<HTMLElement>(
      '.status [role="status"]',
    )!;
    expect(statusLive.tagName).toBe("SPAN");
    expect(statusLive.querySelector("button, a, input, select")).toBeNull();
    expect(statusLive.textContent).toContain("2/3 active");
    const bannerLive = shadow(el).querySelector<HTMLElement>(
      '.banner [role="status"]',
    )!;
    expect(bannerLive.tagName).toBe("SPAN");
    expect(bannerLive.querySelector("button, a, input, select")).toBeNull();
    expect(bannerLive.textContent).toContain("1 offline: DGX Spark Gamma");
    expect(shadow(el).querySelector(".banner button")).not.toBeNull();
  });
});

describe("cluster header device-page navigation", () => {
  const layouts: Array<[string, Partial<JoltClusterCardConfig>]> = [
    ["left", {}],
    ["center", { header: "center" }],
  ];

  for (const [layout, config] of layouts) {
    it(`${layout}: name and media open the HA device page`, async () => {
      const el = await render(config, makeClusterHass());
      const sr = shadow(el);
      const name = sr.querySelector<HTMLButtonElement>(
        "button.name[data-device-page]",
      );
      const media = sr.querySelector<HTMLButtonElement>(
        ".hero-media-btn[data-device-page]",
      );
      expect(name, "name activation").not.toBeNull();
      expect(media, "media activation").not.toBeNull();
      expect(media!.querySelector(".icon-box")).not.toBeNull();

      for (const button of [name!, media!]) {
        expect(button.tagName).toBe("BUTTON");
        expect(button.type).toBe("button");
        expect(button.getAttribute("data-device-page")).toBe(CLUSTER_DEVICE_ID);
        expect(button.getAttribute("aria-label")).toContain(
          "Open device page",
        );
        expect(button.getAttribute("title")).toContain("Open device page");
        expect(button.tabIndex).toBe(0);
        expect(button.disabled).toBe(false);
        expect(button.querySelector("button, a, input, select")).toBeNull();
        button.focus();
        expect(sr.activeElement).toBe(button);
        const enter = new KeyboardEvent("keydown", {
          key: "Enter",
          bubbles: true,
          cancelable: true,
        });
        button.dispatchEvent(enter);
        expect(enter.defaultPrevented).toBe(false);
      }

      const moreInfo = captureMoreInfo();
      const nav = capturePageNav();
      try {
        name!.click();
        expect(nav.pushes).toEqual([
          `/config/devices/device/${CLUSTER_DEVICE_ID}`,
        ]);
        expect(nav.events).toEqual(["location-changed"]);
        nav.pushes.length = 0;
        nav.events.length = 0;

        media!.click();
        expect(nav.pushes).toEqual([
          `/config/devices/device/${CLUSTER_DEVICE_ID}`,
        ]);
        expect(nav.events).toEqual(["location-changed"]);
        expect(moreInfo).toHaveLength(0);
      } finally {
        nav.restore();
      }
    });
  }
});

describe("T44 cluster hero temperature + phase totals", () => {
  function addClusterSensor(
    hass: ReturnType<typeof makeClusterHass>,
    suffix: string,
    value: string,
    attributes: Record<string, unknown> = {},
  ): string {
    const entityId = `sensor.cluster_${suffix}`;
    hass.states[entityId] = { entity_id: entityId, state: value, attributes };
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

  function addMemberSensor(
    hass: ReturnType<typeof makeClusterHass>,
    deviceId: string,
    suffix: string,
    value: string,
  ): string {
    const entityId = `sensor.${deviceId.replace(/-/g, "_")}_${suffix}`;
    hass.states[entityId] = {
      entity_id: entityId,
      state: value,
      attributes: {},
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

  const barPct = (el: JoltClusterCard, key: string): number =>
    Number.parseInt(
      shadow(el)
        .querySelector<HTMLElement>(`.metric[data-stat="${key}"] .fill`)
        ?.style.width ?? "0",
      10,
    );

  it("cluster temperature aggregates scale by attrs or fallback and open the entity", async () => {
    const hass = makeClusterHass();
    const gpuTemp = addClusterSensor(hass, "gpu_temperature", "62.5", {
      max_temp_c: 104.8,
    });
    addClusterSensor(hass, "cpu_temperature", "55");
    const el = await render(
      { stats: "bars", gauges: ["gpu_temp", "cpu_temp"] },
      hass,
    );
    expect(barPct(el, "gpu_temp")).toBe(Math.round((62.5 / 104.8) * 100));
    expect(barPct(el, "cpu_temp")).toBe(55);
    expect(
      shadow(el)
        .querySelector<HTMLElement>('[data-stat="gpu_temp"]')
        ?.getAttribute("title"),
    ).toContain("104.8 °C aggregate limit");
    expect(
      shadow(el)
        .querySelector<HTMLElement>('[data-stat="cpu_temp"]')
        ?.getAttribute("title"),
    ).toContain("100 °C fallback");

    const events = captureMoreInfo();
    const cell = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="gpu_temp"]',
    )!;
    expect(cell.getAttribute("data-entity-id")).toBe(gpuTemp);
    cell.click();
    expect(moreInfoEntityId(events[0])).toBe(gpuTemp);
  });

  it("cluster phase gauges sum every member's phase rates and skip unknown", async () => {
    const hass = makeClusterHass({ members: 2, inference: "all" });
    addMemberSensor(
      hass,
      MEMBER_DEVICE_IDS[0],
      "llm_ollama_11434_prefill_tokens_per_second",
      "7.5",
    );
    addMemberSensor(
      hass,
      MEMBER_DEVICE_IDS[0],
      "llm_ollama_11434_decode_tokens_per_second",
      "2.5",
    );
    addMemberSensor(
      hass,
      MEMBER_DEVICE_IDS[1],
      "llm_ollama_11434_prefill_tokens_per_second",
      "1.5",
    );
    addMemberSensor(
      hass,
      MEMBER_DEVICE_IDS[1],
      "llm_ollama_11434_decode_tokens_per_second",
      "unknown",
    );
    const el = await render({ gauges: ["prefill", "decode"] }, hass);
    const prefill = shadow(el).querySelector<HTMLElement>(
      '[data-stat="prefill"]',
    )!;
    const decode = shadow(el).querySelector<HTMLElement>(
      '[data-stat="decode"]',
    )!;
    expect(prefill.textContent).toContain("9.0 tok/s");
    expect(prefill.getAttribute("title")).toBe(TIPS.prefill);
    expect(prefill.tagName).toBe("DIV");
    expect(decode.textContent).toContain("2.5 tok/s");
  });

  it("cluster phase gauges fall back to legacy combined attrs and hide without finite data", async () => {
    const legacy = await render(
      { gauges: ["prefill", "decode"] },
      makeClusterHass({ members: 2, inference: "all" }),
    );
    expect(
      shadow(legacy).querySelector('[data-stat="prefill"]')?.textContent,
    ).toContain("18.2 tok/s");
    expect(
      shadow(legacy).querySelector('[data-stat="decode"]')?.textContent,
    ).toContain("6.6 tok/s");

    const bare = await render(
      { gauges: ["prefill", "decode", "gpu_temp", "cpu_temp"] },
      makeClusterHass({ members: 1 }),
    );
    for (const key of ["prefill", "decode", "gpu_temp", "cpu_temp"]) {
      expect(shadow(bare).querySelector(`[data-stat="${key}"]`)).toBeNull();
    }
  });
});

describe("T39 cluster temperature + fan panels", () => {
  function addClusterSensor(
    hass: ReturnType<typeof makeClusterHass>,
    suffix: string,
    value: string,
    attributes: Record<string, unknown> = {},
  ): string {
    const entityId = `sensor.cluster_${suffix}`;
    hass.states[entityId] = { entity_id: entityId, state: value, attributes };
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

  const rowByText = (
    section: HTMLDetailsElement,
    text: string,
  ): HTMLButtonElement | null =>
    [
      ...section.querySelectorAll<HTMLButtonElement>("button.row"),
    ].find((row) => row.textContent?.includes(text)) ?? null;

  it("temperature panel renders medians, min–max ranges, clickable rows and max summary", async () => {
    const hass = makeClusterHass();
    const gpu = addClusterSensor(hass, "gpu_temperature", "62.2", {
      min: 55,
      max: 62.2,
    });
    const cpu = addClusterSensor(hass, "cpu_temperature", "55", {
      min: 48,
      max: 58,
    });
    const max = addClusterSensor(hass, "max_temperature", "68.4", {
      min: 58,
      max: 68.4,
    });
    const el = await render({}, hass);
    const section = panel(el, "temperature")!;
    expect(section).not.toBeNull();
    expect(section.open).toBe(false);
    // panel order: temperature rides between clocks and inference
    const keys = [
      ...shadow(el).querySelectorAll<HTMLDetailsElement>("details.panel"),
    ].map((details) => details.getAttribute("data-panel"));
    expect(keys).toEqual(["members", "power", "temperature"]);

    const gpuRow = rowByText(section, "GPU temperature")!;
    expect(gpuRow.querySelector(".rval")?.textContent?.trim()).toBe("62 °C");
    expect(gpuRow.querySelector(".sub")?.textContent?.trim()).toBe(
      "55–62 °C",
    );
    const cpuRow = rowByText(section, "CPU temperature")!;
    expect(cpuRow.querySelector(".rval")?.textContent?.trim()).toBe("55 °C");
    expect(cpuRow.querySelector(".sub")?.textContent?.trim()).toBe(
      "48–58 °C",
    );
    const maxRow = rowByText(section, "Max temperature")!;
    expect(maxRow.querySelector(".rval")?.textContent?.trim()).toBe("68 °C");
    expect(maxRow.querySelector(".sub")?.textContent?.trim()).toBe(
      "58–68 °C",
    );

    // summary = max temperature state, clickable to the max entity
    const summary = section.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(summary.textContent?.trim()).toBe("68 °C");
    expect(summary.getAttribute("data-entity-id")).toBe(max);

    const events = captureMoreInfo();
    for (const [row, entityId] of [
      [gpuRow, gpu],
      [cpuRow, cpu],
      [maxRow, max],
      [summary, max],
    ] as const) {
      events.length = 0;
      expect(row.getAttribute("data-entity-id")).toBe(entityId);
      expect(row.getAttribute("title")).toBeTruthy();
      expect(row.getAttribute("aria-label")).toBeTruthy();
      row.click();
      expect(moreInfoEntityId(events[0])).toBe(entityId);
    }
  });

  it("temperature summary falls back to GPU when max_temperature is absent", async () => {
    const hass = makeClusterHass();
    const gpu = addClusterSensor(hass, "gpu_temperature", "60", {
      min: 50,
      max: 60,
    });
    addClusterSensor(hass, "cpu_temperature", "50", { min: 45, max: 50 });
    const el = await render({}, hass);
    const summary = panel(el, "temperature")!.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(summary.textContent?.trim()).toBe("60 °C");
    expect(summary.getAttribute("data-entity-id")).toBe(gpu);
  });

  it("CPU temperature labels the SoC fallback honestly when any member source is soc", async () => {
    const hass = makeClusterHass();
    addClusterSensor(hass, "cpu_temperature", "55", {
      min: 50,
      max: 58,
      per_member: {
        "DGX Spark Alpha F1B2C001": {
          hostname: "jetson-alpha",
          value: 55,
          source: "soc",
        },
        "DGX Spark Beta F1B2C002": {
          hostname: "jetson-beta",
          value: 54,
          source: "cpu",
        },
      },
    });
    const el = await render({}, hass);
    const section = panel(el, "temperature")!;
    const cpuRow = rowByText(section, "CPU/SoC temperature")!;
    expect(cpuRow).not.toBeNull();
    expect(cpuRow.textContent).toContain("CPU/SoC temperature");
    expect(cpuRow.querySelector(".sub")?.textContent).toContain("SoC source");
    expect(cpuRow.getAttribute("title")).toContain("CPU/SoC");
  });

  it("temperature panel hides when absent/unknown or excluded", async () => {
    const bare = await render({}, makeClusterHass());
    expect(panel(bare, "temperature")).toBeNull();

    const unknownHass = makeClusterHass();
    addClusterSensor(unknownHass, "gpu_temperature", "unknown");
    const unknown = await render({}, unknownHass);
    expect(panel(unknown, "temperature")).toBeNull();

    const hass = makeClusterHass();
    addClusterSensor(hass, "gpu_temperature", "60", { min: 50, max: 60 });
    const excluded = await render({ sections: ["members"] }, hass);
    expect(panel(excluded, "temperature")).toBeNull();
    const panelsHidden = await render(
      { panels: { temperature: false } },
      hass,
    );
    expect(panel(panelsHidden, "temperature")).toBeNull();
    const included = await render({ sections: ["temperature"] }, hass);
    expect(panel(included, "temperature")).not.toBeNull();
  });

  it("fan panel renders median RPM/duty, ranges, summary and click targets", async () => {
    const hass = makeClusterHass();
    const rpm = addClusterSensor(hass, "fan_rpm", "2400", {
      min: 1800,
      max: 2400,
    });
    const percent = addClusterSensor(hass, "fan_percent", "45.2", {
      min: 30,
      max: 45.2,
    });
    const el = await render({}, hass);
    const section = panel(el, "fan")!;
    expect(section).not.toBeNull();
    const keys = [
      ...shadow(el).querySelectorAll<HTMLDetailsElement>("details.panel"),
    ].map((details) => details.getAttribute("data-panel"));
    expect(keys).toEqual(["members", "power", "fan"]);

    const rpmRow = rowByText(section, "Fan RPM")!;
    expect(rpmRow.querySelector(".rval")?.textContent?.trim()).toBe(
      "2400 RPM",
    );
    expect(rpmRow.querySelector(".sub")?.textContent?.trim()).toBe(
      "1800–2400 RPM",
    );
    const dutyRow = rowByText(section, "Fan duty")!;
    expect(dutyRow.querySelector(".rval")?.textContent?.trim()).toBe("45%");
    expect(dutyRow.querySelector(".sub")?.textContent?.trim()).toBe("30–45%");

    const summary = section.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(summary.textContent?.trim()).toBe("45%");
    expect(summary.getAttribute("data-entity-id")).toBe(percent);

    const events = captureMoreInfo();
    for (const [row, entityId] of [
      [rpmRow, rpm],
      [dutyRow, percent],
      [summary, percent],
    ] as const) {
      events.length = 0;
      expect(row.getAttribute("data-entity-id")).toBe(entityId);
      expect(row.getAttribute("title")).toBeTruthy();
      expect(row.getAttribute("aria-label")).toBeTruthy();
      row.click();
      expect(moreInfoEntityId(events[0])).toBe(entityId);
    }
  });

  it("fan summary falls back to RPM when fan_percent is absent", async () => {
    const hass = makeClusterHass();
    const rpm = addClusterSensor(hass, "fan_rpm", "2400", {
      min: 1800,
      max: 2400,
    });
    const el = await render({}, hass);
    const summary = panel(el, "fan")!.querySelector<HTMLButtonElement>(
      "summary button.panel-summary-activate",
    )!;
    expect(summary.textContent?.trim()).toBe("2400 RPM");
    expect(summary.getAttribute("data-entity-id")).toBe(rpm);
  });

  it("fan panel hides when absent/unknown or excluded", async () => {
    const bare = await render({}, makeClusterHass());
    expect(panel(bare, "fan")).toBeNull();

    const unknownHass = makeClusterHass();
    addClusterSensor(unknownHass, "fan_rpm", "unknown");
    const unknown = await render({}, unknownHass);
    expect(panel(unknown, "fan")).toBeNull();

    const hass = makeClusterHass();
    addClusterSensor(hass, "fan_rpm", "2400", { min: 1800, max: 2400 });
    const excluded = await render({ sections: ["members"] }, hass);
    expect(panel(excluded, "fan")).toBeNull();
    const panelsHidden = await render({ panels: { fan: false } }, hass);
    expect(panel(panelsHidden, "fan")).toBeNull();
    const included = await render({ sections: ["fan"] }, hass);
    expect(panel(included, "fan")).not.toBeNull();
  });

  it("fan aggregates add a fan hero gauge without disturbing panels", async () => {
    const hass = makeClusterHass();
    addClusterSensor(hass, "max_temperature", "68", {});
    addClusterSensor(hass, "fan_rpm", "2400", {});
    addClusterSensor(hass, "fan_percent", "45", {});
    const el = await render({}, hass);
    const stats = [
      ...shadow(el).querySelectorAll<HTMLElement>("[data-stat]"),
    ].map((node) => node.getAttribute("data-stat"));
    expect(stats).toEqual(["gpu", "cpu", "memory", "power", "fan"]);
    expect(panel(el, "members")).not.toBeNull();
    expect(panel(el, "power")).not.toBeNull();
    expect(panel(el, "clocks")).toBeNull();
  });

  it("fan gauge prefers duty, opens the duty aggregate and scales its ring", async () => {
    const hass = makeClusterHass();
    addClusterSensor(hass, "fan_rpm", "2400", {});
    const percent = addClusterSensor(hass, "fan_percent", "45", {});
    const el = await render({ stats: "circles", gauges: ["fan"] }, hass);
    const cell = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="fan"]',
    )!;
    expect(cell.textContent).toContain("45%");
    expect(cell.getAttribute("data-entity-id")).toBe(percent);
    expect(cell.getAttribute("title")).toContain("fan duty");
    const ring = cell.querySelector<SVGCircleElement>(".ring-value")!;
    expect(ring.getAttribute("stroke-dasharray")).toMatch(/^[1-9]/);
  });

  it("fan gauge falls back to the RPM median with an empty ring and RPM target", async () => {
    const hass = makeClusterHass();
    const rpm = addClusterSensor(hass, "fan_rpm", "2400", {});
    const el = await render({ stats: "circles", gauges: ["fan"] }, hass);
    const cell = shadow(el).querySelector<HTMLButtonElement>(
      '[data-stat="fan"]',
    )!;
    expect(cell.textContent).toContain("2400 RPM");
    expect(cell.getAttribute("title")).toBe(
      "Cluster fan RPM median across live members",
    );
    expect(cell.getAttribute("data-entity-id")).toBe(rpm);
    const ring = cell.querySelector<SVGCircleElement>(".ring-value")!;
    expect(ring.getAttribute("stroke-dasharray")?.startsWith("0.00 ")).toBe(true);

    const events = captureMoreInfo();
    cell.click();
    expect(moreInfoEntityId(events[0])).toBe(rpm);
  });

  it("fan gauge shows an em dash when the aggregate entities exist but have no finite reading", async () => {
    const hass = makeClusterHass();
    const percent = addClusterSensor(hass, "fan_percent", "unknown", {});
    const el = await render({ stats: "chips", gauges: ["fan"] }, hass);
    const cell = shadow(el).querySelector<HTMLElement>('[data-stat="fan"]')!;
    expect(cell.textContent).toContain("—");
    expect(cell.getAttribute("data-entity-id")).toBe(percent);
    expect(cell.getAttribute("title")).toBe(
      "Cluster fan aggregate is unavailable",
    );
  });
});
