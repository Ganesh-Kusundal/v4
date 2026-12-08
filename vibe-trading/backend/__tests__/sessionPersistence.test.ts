import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import {
  __resetSessionCacheForTest,
  attachSessionSse,
  cancelSessionRun,
  createSession,
  deleteSession,
  getSession,
  hydrateSessionsFromCore,
  listSessions,
  persistSessionById,
  renameSession,
} from "../services/geminiAgent.ts";

// Spec 0007 P3: the in-memory session map is a cache over the core agent
// entity store. This suite pins write-through, revision chaining, restart
// hydration and SSE re-attach after a restart against a fake core.

const realFetch = globalThis.fetch;

interface StoredEntity {
  data: Record<string, unknown>;
  revision: number;
}

const store = new Map<string, StoredEntity>();
const putBodies: Array<{ entityId: string; revision: number | null }> = [];

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  store.clear();
  putBodies.length = 0;

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    const match = url.match(/\/api\/agent\/entities\/chat_session(?:\/([^/?]+))?/);
    if (!match) return new Response("{}", { status: 404 });
    const entityId = match[1];
    const method = init?.method ?? "GET";

    if (!entityId && method === "GET") {
      return json(
        [...store.entries()].map(([id, e]) => ({
          kind: "chat_session",
          entity_id: id,
          data: e.data,
          revision: e.revision,
        })),
      );
    }
    if (method === "PUT" && entityId) {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      putBodies.push({ entityId, revision: body.revision });
      const existing = store.get(entityId);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json(
          { detail: { message: "stale revision", stored_revision: existing?.revision ?? 0 } },
          409,
        );
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(entityId, { data: body.data, revision });
      return json({ kind: "chat_session", entity_id: entityId, revision });
    }
    if (method === "DELETE" && entityId) {
      store.delete(entityId);
      return new Response(null, { status: 204 });
    }
    const existing = entityId ? store.get(entityId) : undefined;
    if (!existing) return json({ detail: "no entity" }, 404);
    return json({
      kind: "chat_session",
      entity_id: entityId,
      data: existing.data,
      revision: existing.revision,
    });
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

function fakeSseRes() {
  const writes: string[] = [];
  let close: (() => void) | null = null;
  const res = {
    writes,
    setTimeout() {},
    setHeader() {},
    flushHeaders() {},
    write(chunk: string) {
      writes.push(chunk);
      return true;
    },
    on(event: string, cb: () => void) {
      if (event === "close") close = cb;
      return res;
    },
    close() {
      close?.();
    },
  };
  return res;
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetSessionCacheForTest();
});

test("session mutations write through with chained revisions", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("first");
  await waitFor(() => store.size === 1, "create persisted");
  assert.equal(putBodies[0]?.revision, null);

  renameSession(session_id, "renamed");
  await waitFor(() => store.get(session_id)?.revision === 2, "rename revision 2");
  assert.equal(putBodies.at(-1)?.revision, 1);
  assert.equal((store.get(session_id)?.data.title as string), "renamed");
});

test("a restart rehydrates sessions and goals from core", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("persisted");
  const s = getSession(session_id);
  assert.ok(s);
  s.messages.push({
    message_id: "m1",
    session_id,
    role: "user",
    content: "hello",
    created_at: new Date().toISOString(),
  });
  s.goal = { goal: { goal_id: "g1", status: "active" }, evidence: [{ evidence_id: "ev1" }] };
  persistSessionById(session_id);
  await waitFor(() => store.get(session_id)?.revision === 2, "goal persisted");

  // Restart: no memory survives, core does.
  __resetSessionCacheForTest();
  assert.equal(getSession(session_id), undefined);
  assert.equal(await hydrateSessionsFromCore(), 1);

  const restored = getSession(session_id);
  assert.ok(restored);
  assert.equal(restored.title, "persisted");
  assert.equal(restored.messages.length, 1);
  assert.deepEqual(restored.goal, {
    goal: { goal_id: "g1", status: "active" },
    evidence: [{ evidence_id: "ev1" }],
  });
  // Revision survives the restart: the next write updates, not re-creates.
  renameSession(session_id, "after-restart");
  await waitFor(() => store.get(session_id)?.revision === 3, "post-restart revision 3");
});

test("an SSE client re-attaches after a restart and receives new events", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("sse");
  getSession(session_id)!.messages.push({
    message_id: "m1",
    session_id,
    role: "user",
    content: "before restart",
    created_at: new Date().toISOString(),
  });
  persistSessionById(session_id);
  await waitFor(() => (store.get(session_id)?.revision ?? 0) >= 2, "pre-restart persisted");

  const first = fakeSseRes();
  attachSessionSse(session_id, first as never);
  cancelSessionRun(session_id);
  assert.ok(first.writes.some((w) => w.includes("attempt.cancelled")));
  first.close();

  __resetSessionCacheForTest();
  await hydrateSessionsFromCore();
  assert.equal(getSession(session_id)?.messages[0]?.content, "before restart");

  const second = fakeSseRes();
  attachSessionSse(session_id, second as never);
  cancelSessionRun(session_id);
  assert.ok(second.writes.some((w) => w.includes("attempt.cancelled")));
  second.close();
});

test("deleting a session removes the durable entity", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("doomed");
  await waitFor(() => store.has(session_id), "created");
  deleteSession(session_id);
  await waitFor(() => !store.has(session_id), "deleted from core");
  assert.equal(listSessions().length, 0);
});

test("an SSE reconnect replays events missed while disconnected, even after restart", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("replay");
  await waitFor(() => store.has(session_id), "created");

  const first = fakeSseRes();
  attachSessionSse(session_id, first as never);
  const heartbeat = /id: (\d+)/.exec(first.writes[0] ?? "");
  assert.ok(heartbeat, "heartbeat carries an event id");
  const lastSeenId = Number(heartbeat[1]);
  first.close();

  // Broadcast while nobody listens: logged on the session, delivered to nobody.
  cancelSessionRun(session_id);
  // Persist the log (a later boundary write carries sse_events to core).
  renameSession(session_id, "replay-renamed");
  await waitFor(() => (store.get(session_id)?.revision ?? 0) >= 2, "missed event persisted");

  const second = fakeSseRes();
  attachSessionSse(session_id, second as never, lastSeenId);
  assert.ok(
    second.writes.some((w) => w.includes("attempt.cancelled")),
    `expected replayed attempt.cancelled, got: ${second.writes.join("")}`,
  );
  second.close();

  // Restart: the persisted log replays to a fresh attach too.
  __resetSessionCacheForTest();
  await hydrateSessionsFromCore();
  const third = fakeSseRes();
  attachSessionSse(session_id, third as never, lastSeenId);
  assert.ok(
    third.writes.some((w) => w.includes("attempt.cancelled")),
    `expected persisted replay after restart, got: ${third.writes.join("")}`,
  );
  third.close();
});

test("a revision conflict adopts the core copy and the next write succeeds", async () => {
  installCoreMock();
  __resetSessionCacheForTest();
  const { session_id } = createSession("local");
  await waitFor(() => store.get(session_id)?.revision === 1, "created rev1");

  // Another writer advances the core row.
  const current = store.get(session_id)!;
  store.set(session_id, {
    data: { ...current.data, title: "external" },
    revision: 2,
  });

  renameSession(session_id, "local-edit");
  await waitFor(
    () => getSession(session_id)?.title === "external",
    "conflict adopted the core copy",
  );

  renameSession(session_id, "after-adopt");
  await waitFor(() => store.get(session_id)?.revision === 3, "fresh write succeeds");
  assert.equal(store.get(session_id)?.data.title, "after-adopt");
});
