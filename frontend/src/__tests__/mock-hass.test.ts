import { describe, expect, it } from "vitest";
import { makeHass } from "./mock-hass";

interface LifetimeStats {
  prompt?: unknown;
  completion?: unknown;
  cached?: unknown;
  total?: unknown;
}

interface ModelStats {
  lifetime?: LifetimeStats;
}

describe("mock-hass inference fixture invariants", () => {
  it.each([true, "pre-sweep"] as const)(
    "model lifetime counters satisfy cached <= prompt and total = prompt + completion (%s)",
    (inference) => {
      const hass = makeHass({ inference });
      let checked = 0;
      for (const state of Object.values(hass.states)) {
        const models = state.attributes["models"];
        if (models === null || typeof models !== "object") continue;
        for (const stats of Object.values(
          models as Record<string, ModelStats>,
        )) {
          const life = stats.lifetime;
          if (life === undefined) continue;
          const { prompt, completion, cached, total } = life;
          expect(typeof prompt).toBe("number");
          expect(typeof completion).toBe("number");
          expect(typeof cached).toBe("number");
          expect(typeof total).toBe("number");
          expect(cached as number).toBeLessThanOrEqual(prompt as number);
          expect(total as number).toBe(
            (prompt as number) + (completion as number),
          );
          checked += 1;
        }
      }
      expect(checked).toBeGreaterThan(0);
    },
  );
});
