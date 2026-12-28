import { expect, test } from "@playwright/test";
import { loadStack } from "../helpers/stack";

/**
 * The login leg: a fresh context (NO storageState — the "login"
 * project) walks the real OAuth path: `/` redirects to the authorize page,
 * credentials are submitted, and the main app lands.
 *
 * authorize.html DOM (empirically verified): ha-auth-form with
 * `input[name="username"]` / `input[name="password"]` and no native button —
 * the form submits on Enter.
 */
const stack = loadStack();

test("login lands on the dashboard", async ({ page }) => {
  await page.goto("/");
  // Unauthenticated same-origin visit => frontend bounces to authorize.html.
  await page.waitForURL(/\/auth\/authorize/, { timeout: 20_000 });

  await page.fill('input[name="username"]', stack.username);
  await page.fill('input[name="password"]', stack.password);
  await page.press('input[name="password"]', "Enter");

  // After the token exchange the frontend connects and renders the app shell.
  await expect(page).not.toHaveURL(/authorize/, { timeout: 30_000 });
  await expect(page.locator("home-assistant")).toBeVisible({ timeout: 30_000 });
});