import { execFileSync } from "node:child_process";
import { test } from "@playwright/test";
import { haState, loadStack, pollUntil } from "../helpers/stack";

/**
 * Agent-down scenario (@slow, excluded from `npm test`): the test toggles
 * the compose `agent` service itself, then asserts the availability
 * semantics end-to-end:
 *
 *  - `binary_sensor.*_agent_connected` flips to "off" — that binary sensor
 *    IS the availability signal (always-available by design);
 *  - the telemetry sensors go "unavailable" once the coordinator's
 *    3×interval window expires;
 *  - restarting the agent recovers both.
 *
 * Decision (ticket: "decide, document"): the docker toggle lives HERE, in a
 * dedicated spec behind `npm run test:slow`, instead of inside the default
 * suite — the fast run must never mutate the shared stack. Requirements:
 * docker CLI + compose on the machine running the tests, same project name
 * (`E2E_COMPOSE_PROJECT`, default `jetson-dev`) and compose file
 * (`E2E_COMPOSE_FILE`, default `../dev/docker-compose.yml` relative to e2e/).
 */
const stack = loadStack();

const composeFile = process.env.E2E_COMPOSE_FILE ?? "../dev/docker-compose.yml";
// compose project: jolt-dev (renamed from jetson-dev; compose name +
// container names). The rename takes the NEXT \`up -d\` — against the still
// running jetson-dev stack, pass E2E_COMPOSE_PROJECT=jetson-dev once.
const project = process.env.E2E_COMPOSE_PROJECT ?? "jolt-dev";

function compose(...args: string[]): void {
  execFileSync("docker", ["compose", "-f", composeFile, "-p", project, ...args], {
    stdio: "pipe",
    timeout: 180_000,
  });
}

test("agent down flips connectivity, entities unavailable; restart recovers @slow", async () => {
  test.setTimeout(300_000);
  const connected = stack.entityIds.agentConnected;
  const cpu = stack.entityIds.cpu;

  compose("stop", "agent");
  try {
    await pollUntil(
      async () => (await haState(stack, connected)).state === "off",
      { timeoutMs: 90_000, description: "agent_connected -> off" },
    );
    await pollUntil(
      async () => (await haState(stack, cpu)).state === "unavailable",
      { timeoutMs: 90_000, description: "cpu sensor -> unavailable" },
    );
  } finally {
    compose("start", "agent");
  }

  await pollUntil(
    async () => (await haState(stack, connected)).state === "on",
    { timeoutMs: 150_000, description: "agent_connected -> on after restart" },
  );
  await pollUntil(
    async () => {
      const state = (await haState(stack, cpu)).state;
      // Recovered = a finite telemetry value again (the spark provider
      // serves real host CPU in a generic Linux container — not a fixed
      // stub zero), i.e. no longer "unavailable".
      return state !== "unavailable" && Number.isFinite(Number(state));
    },
    { timeoutMs: 90_000, description: "cpu sensor recovers" },
  );
});