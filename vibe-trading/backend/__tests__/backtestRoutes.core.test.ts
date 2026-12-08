import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import express from "express";
import { createBacktestRouter } from "../routes/backtestRoutes.ts";

const realFetch = globalThis.fetch;
const realCoreUrl = process.env.CORE_API_URL;

afterEach(() => {
  globalThis.fetch = realFetch;
  if (realCoreUrl === undefined) delete process.env.CORE_API_URL;
  else process.env.CORE_API_URL = realCoreUrl;
});

async function postSimulate(body: Record<string, unknown>): Promise<{ status: number; json: any }> {
  const app = express();
  app.use(express.json());
  app.use(createBacktestRouter());
  const server = app.listen(0);
  try {
    const port = (server.address() as { port: number }).port;
    const res = await realFetch(`http://127.0.0.1:${port}/api/backtest/simulate`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    return { status: res.status, json: await res.json() };
  } finally {
    server.close();
  }
}

test("simulate delegates to core and returns its payload", async () => {
  process.env.CORE_API_URL = "http://core.test";
  const seen: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    seen.push(url);
    if (url.includes("/api/lake/simulate")) {
      const sent = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      assert.equal(sent["strategy"], "sma_crossover");
      return new Response(
        JSON.stringify({
          params: sent,
          source: "datalake",
          via: "core",
          start_date: "2026-01-05",
          end_date: "2026-05-29",
          trading_days: 105,
          metrics: { roi_pct: 1.5 },
          equity_curve: [],
          monthly_returns: [],
          trades: [],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    throw new Error(`unexpected url ${url}`);
  }) as typeof fetch;

  const { status, json } = await postSimulate({ symbol: "RELIANCE.NS" });
  assert.equal(status, 200);
  assert.equal(json.via, "core");
  assert.equal(json.metrics.roi_pct, 1.5);
  assert.ok(seen.some((u) => u.includes("/api/lake/simulate")));
});

test("simulate maps core 400 to the BFF detail surface", async () => {
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({ error: { code: "validation_error", message: "Start date must be earlier than end date." } }),
      { status: 400, headers: { "content-type": "application/json" } },
    )) as typeof fetch;

  const { status, json } = await postSimulate({
    symbol: "RELIANCE.NS",
    start_date: "2026-05-01",
    end_date: "2026-01-01",
  });
  assert.equal(status, 400);
  assert.equal(json.detail, "Start date must be earlier than end date.");
});

test("simulate returns typed lake_unavailable when core is unreachable", async () => {
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async () => {
    throw new Error("ECONNREFUSED");
  }) as typeof fetch;

  const { status, json } = await postSimulate({ symbol: "RELIANCE.NS" });
  assert.equal(status, 503);
  assert.equal(json.error, "lake_unavailable");
});
