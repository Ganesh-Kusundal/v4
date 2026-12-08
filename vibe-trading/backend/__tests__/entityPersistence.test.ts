import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { EntityPersistenceClient } from "../services/entityPersistence.ts";

const realFetch = globalThis.fetch;
let mode: "down" | "up" | "drop-once" = "up";
let droppedOnceApplied = false;
const store = new Map<string, { data: Record<string, unknown>; revision: number }>();
const putCalls: Array<{ key: string; revision: number | null }> = [];

function installMock() {
  mode = "up";
  droppedOnceApplied = false;
  store.clear();
  putCalls.length = 0;
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    if (mode === "down") return json({ detail: "down" }, 503);
    const match = u.match(/\/api\/agent\/entities\/([^/]+)\/([^/?]+)/);
    if (!match) return json({}, 404);
    const key = `${match[1]}:${match[2]}`;
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      putCalls.push({ key, revision: body.revision });
      if (mode === "drop-once" && !droppedOnceApplied) {
        droppedOnceApplied = true;
        store.set(key, { data: body.data, revision: 1 });
        throw new Error("response lost");
      }
      const existing = store.get(key);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(key, { data: body.data, revision });
      return json({ revision });
    }
    if ((init?.method ?? "GET") === "DELETE") {
      store.delete(key);
      return new Response(null, { status: 204 });
    }
    const existing = store.get(key);
    if (!existing) return json({ detail: "no entity" }, 404);
    return json({ data: existing.data, revision: existing.revision });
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

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

test("a failed write stays queued and degraded, then flushes when core returns", async () => {
  installMock();
  const client = new EntityPersistenceClient({ retryMs: 5 });
  mode = "down";
  client.enqueuePut("settings", "llm", { model: "a" });
  await client.flush();
  assert.equal(client.isDegraded(), true);
  assert.equal(client.pendingCount(), 1);

  mode = "up";
  await client.flush();
  assert.equal(client.isDegraded(), false);
  assert.equal(client.pendingCount(), 0);
  assert.deepEqual(store.get("settings:llm")?.data, { model: "a" });
  assert.equal(store.get("settings:llm")?.revision, 1);
});

test("repeated writes to one entity coalesce to the latest payload", async () => {
  installMock();
  const client = new EntityPersistenceClient({ retryMs: 5 });
  mode = "down";
  client.enqueuePut("settings", "llm", { model: "a" });
  await client.flush();
  client.enqueuePut("settings", "llm", { model: "b" });
  assert.equal(client.pendingCount(), 1);

  mode = "up";
  await waitFor(() => store.has("settings:llm"), "coalesced write flushed");
  assert.deepEqual(store.get("settings:llm")?.data, { model: "b" });
  assert.equal(store.get("settings:llm")?.revision, 1);
});

test("overflow drops the oldest queued op and counts it", async () => {
  installMock();
  const client = new EntityPersistenceClient({ maxQueue: 2, retryMs: 5 });
  mode = "down";
  client.enqueuePut("settings", "a", { v: "a" });
  await client.flush();
  client.enqueuePut("settings", "b", { v: "b" });
  client.enqueuePut("settings", "c", { v: "c" });
  assert.equal(client.droppedCount(), 1);
  assert.equal(client.pendingCount(), 2);

  mode = "up";
  await waitFor(() => store.has("settings:c"), "surviving writes flushed");
  assert.equal(store.has("settings:a"), false);
  assert.equal(store.has("settings:b"), true);
  assert.equal(store.has("settings:c"), true);
});

test("a lost success response does not double-apply on retry", async () => {
  installMock();
  const client = new EntityPersistenceClient({ retryMs: 5 });
  mode = "drop-once";
  client.enqueuePut("settings", "llm", { model: "a" });
  await waitFor(() => client.revisionFor("settings", "llm") === 1, "retry reconciled via conflict");
  assert.equal(store.get("settings:llm")?.revision, 1);
  assert.deepEqual(store.get("settings:llm")?.data, { model: "a" });

  mode = "up";
  client.enqueuePut("settings", "llm", { model: "b" });
  await waitFor(() => store.get("settings:llm")?.revision === 2, "next write applied once");
  assert.deepEqual(store.get("settings:llm")?.data, { model: "b" });
});
