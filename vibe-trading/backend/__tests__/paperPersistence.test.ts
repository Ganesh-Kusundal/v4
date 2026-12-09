import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";
import {
  __resetEntityPersistenceForTest,
  entityPersistence,
} from "../services/entityPersistence.ts";
import { paperAccounts, type PaperAccountRecord } from "../services/state.ts";
import {
  hydratePaperAccountsFromCore,
  persistPaperAccount,
} from "../services/paperPersistence.ts";

// Task 8: paper accounts persist in core (`paper_account` kind, entityId =
// account id) and rehydrate after a restart. The server is the owner: a CAS
// conflict adopts the remote record.

const realFetch = globalThis.fetch;
const seededIds = new Set(paperAccounts.map((a) => a.id));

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

function makeAccount(id: string, label: string): PaperAccountRecord {
  return {
    id,
    label,
    market: "us",
    currency: "USD",
    start_on: "2026-01-01",
    last_date: null,
    revision: 0,
    account_state: { cash: 1000, positions: [] },
    last_result: null,
    history: [],
  };
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  for (let i = paperAccounts.length - 1; i >= 0; i--) {
    if (!seededIds.has(paperAccounts[i].id)) paperAccounts.splice(i, 1);
  }
});

test("created and advanced paper accounts persist to core and rehydrate", async () => {
  installCoreMock();
  const app = express();
  app.use(express.json());
  app.use(createPortfolioRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    const created = await realFetch(`${base}/api/paper-accounts`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ label: "Persist Me", account_state: { cash: 5000, positions: [] } }),
    });
    assert.equal(created.status, 200);
    const acct = (await created.json()) as { id: string };
    await waitFor(() => store.has(`paper_account:${acct.id}`), "created account persisted");

    // Advance with no orders/positions: deterministic, no market-data fetch.
    const adv = await realFetch(`${base}/api/paper-accounts/${acct.id}/advance`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ to_date: "2026-12-01", orders: [] }),
    });
    assert.equal(adv.status, 200);
    await waitFor(
      () => store.get(`paper_account:${acct.id}`)?.data.last_date === "2026-12-01",
      "advanced account persisted",
    );

    // Simulate restart: drop the account from memory only, then hydrate.
    const idx = paperAccounts.findIndex((a) => a.id === acct.id);
    paperAccounts.splice(idx, 1);
    assert.ok((await hydratePaperAccountsFromCore()) >= 1);
    const restored = paperAccounts.find((a) => a.id === acct.id);
    assert.ok(restored, "account rehydrated from core");
    assert.equal(restored.last_date, "2026-12-01");
    assert.equal(restored.revision, 1);
  } finally {
    server.close();
  }
});

test("hydrate keeps local-only accounts when core is empty", async () => {
  installCoreMock();
  const local = makeAccount("paper_local_only", "Local Only");
  paperAccounts.push(local);
  try {
    assert.equal(await hydratePaperAccountsFromCore(), 0);
    assert.ok(paperAccounts.some((a) => a.id === "paper_local_only"));
  } finally {
    const idx = paperAccounts.findIndex((a) => a.id === "paper_local_only");
    if (idx >= 0) paperAccounts.splice(idx, 1);
  }
});

test("a CAS conflict adopts the remote account record", async () => {
  installCoreMock();
  const acct = makeAccount("paper_conflict_test", "Local");
  paperAccounts.push(acct);
  persistPaperAccount(acct);
  await waitFor(() => store.has("paper_account:paper_conflict_test"), "initial put");
  assert.equal(store.get("paper_account:paper_conflict_test")?.revision, 1);

  // Another writer moved the entity to revision 2 with different data.
  store.set("paper_account:paper_conflict_test", {
    data: { ...acct, label: "Remote" },
    revision: 2,
  });

  acct.label = "Local v2";
  persistPaperAccount(acct);
  await waitFor(
    () => paperAccounts.find((a) => a.id === acct.id)?.label === "Remote",
    "conflict handler adopted remote",
  );
  // The retried write must not have clobbered the remote revision.
  assert.equal(store.get("paper_account:paper_conflict_test")?.revision, 2);
});
