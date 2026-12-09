import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import {
  __resetEntityPersistenceForTest,
  entityPersistence,
} from "../services/entityPersistence.ts";
import { pixelOfficeState } from "../services/state.ts";
import {
  hydratePixelOfficeFromCore,
  persistPixelOffice,
} from "../services/pixelPersistence.ts";

// Task 9: the pixel-office board persists in core (`pixel_office` kind,
// single entity `board` holding {agents, tasks}) and rehydrates after a
// restart. On a CAS conflict the remote board wins.

const realFetch = globalThis.fetch;
const seedBoard = JSON.stringify({
  agents: pixelOfficeState.agents,
  tasks: pixelOfficeState.tasks,
});

interface StoredEntity {
  data: Record<string, unknown>;
  revision: number;
}
const store = new Map<string, StoredEntity>();

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  store.clear();
  __resetEntityPersistenceForTest();
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    const match = u.match(/\/api\/agent\/entities\/([^/]+)(?:\/([^/?]+))?/);
    if (!match) return json({}, 404);
    const [, kind, entityId] = match;
    const keyOf = (id: string) => `${kind}:${id}`;
    if (!entityId && (init?.method ?? "GET") === "GET") {
      return json(
        [...store.entries()]
          .filter(([k]) => k.startsWith(`${kind}:`))
          .map(([k, e]) => ({ kind, entity_id: k.slice(kind.length + 1), data: e.data, revision: e.revision })),
      );
    }
    if (!entityId) return json({}, 404);
    const key = keyOf(entityId);
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      const existing = store.get(key);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(key, { data: body.data, revision });
      return json({ kind, entity_id: entityId, revision });
    }
    if ((init?.method ?? "GET") === "DELETE") {
      store.delete(key);
      return new Response(null, { status: 204 });
    }
    const existing = store.get(key);
    if (!existing) return json({ detail: "no entity" }, 404);
    return json({ kind, entity_id: entityId, data: existing.data, revision: existing.revision });
  }) as typeof fetch;
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

function restoreSeedBoard(): void {
  const seed = JSON.parse(seedBoard) as {
    agents: typeof pixelOfficeState.agents;
    tasks: typeof pixelOfficeState.tasks;
  };
  pixelOfficeState.agents.length = 0;
  pixelOfficeState.agents.push(...seed.agents);
  pixelOfficeState.tasks.length = 0;
  pixelOfficeState.tasks.push(...seed.tasks);
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  restoreSeedBoard();
});

const fixtureAgent = {
  id: "alpha_scout",
  name: "Fixture Scout",
  role: "Research",
  color: "#a855f7",
  rank: "Operator" as const,
  load: 0,
};

test("pixel-office action mutations persist the board to core", async () => {
  installCoreMock();
  pixelOfficeState.agents.push({ ...fixtureAgent });
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    const res = await realFetch(`${base}/api/pixel-office/actions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        action: "create",
        arguments: { title: "Persisted Task", assigned_to: "alpha_scout" },
      }),
    });
    assert.equal(res.status, 200);
    await waitFor(
      () =>
        (store.get("pixel_office:board")?.data.tasks as Array<{ title: string }>)?.some(
          (t) => t.title === "Persisted Task",
        ) ?? false,
      "created task persisted in board entity",
    );
    const board = store.get("pixel_office:board")?.data as {
      agents: unknown[];
      tasks: unknown[];
    };
    assert.ok(Array.isArray(board.agents) && board.agents.length > 0);
    assert.ok(Array.isArray(board.tasks) && board.tasks.length > 0);
  } finally {
    server.close();
  }
});

test("hydrate restores agents and tasks from core after a restart", async () => {
  installCoreMock();
  pixelOfficeState.agents.push({ ...fixtureAgent });
  pixelOfficeState.tasks.unshift({
    id: "task_hydrate",
    title: "Hydrated Task",
    description: "",
    priority: "normal",
    assigned_to: "alpha_scout",
    status: "assigned",
    result: "",
  });
  persistPixelOffice();
  await waitFor(() => store.has("pixel_office:board"), "board persisted");

  // Simulate restart: wipe the board, then hydrate from core.
  pixelOfficeState.agents.length = 0;
  pixelOfficeState.tasks.length = 0;
  const loaded = await hydratePixelOfficeFromCore();
  assert.ok(loaded >= 1);
  assert.ok(pixelOfficeState.agents.length > 0, "agents rehydrated");
  assert.ok(
    pixelOfficeState.tasks.some((t) => t.id === "task_hydrate"),
    "tasks rehydrated",
  );
});

test("hydrate keeps the local board when core is empty", async () => {
  installCoreMock();
  pixelOfficeState.agents.push({ ...fixtureAgent });
  pixelOfficeState.tasks.push({
    id: "task_local",
    title: "Local Task",
    description: "",
    priority: "normal",
    assigned_to: "alpha_scout",
    status: "queued",
    result: "",
  });
  assert.equal(await hydratePixelOfficeFromCore(), 0);
  assert.ok(pixelOfficeState.agents.length > 0);
  assert.ok(pixelOfficeState.tasks.length > 0);
});

test("a CAS conflict adopts the remote board", async () => {
  installCoreMock();
  persistPixelOffice();
  await waitFor(() => store.has("pixel_office:board"), "initial put");
  assert.equal(store.get("pixel_office:board")?.revision, 1);

  // Another writer moved the board to revision 2 with different data.
  store.set("pixel_office:board", {
    data: {
      agents: [{ id: "remote_agent", name: "Remote", role: "Remote", color: "#000", rank: "Lead", load: 0 }],
      tasks: [{ id: "remote_task", title: "Remote Task", description: "", priority: "low", assigned_to: null, status: "queued", result: "" }],
    },
    revision: 2,
  });

  pixelOfficeState.tasks.unshift({
    id: "task_local_v2",
    title: "Local v2",
    description: "",
    priority: "high",
    assigned_to: null,
    status: "queued",
    result: "",
  });
  persistPixelOffice();
  await waitFor(
    () => pixelOfficeState.tasks.some((t) => t.id === "remote_task"),
    "conflict handler adopted remote board",
  );
  assert.ok(!pixelOfficeState.tasks.some((t) => t.id === "task_local_v2"));
  assert.equal(store.get("pixel_office:board")?.revision, 2);
});
