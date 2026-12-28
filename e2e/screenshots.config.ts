import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright config for the documentation screenshot generator
 * (`scripts/screenshots.sh` → `tests/screenshots.spec.ts`).
 *
 * Same auth model as the main suite: `dev/prepare.py` seeded
 * `playwright/.auth/{hass,stack}.json`; `global-setup.ts` fails fast when
 * the dev stack is down. Differences from the suite config:
 *
 *  - `deviceScaleFactor: 2` — every shot lands retina; docs embed at half
 *    size via the `width` attribute (GitHub keeps it, drops styles).
 *  - larger viewport — the UI shots (device page / options + config-flow
 *    dialogs) frame real HA chrome, they need the room.
 *  - one spec, one worker — the run is a sequential studio session, not a
 *    suite; parallel pages would fight over the same probe mounts.
 */
export default defineConfig({
  testDir: "./tests",
  testMatch: "**/screenshots.spec.ts",
  globalSetup: "./global-setup.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 1_800_000,
  expect: { timeout: 20_000 },
  reporter: [["list"]],
  outputDir: "../docs/assets/.shots-workdir",
  use: {
    ...devices["Desktop Chrome"],
    deviceScaleFactor: 2,
    viewport: { width: 1440, height: 1000 },
    baseURL: process.env.E2E_HA_BASE ?? "http://localhost:8123",
    storageState: "playwright/.auth/hass.json",
    navigationTimeout: 30_000,
    screenshot: "off",
    trace: "off",
  },
});
