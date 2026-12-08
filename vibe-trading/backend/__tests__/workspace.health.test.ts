import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, afterEach, before, test } from "node:test";
import express from "express";

import { createMarketRouter } from "../routes/marketRoutes.ts";
import { createOptionsRouter } from "../routes/optionsRoutes.ts";
import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { resetGatewayCache } from "../services/gateway.ts";
import { __resetEntityPersistenceForTest, entityPersistence } from "../services/entityPersistence.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  app.use(createMarketRouter());
  app.use(createOptionsRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  resetGatewayCache();
  __resetEntityPersistenceForTest();
});

after(() => {
  server.close();
  globalThis.fetch = realFetch;
});

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("GET /api/health aggregates BFF, Gateway, and Core readiness", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith(base)) return realFetch(input, init);
    if (u === "http://gw.test/v1/health") {
      return jsonRes({ status: "ok", ready: true, brokers: [{ name: "upstox", healthy: true }] });
    }
    if (u === "http://core.test/health/ready") {
      return jsonRes({ status: "ok" });
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const res = await realFetch(`${base}/api/health`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "ok");
  const pkg = JSON.parse(await import("node:fs").then((fs) => fs.readFileSync(new URL("../../package.json", import.meta.url), "utf-8"))) as { version: string };
  assert.equal(body.version, pkg.version, "health version is single-sourced from package.json");
  assert.deepEqual(body.bff, { ok: true });
  assert.equal((body.gateway as Record<string, unknown>).ready, true);
  assert.equal((body.core as Record<string, unknown>).ready, true);
});

test("GET /api/health reports degraded when Gateway is unreachable", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith(base)) return realFetch(input, init);
    if (u === "http://gw.test/v1/health") {
      throw new Error("ECONNREFUSED");
    }
    if (u === "http://core.test/health/ready") {
      return jsonRes({ detail: "not_ready" }, 503);
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const res = await realFetch(`${base}/api/health`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "degraded");
  assert.equal((body.gateway as Record<string, unknown>).reachable, false);
  assert.equal((body.core as Record<string, unknown>).ready, false);
});

test("instrument directory and futures/expired options routes proxy gateway endpoints", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith(base)) return realFetch(input, init);
    if (u.includes("gw.test/v1/instruments/search?")) {
      return jsonRes([{ instrument_id: "NSE:RELIANCE", symbol: "RELIANCE" }]);
    }
    if (u.includes("gw.test/v1/instruments/resolve?")) {
      return jsonRes({ instrument_id: "NSE:RELIANCE", tick_size: 0.05 });
    }
    if (u.includes("gw.test/v1/futures/")) {
      return jsonRes({ underlying: "NSE:NIFTY", contracts: [{ expiry: "2026-12-31" }] });
    }
    if (u.includes("gw.test/v1/expired/options/")) {
      return jsonRes({ underlying: "NSE:NIFTY", expiry: "2026-11-26", contracts: [] });
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const searchRes = await realFetch(`${base}/api/instruments/search?q=REL`);
  assert.equal(searchRes.status, 200);
  const searchJson = (await searchRes.json()) as { count: number; items: unknown[] };
  assert.equal(searchJson.count, 1);

  const badSearch = await realFetch(`${base}/api/instruments/search`);
  assert.equal(badSearch.status, 400);

  const resolveRes = await realFetch(`${base}/api/instruments/resolve?q=RELIANCE`);
  assert.equal(resolveRes.status, 200);
  const resolveJson = (await resolveRes.json()) as { instrument_id: string };
  assert.equal(resolveJson.instrument_id, "NSE:RELIANCE");

  const futuresRes = await realFetch(`${base}/options/futures?ticker=NIFTY`);
  assert.equal(futuresRes.status, 200);
  const futuresJson = (await futuresRes.json()) as { underlying: string };
  assert.equal(futuresJson.underlying, "NSE:NIFTY");

  const expiredRes = await realFetch(`${base}/options/expired/options?ticker=NIFTY&expiry=2026-11-26`);
  assert.equal(expiredRes.status, 200);
});

test("GET /api/health reports degraded when session persistence is degraded", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith(base)) return realFetch(input, init);
    if (u === "http://gw.test/v1/health") {
      return jsonRes({ status: "ok", ready: true, brokers: [] });
    }
    if (u === "http://core.test/health/ready") return jsonRes({ status: "ok" });
    if (u.includes("/api/agent/entities/")) return jsonRes({ detail: "down" }, 503);
    return jsonRes({}, 404);
  }) as typeof fetch;

  entityPersistence.enqueuePut("settings", "llm", { model: "x" });
  const deadline = Date.now() + 3000;
  while (!entityPersistence.isDegraded() && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 5));
  }
  assert.equal(entityPersistence.isDegraded(), true);

  const res = await realFetch(`${base}/api/health`);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "degraded");
  assert.deepEqual(body.persistence, { degraded: true, pending: 1, dropped: 0 });
});
