import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright config for the disposable HA dev stack.
 *
 * Auth model (research-verified): `dev/prepare.py` mints a long-lived
 * access token and writes `playwright/.auth/hass.json` as a storageState
 * whose localStorage carries `hassTokens` (LLAT AuthData shape) at the
 * EXACT origin — a mismatched origin makes the frontend treat tokens as
 * foreign and bounce to the login page.
 *
 * Two projects:
 *  - "chromium": the main suite, storageState-seeded (fast, no login UI).
 *  - "login":   the login leg only — fresh context, real OAuth path.
 *
 * The agent-down scenario (`@slow`) mutates the stack via docker compose,
 * so it is excluded from `npm test` and run explicitly (`npm run test:slow`).
 */
const haBase = process.env.E2E_HA_BASE ?? "http://localhost:8123";

export default defineConfig({
  testDir: "./tests",
  globalSetup: "./global-setup.ts",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 2 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [
    ["list"],
    ["html", { outputFolder: "playwright-report", open: "never" }],
  ],
  use: {
    baseURL: haBase,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    navigationTimeout: 30_000,
  },
  projects: [
    {
      name: "chromium",
      testIgnore: "**/login.spec.ts",
      use: {
        ...devices["Desktop Chrome"],
        storageState: "playwright/.auth/hass.json",
      },
    },
    {
      name: "login",
      testMatch: "**/login.spec.ts",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});