/**
 * e2e helpers: the stack manifest written by `dev/prepare.py` + tiny
 * REST helpers ("backend truth" per the research — API for data, UI for
 * rendering).
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

export interface StackInfo {
  hassUrl: string;
  username: string;
  password: string;
  llat: string;
  /** Resolved entity ids, keyed by role (cpu / agentConnected / update). */
  entityIds: Record<string, string>;
  dashboardUrl: string;
  cardResourceUrl: string;
}

export interface HassState {
  entity_id: string;
  state: string;
  attributes: Record<string, unknown>;
}

const here = dirname(fileURLToPath(import.meta.url));

export function stackManifestPath(): string {
  return (
    process.env.E2E_STACK_MANIFEST ?? resolve(here, "../playwright/.auth/stack.json")
  );
}

export function loadStack(): StackInfo {
  const raw = readFileSync(stackManifestPath(), "utf8");
  const stack = JSON.parse(raw) as StackInfo;
  if (!stack.hassUrl || !stack.llat) {
    throw new Error(
      "stack manifest incomplete — run `python3 dev/prepare.py` against the dev stack first",
    );
  }
  return stack;
}

export async function haFetch(
  stack: StackInfo,
  path: string,
  init?: RequestInit,
): Promise<Response> {
  return fetch(`${stack.hassUrl}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${stack.llat}`,
      ...(init?.headers ?? {}),
    },
  });
}

export async function haState(stack: StackInfo, entityId: string): Promise<HassState> {
  const res = await haFetch(stack, `/api/states/${encodeURIComponent(entityId)}`);
  if (res.status !== 200) {
    throw new Error(`GET /api/states/${entityId} -> HTTP ${res.status}`);
  }
  return (await res.json()) as HassState;
}

export async function haStates(stack: StackInfo): Promise<HassState[]> {
  const res = await haFetch(stack, "/api/states");
  if (res.status !== 200) {
    throw new Error(`GET /api/states -> HTTP ${res.status}`);
  }
  return (await res.json()) as HassState[];
}

/** Poll a predicate over REST until true (or timeout). */
export async function pollUntil(
  fn: () => Promise<boolean>,
  { timeoutMs = 30_000, intervalMs = 1_000, description = "condition" } = {},
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  let last = false;
  while (Date.now() < deadline) {
    last = await fn();
    if (last) return;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  throw new Error(`timed out waiting for ${description}`);
}