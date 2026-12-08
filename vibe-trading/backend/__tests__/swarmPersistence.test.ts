import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createSessionRouter } from "../routes/sessionRoutes.ts";
import { __resetEntityPersistenceForTest } from "../services/entityPersistence.ts";
import {
  __resetSessionCacheForTest,
  createSwarmRun,
  getSwarmRun,
  hydrateSwarmRunsFromCore,
} from "../services/geminiAgent.ts";
import { llmSettingsState, setProviderApiKey } from "../services/state.ts";

// Spec 0007 P3 Task 5: swarm runs persist in core; after a restart the run
// rehydrates and `retry?resume=true` continues from stored stage state
// without re-running completed tasks.

const realFetch = globalThis.fetch;
const savedEnv = { key: process.env.OPENROUTER_API_KEY };

interface StoredEntity {
  data: Record<string, unknown>;
  revision: number;
}
const store = new Map<string, StoredEntity>();
let chatCalls = 0;
let failOnCall = -1;

function installMocks() {
  process.env.CORE_API_URL = "http://core.test";
  store.clear();
  chatCalls = 0;
  failOnCall = -1;
  __resetEntityPersistenceForTest();
  __resetSessionCacheForTest();
  llmSettingsState.provider = "openrouter";
  llmSettingsState.base_url = "http://or.test";
  llmSettingsState.model_name = "test-model";
  setProviderApiKey("openrouter", "sk-test-or-key");

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    if (u.includes("/chat/completions")) {
      chatCalls += 1;
      if (chatCalls === failOnCall) return json({ error: "boom" }, 500);
      return json({
        choices: [
          {
            message: { content: `output-${chatCalls}`, role: "assistant" },
            finish_reason: "stop",
          },
        ],
      });
    }
    const match = u.match(/\/api\/agent\/entities\/swarm_run(?:\/([^/?]+))?/);
    if (!match) return json({}, 404);
    const entityId = match[1];
    if (!entityId && (init?.method ?? "GET") === "GET") {
      return json(
        [...store.entries()].map(([id, e]) => ({
          kind: "swarm_run",
          entity_id: id,
          data: e.data,
          revision: e.revision,
        })),
      );
    }
    if (!entityId) return json({}, 404);
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      const existing = store.get(entityId);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(entityId, { data: body.data, revision });
      return json({ kind: "swarm_run", entity_id: entityId, revision });
    }
    const existing = store.get(entityId);
    if (!existing) return json({ detail: "no entity" }, 404);
    return json({ kind: "swarm_run", entity_id: entityId, data: existing.data, revision: existing.revision });
  }) as typeof fetch;
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  __resetSessionCacheForTest();
  if (savedEnv.key === undefined) delete process.env.OPENROUTER_API_KEY;
  else process.env.OPENROUTER_API_KEY = savedEnv.key;
});

test("a failed swarm run restarts and resumes without re-running completed tasks", async () => {
  installMocks();
  failOnCall = 2; // task 1 succeeds, task 2 fails -> run failed

  const { id } = createSwarmRun("Quant Swarm", { universe: "NIFTY" });
  await waitFor(() => getSwarmRun(id)?.status === "failed", "first attempt failed");
  await waitFor(() => store.has(id), "run persisted");
  const firstTask = getSwarmRun(id)!.tasks[0] as { status: string; output: string };
  assert.equal(firstTask.status, "completed");
  assert.equal(firstTask.output, "output-1");
  assert.equal(chatCalls, 2);

  // Restart: memory gone, core hydrates the run as failed/resumable.
  __resetSessionCacheForTest();
  assert.equal(getSwarmRun(id), null);
  assert.equal(await hydrateSwarmRunsFromCore(), 1);
  const restored = getSwarmRun(id)!;
  assert.equal(restored.status, "failed");
  assert.equal((restored.tasks[0] as { output: string }).output, "output-1");

  // Resume via the real route: same id, completed task not re-run.
  failOnCall = -1;
  const callsBefore = chatCalls;
  const app = express();
  app.use(express.json());
  app.use(createSessionRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    const res = await realFetch(`${base}/swarm/runs/${id}/retry?resume=true`, { method: "POST" });
    assert.equal(res.status, 200);
    const body = (await res.json()) as { id: string; status: string };
    assert.equal(body.id, id);
  } finally {
    server.close();
  }

  await waitFor(() => getSwarmRun(id)?.status === "completed", "resumed run completed");
  const done = getSwarmRun(id)!;
  assert.equal((done.tasks[0] as { output: string }).output, "output-1");
  assert.equal(chatCalls - callsBefore, 2, "only the two unfinished tasks re-ran");
  await waitFor(
    () => (store.get(id)?.data.status as string) === "completed",
    "resumed completion persisted",
  );
});
