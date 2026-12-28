/**
 * RegistryBindingController unit tests: the once-per-connection guard, the
 * refetch-on-flip, the stale-generation race, and the failure retry — the
 * load-bearing anti-spam semantics of the b11 registry binding.
 */

import { describe, expect, it, vi } from "vitest";
import type { ReactiveElement } from "lit";
import { RegistryBindingController } from "../registry-binding";
import { makeHass } from "./mock-hass";
import type { MockHass } from "./mock-hass";
import type { HaEntityRegistryEntry, HassLike } from "../types";

/** Minimal host surface the controller touches; lifecycle driven by hand. */
class FakeHost {
  hass: HassLike | undefined;
  requestUpdate = vi.fn();
  addController(): void {}
}

function makeController(): {
  host: FakeHost;
  controller: RegistryBindingController;
} {
  const host = new FakeHost();
  const controller = new RegistryBindingController(
    host as unknown as ReactiveElement,
    () => host.hass,
  );
  return { host, controller };
}

/** One macrotask: drains the entire fetch promise chain. */
const flush = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

const registryCalls = (mock: MockHass): number =>
  mock.ws.filter((call) => call.type === "config/entity_registry/list").length;

describe("RegistryBindingController", () => {
  it("fetches once per connection across repeated updates", async () => {
    const base = makeHass();
    const { host, controller } = makeController();
    host.hass = { ...base, connection: {} };

    for (let i = 0; i < 5; i++) controller.hostUpdate();
    await flush();

    expect(registryCalls(base)).toBe(1);
    expect(controller.registry).toBeDefined();
    expect(host.requestUpdate).toHaveBeenCalledTimes(1);
  });

  it("refetches when the connection object changes", async () => {
    const base = makeHass();
    const { host, controller } = makeController();

    host.hass = { ...base, connection: { id: "a" } };
    controller.hostUpdate();
    await flush();
    const first = controller.registry;
    expect(first).toBeDefined();

    host.hass = { ...base, connection: { id: "b" } };
    controller.hostUpdate();
    await flush();

    expect(registryCalls(base)).toBe(2);
    expect(controller.registry).toBeDefined();
    expect(controller.registry).not.toBe(first); // fresh fetch, not a memo
  });

  it("keeps only the newest connection's result (stale-generation race)", async () => {
    const base = makeHass();
    const { host, controller } = makeController();

    // Connection A: resolve manually, AFTER B already landed.
    let resolveSlow!: (entries: unknown) => void;
    const slowEntries = [{ entity_id: "sensor.slow", unique_id: "slow" }];
    host.hass = {
      ...base,
      connection: { id: "a" },
      callWS: () =>
        new Promise((resolve) => {
          resolveSlow = resolve;
        }),
    };
    controller.hostUpdate();

    // Connection B: plain mock fetch, resolves on its own.
    const fastEntries = [{ entity_id: "sensor.fast", unique_id: "fast" }];
    const fast: HassLike = {
      ...base,
      connection: { id: "b" },
      callWS: async () =>
        fastEntries as unknown as HaEntityRegistryEntry[],
    };
    host.hass = fast;
    controller.hostUpdate();
    await flush();

    expect(controller.registry).toBe(fastEntries);
    expect(host.requestUpdate).toHaveBeenCalledTimes(1);

    // A lands late — must not overwrite B.
    resolveSlow(slowEntries);
    await flush();

    expect(controller.registry).toBe(fastEntries);
    expect(host.requestUpdate).toHaveBeenCalledTimes(1);
  });

  it("retries a failed fetch on the next update, then binds", async () => {
    const base = makeHass();
    const ok = [{ entity_id: "sensor.ok", unique_id: "dev-1-cpu_utilization" }];
    let calls = 0;
    const hass: HassLike = {
      ...base,
      connection: {},
      callWS: async () => {
        calls += 1;
        if (calls === 1) throw new Error("transient ws flake");
        return ok as unknown as HaEntityRegistryEntry[];
      },
    };
    const { host, controller } = makeController();
    host.hass = hass;

    controller.hostUpdate();
    await flush();
    expect(controller.registry).toBeUndefined(); // degraded, not stuck

    controller.hostUpdate(); // any later update — state-push cadence
    await flush();
    expect(calls).toBe(2);
    expect(controller.registry).toBe(ok);
    expect(host.requestUpdate).toHaveBeenCalledTimes(1);
  });

  it("pins the fallback (no retry churn) when hass has no callWS", async () => {
    const base = makeHass();
    const { host, controller } = makeController();
    host.hass = { ...base, connection: {}, callWS: undefined };

    for (let i = 0; i < 3; i++) controller.hostUpdate();
    await flush();

    expect(controller.registry).toBeUndefined();
    expect(host.requestUpdate).not.toHaveBeenCalled();
  });

  it("does nothing while the host has no hass yet", () => {
    const { host, controller } = makeController();
    expect(() => controller.hostUpdate()).not.toThrow();
    expect(host.requestUpdate).not.toHaveBeenCalled();
  });
});
