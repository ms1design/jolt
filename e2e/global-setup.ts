import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

/**
 * Global setup: validate that `dev/prepare.py` already prepared the stack
 * (it owns onboarding, the LLAT mint, and the storageState write — those
 * steps need the seeded `.storage/onboarding`, so they cannot run after
 * first boot), then fail fast with an actionable message instead of letting
 * every spec die on a redirect-to-login.
 */
async function globalSetup(): Promise<void> {
  const here = dirname(fileURLToPath(import.meta.url));
  const authDir = resolve(here, "playwright/.auth");
  const stackPath = resolve(authDir, "stack.json");
  const statePath = resolve(authDir, "hass.json");
  if (!existsSync(stackPath) || !existsSync(statePath)) {
    throw new Error(
      "dev stack not prepared — run:\n" +
        "  python3 dev/prepare.py --fresh   (stack DOWN)\n" +
        "  docker compose -f dev/docker-compose.yml up -d\n" +
        "  python3 dev/prepare.py",
    );
  }
  const stack = JSON.parse(readFileSync(stackPath, "utf8")) as {
    hassUrl: string;
    llat: string;
  };
  // Stage-1 readiness: frontend up.
  const manifest = await fetch(`${stack.hassUrl}/manifest.json`);
  if (!manifest.ok) {
    throw new Error(`HA not reachable at ${stack.hassUrl} (manifest.json -> ${manifest.status})`);
  }
  // Stage-2 truth: the API answers with the stored LLAT (proves RUNNING + token).
  const api = await fetch(`${stack.hassUrl}/api/`, {
    headers: { Authorization: `Bearer ${stack.llat}` },
  });
  if (api.status !== 200) {
    throw new Error(`stack LLAT stale or HA not running (/api/ -> ${api.status}) — re-run dev/prepare.py`);
  }
}

export default globalSetup;