/**
 * Connections honesty — `/api/connections` must never fabricate.
 * `check` probes the real gateway health endpoint, `accounts` is empty
 * (no account-listing adapter exists), and profiles with no adapter
 * (alpaca_paper, binance_readonly) are gone. A real express server on an
 * ephemeral port; the gateway fetch is stubbed.
 */
import assert from "node:assert/strict";
import { after, before, beforeEach, test } from "node:test";
import type { Server } from "node:http";

import express from "express";

import { resetGatewayCache } from "../services/gateway.ts";
import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";

const realFetch = globalThis.fetch;
let mode: "ok" | "down" = "ok";
let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createPortfolioRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
  globalThis.fetch = realFetch;
});

beforeEach(() => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  mode = "ok";
  globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
    const u = String(url);
    if (base && u.startsWith(base)) return realFetch(u as RequestInfo, init);
    if (mode === "down") throw new Error("ECONNREFUSED");
    if (u === "http://gw.test/v1/health") {
      return new Response(
        JSON.stringify({ status: "ok", ready: true, brokers: [] }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({ error: { code: "not_found", message: "no route" } }), {
      status: 404,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
});

async function createGatewayConnection(id = "gw-1"): Promise<void> {
  const res = await fetch(`${base}/api/connections`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ id, profile_id: "tradex_gateway", label: "TradeX Gateway" }),
  });
  assert.equal(res.status, 200);
}

test("GET /api/connections lists only profiles with a real adapter", async () => {
  const res = await fetch(`${base}/api/connections`);
  const body = (await res.json()) as {
    connections: Array<{ id: string }>;
    profiles: Array<{ id: string }>;
  };
  const ids = body.profiles.map((p) => p.id);
  assert.deepEqual(ids, ["tradex_gateway"]);
  assert.ok(!ids.includes("alpaca_paper"));
  assert.ok(!ids.includes("binance_readonly"));
});

test("POST /api/connections/:id/check probes the gateway health endpoint", async () => {
  await createGatewayConnection();
  const res = await fetch(`${base}/api/connections/gw-1/check`, { method: "POST" });
  assert.equal(res.status, 200);
  const body = (await res.json()) as {
    status: string;
    connection_id: string;
    report: { ok: boolean; status?: string; latency_ms?: number };
  };
  assert.equal(body.status, "ok");
  assert.equal(body.connection_id, "gw-1");
  assert.equal(body.report.ok, true);
  assert.equal(body.report.status, "ok");
  assert.equal(typeof body.report.latency_ms, "number");
});

test("check reports failure honestly when the gateway is unreachable", async () => {
  await createGatewayConnection();
  mode = "down";
  const res = await fetch(`${base}/api/connections/gw-1/check`, { method: "POST" });
  assert.equal(res.status, 200);
  const body = (await res.json()) as {
    report: { ok: boolean; status?: string; error?: string };
  };
  assert.equal(body.report.ok, false);
  assert.notEqual(body.report.status, "ok");
  assert.ok(typeof body.report.error === "string" && body.report.error.length > 0);
});

test("check on an unknown connection is a 404, not a fabricated pass", async () => {
  const res = await fetch(`${base}/api/connections/ghost/check`, { method: "POST" });
  assert.equal(res.status, 404);
});

test("GET /api/connections/:id/accounts returns an empty list — never a fabricated account", async () => {
  await createGatewayConnection();
  const res = await fetch(`${base}/api/connections/gw-1/accounts`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as {
    connection_id: string;
    account_ref: string;
    accounts: Array<{ account_ref: string }>;
  };
  assert.equal(body.connection_id, "gw-1");
  assert.deepEqual(body.accounts, []);
  const raw = JSON.stringify(body);
  assert.ok(!raw.includes("PA-849201"));
});

test("PUT /api/connections/:id/endpoint persists the socket endpoint", async () => {
  await createGatewayConnection();
  const res = await fetch(`${base}/api/connections/gw-1/endpoint`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ host: "127.0.0.1", port: 7497 }),
  });
  assert.equal(res.status, 200);
  const listed = (await (await fetch(`${base}/api/connections`)).json()) as {
    connections: Array<{ id: string; endpoint?: { host: string; port: number } | null }>;
  };
  const conn = listed.connections.find((c) => c.id === "gw-1");
  assert.deepEqual(conn?.endpoint, { host: "127.0.0.1", port: 7497 });
});

test("POST /api/connections with an unknown profile is a 404, not profiles[0]", async () => {
  const res = await fetch(`${base}/api/connections`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ id: "ghost-conn", profile_id: "alpaca_paper", label: "Ghost" }),
  });
  assert.equal(res.status, 404);
  const listed = (await (await fetch(`${base}/api/connections`)).json()) as {
    connections: Array<{ id: string }>;
  };
  assert.ok(!listed.connections.some((c) => c.id === "ghost-conn"));
});

test("a newly created connection does not claim credentials_configured", async () => {
  const res = await fetch(`${base}/api/connections`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ id: "gw-fresh", profile_id: "tradex_gateway", label: "Fresh" }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as { connection: { credentials_configured: boolean } };
  assert.equal(body.connection.credentials_configured, false);
});

test("POST /api/connections/:id/credentials is absent — no vault stores nothing as saved", async () => {
  await createGatewayConnection();
  const res = await fetch(`${base}/api/connections/gw-1/credentials`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ values: { api_key: "sk-whatever" } }),
  });
  assert.equal(res.status, 404);
});

test("PUT /api/connections/:id/account 404s for unknown connections instead of editing connections[0]", async () => {
  const res = await fetch(`${base}/api/connections/ghost/account`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ account_ref: "ACC-1" }),
  });
  assert.equal(res.status, 404);
  const missing = await fetch(`${base}/api/connections/gw-1/account`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({}),
  });
  assert.equal(missing.status, 400);
});

test("POST /api/portfolio/imports/extraetf is absent — the CSV was discarded and ok fabricated", async () => {
  const res = await fetch(`${base}/api/portfolio/imports/extraetf`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ csv_text: "Symbol,Qty\nRELIANCE,10", label: "export" }),
  });
  assert.equal(res.status, 404);
});

test("PUT /api/connections/:id/endpoint on an unknown connection is a 404", async () => {
  const res = await fetch(`${base}/api/connections/ghost/endpoint`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ host: "127.0.0.1", port: 7497 }),
  });
  assert.equal(res.status, 404);
});
