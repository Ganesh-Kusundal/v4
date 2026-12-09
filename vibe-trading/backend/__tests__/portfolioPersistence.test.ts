import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";
import {
  __resetEntityPersistenceForTest,
  entityPersistence,
} from "../services/entityPersistence.ts";
import { portfolioState } from "../services/state.ts";
import {
  hydratePortfolioStateFromCore,
  persistPortfolioState,
} from "../services/portfolioPersistence.ts";

// Task 10: portfolio connections and settings persist in core
// (`portfolio_state` kind, single entity `portfolio` holding
// {settings, connections}). `profiles` is code-defined and is never
// persisted or overwritten. On a CAS conflict the remote doc wins.

const realFetch = globalThis.fetch;
const seedSettings = JSON.stringify(portfolioState.settings);
const seedConnections = JSON.stringify(portfolioState.connections);
const profileIds = portfolioState.profiles.map((p) => p.id);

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

function restoreSeed(): void {
  const settings = JSON.parse(seedSettings) as typeof portfolioState.settings;
  portfolioState.settings.display_currency = settings.display_currency;
  portfolioState.settings.sources = settings.sources;
  portfolioState.connections.length = 0;
  portfolioState.connections.push(
    ...(JSON.parse(seedConnections) as typeof portfolioState.connections),
  );
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  restoreSeed();
});

test("settings and connection mutations persist to core", async () => {
  installCoreMock();
  const app = express();
  app.use(express.json());
  app.use(createPortfolioRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    const put = await realFetch(`${base}/api/portfolio/settings`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        display_currency: "USD",
        sources: [
          {
            source_kind: "connection",
            connection_id: "conn_x",
            label: "Gateway",
            enabled: true,
            order: 0,
            include_cash: true,
          },
        ],
      }),
    });
    assert.equal(put.status, 200);

    const created = await realFetch(`${base}/api/connections`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ profile_id: "tradex_gateway", label: "Persisted Conn" }),
    });
    assert.equal(created.status, 200);
    const conn = (await created.json()) as { connection: { id: string } };
    await waitFor(
      () =>
        (store.get("portfolio_state:portfolio")?.data.connections as Array<{ id: string }>)?.some(
          (c) => c.id === conn.connection.id,
        ) ?? false,
      "connection persisted in portfolio doc",
    );
    const doc = store.get("portfolio_state:portfolio")?.data as {
      settings: { display_currency: string; sources: unknown[] };
      connections: Array<{ id: string }>;
    };
    assert.equal(doc.settings.display_currency, "USD");
    assert.equal(doc.settings.sources.length, 1);
    assert.ok(!("profiles" in doc), "profiles is code-defined, never persisted");
  } finally {
    server.close();
  }
});

test("hydrate restores settings and connections from core after a restart", async () => {
  installCoreMock();
  portfolioState.settings.display_currency = "EUR";
  portfolioState.settings.sources = [
    { source_kind: "connection", connection_id: "conn_h", label: "H", enabled: true, order: 0, include_cash: false },
  ];
  portfolioState.connections.push({
    portfolio_eligible: true,
    id: "conn_hydrate",
    profile_id: "tradex_gateway",
    label: "Hydrated",
    account_ref: "DEFAULT",
    account_selection_required: false,
    connector: "tradex_gateway",
    environment: "live",
    transport: "broker_sdk",
    readonly: true,
    capabilities: ["portfolio_read"],
    supports_reconnect: false,
    credential_fields: [],
    credential_status: {},
    credentials_configured: true,
    portfolio_compatibility: { level: "native", contract_version: 2, asset_scope: "x", note: "" },
  });
  persistPortfolioState();
  await waitFor(() => store.has("portfolio_state:portfolio"), "portfolio doc persisted");

  // Simulate restart: reset to defaults, then hydrate.
  restoreSeed();
  const loaded = await hydratePortfolioStateFromCore();
  assert.ok(loaded >= 1);
  assert.equal(portfolioState.settings.display_currency, "EUR");
  assert.equal(portfolioState.settings.sources.length, 1);
  assert.ok(portfolioState.connections.some((c) => c.id === "conn_hydrate"));
  // Profiles are code-defined and must survive hydration untouched.
  assert.deepEqual(portfolioState.profiles.map((p) => p.id), profileIds);
});

test("hydrate keeps local state when core is empty", async () => {
  installCoreMock();
  assert.equal(await hydratePortfolioStateFromCore(), 0);
  assert.equal(portfolioState.settings.display_currency, "INR");
});

test("a CAS conflict adopts the remote portfolio doc", async () => {
  installCoreMock();
  persistPortfolioState();
  await waitFor(() => store.has("portfolio_state:portfolio"), "initial put");
  assert.equal(store.get("portfolio_state:portfolio")?.revision, 1);

  // Another writer moved the doc to revision 2 with different data.
  store.set("portfolio_state:portfolio", {
    data: {
      settings: { display_currency: "GBP", sources: [] },
      connections: [{ id: "conn_remote", label: "Remote" }],
    },
    revision: 2,
  });

  portfolioState.settings.display_currency = "JPY";
  persistPortfolioState();
  await waitFor(
    () => portfolioState.settings.display_currency === "GBP",
    "conflict handler adopted remote doc",
  );
  assert.ok(portfolioState.connections.some((c) => c.id === "conn_remote"));
  assert.equal(store.get("portfolio_state:portfolio")?.revision, 2);
});
