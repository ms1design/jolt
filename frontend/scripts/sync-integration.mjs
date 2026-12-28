// Copies the built card bundle into the integration folder so the
// Marketplace install (integration-only, BYO-frontend) ships and serves it.
/* global console */
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const src = resolve(here, "..", "dist", "jolt-ha-card.js");
const dest = resolve(
  here,
  "..",
  "..",
  "custom_components",
  "jolt",
  "www",
  "jolt-ha-card.js",
);
mkdirSync(dirname(dest), { recursive: true });
copyFileSync(src, dest);
console.log(`synced ${dest}`);
