/**
 * Inc4d (F12) — preview endpoint honesty: a run whose data is unavailable or
 * synthetic must never be marked report_worthy. Fixture runs only, with the
 * gateway stubbed down so the seeded builder cannot reach real data.
 */
import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, afterEach, before, test } from "node:test";

import express from "express";

import { runDynamicBacktest } from "../services/backtestData.ts";
import { resetGatewayCache } from "../services/gateway.ts";
import { resetMarketDataCache } from "../services/marketData.ts";
import { createBacktestRouter } from "../routes/backtestRoutes.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

before(() => {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "";
  const app = express();
  app.use(express.json());
  app.use(createBacktestRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
    const u = String(url);
    // The test client calls the local express server through the same global —
    // only the gateway URL is stubbed.
    if (base && u.startsWith(base)) return realFetch(u as RequestInfo, init);
    return jsonRes({ error: { code: "gateway_down", message: "fixture: gateway down" } }, 503);
  }) as typeof fetch;
});

after(() => {
  globalThis.fetch = realFetch;
  delete process.env.GATEWAY_URL;
  delete process.env.CORE_API_URL;
  resetGatewayCache();
  resetMarketDataCache();
  server?.close();
});

afterEach(() => {
  resetGatewayCache();
  resetMarketDataCache();
});

test("unavailable seeded run is not report_worthy in preview", async () => {
  const run = await runDynamicBacktest({
    runId: "run_fixture_preview_down",
    prompt: "fixture: gateway down",
    codes: ["RELIANCE.NS"],
    days: 60,
    fastMa: 3,
    slowMa: 8,
    createdAt: "2026-12-07T00:00:00.000Z",
  });
  assert.equal(run.status, "unavailable");

  const res = await fetch(`${base}/runs/${run.run_id}/preview`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.report_worthy, false);
  // Metrics are present as an all-null shape (never invented numbers).
  assert.equal((body.metrics as Record<string, unknown>).total_return, null);
});
