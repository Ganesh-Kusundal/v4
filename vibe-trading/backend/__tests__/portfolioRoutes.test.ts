/**
 * Part 2 — `/api/portfolio` routes over the gateway snapshot.
 * A real express server on an ephemeral port; the gateway fetch is stubbed.
 */
import assert from "node:assert/strict";
import { after, afterEach, before, beforeEach, test } from "node:test";
import type { Server } from "node:http";

import express from "express";

import { resetGatewayCache } from "../services/gateway.ts";
import { resetPortfolioCache } from "../services/portfolio.ts";
import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";

const realFetch = globalThis.fetch;
let calls: string[] = [];
let mode: "ok" | "down" = "ok";
let server: Server;
let base = "";

const PORTFOLIO_BODY = {
  ts: 1733290000000,
  brokers: [
    {
      broker: "upstox",
      currency: "INR",
      account: { balance: 123456.75, equity: 150000.0, margin: 26000.25 },
      holdings: [
        {
          instrument: "NSE:RELIANCE",
          symbol: "RELIANCE",
          name: "Reliance Industries",
          quantity: 10,
          avg_price: 2412.5,
          ltp: 2450.0,
          market_value: 24500.0,
          unrealized_pnl: 375.0,
          pnl_pct: 1.55,
          priced: true,
        },
      ],
      positions: [],
    },
    { broker: "dhan", error: "AuthenticationError" },
  ],
};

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
  process.env.GATEWAY_BROKERS = "upstox,dhan";
  resetGatewayCache();
  resetPortfolioCache();
  calls = [];
  mode = "ok";
  globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
    const u = String(url);
    // The test client calls the local express server through the same global —
    // only the gateway URL is stubbed.
    if (base && u.startsWith(base)) return realFetch(u as RequestInfo, init);
    calls.push(u);
    if (mode === "down") throw new Error("ECONNREFUSED");
    return new Response(JSON.stringify(PORTFOLIO_BODY), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

test("GET /api/portfolio returns the gateway-mapped INR snapshot", async () => {
  const res = await fetch(`${base}/api/portfolio`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { status: string; snapshot: Record<string, never> };
  const snapshot = body.snapshot as unknown as {
    display_currency: string;
    fx: unknown;
    totals: { usd: unknown; cny: unknown; inr: number };
    accounts: Array<{ broker: string; status: string; error_code?: string }>;
    positions: Array<{ symbol: string; position_kind: string; market_value: number | null; market_value_usd: unknown }>;
  };
  assert.equal(body.status, "ok");
  assert.equal(snapshot.display_currency, "INR");
  assert.equal(snapshot.fx, null);
  assert.equal(snapshot.totals.inr, 150000);
  assert.equal(snapshot.totals.usd, null);
  assert.equal(snapshot.accounts.length, 2);
  assert.equal(snapshot.accounts[1].status, "error");
  assert.equal(snapshot.accounts[1].error_code, "AuthenticationError");
  assert.equal(snapshot.positions[0].position_kind, "holding");
  assert.equal(snapshot.positions[0].market_value_usd, null);
});

test("POST /api/portfolio/refresh forces a gateway read past the 60 s cache", async () => {
  await fetch(`${base}/api/portfolio`);
  assert.equal(calls.length, 1);
  await fetch(`${base}/api/portfolio`);
  assert.equal(calls.length, 1, "plain GET stays inside the cache window");
  const res = await fetch(`${base}/api/portfolio/refresh`, { method: "POST" });
  assert.equal(res.status, 200);
  assert.equal(calls.length, 2, "refresh bypasses the cache");
  const body = (await res.json()) as { snapshot: { created_at: string } };
  assert.equal(body.snapshot.created_at, new Date(1733290000000).toISOString());
});

test("refresh recovers the page once the gateway answers again", async () => {
  mode = "down";
  const down = (await (await fetch(`${base}/api/portfolio/refresh`, { method: "POST" })).json()) as {
    snapshot: { accounts: Array<{ status: string }>; positions: unknown[] };
  };
  assert.ok(down.snapshot.accounts.every((a) => a.status === "error"));
  assert.equal(down.snapshot.positions.length, 0);
  mode = "ok";
  const back = (await (await fetch(`${base}/api/portfolio/refresh`, { method: "POST" })).json()) as {
    snapshot: { positions: unknown[] };
  };
  assert.equal(back.snapshot.positions.length, 1);
});

test("GET /api/portfolio/history returns no points — the fabricated history is gone", async () => {
  const res = await fetch(`${base}/api/portfolio/history?limit=180`);
  const body = (await res.json()) as { status: string; history: unknown[] };
  assert.equal(body.status, "ok");
  assert.deepEqual(body.history, []);
});

test("rebalance and CSV export work on the INR snapshot", async () => {
  const rebalance = await fetch(`${base}/api/portfolio/rebalance`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ target_weights: {} }),
  });
  const proposal = (await rebalance.json()) as { proposal: { currency: string; rows: Array<{ canonical_id: string; current_value: number }> } };
  assert.equal(proposal.proposal.currency, "INR");
  assert.equal(proposal.proposal.rows[0].canonical_id, "RELIANCE");
  assert.equal(proposal.proposal.rows[0].current_value, 24500);

  const csv = await fetch(`${base}/api/portfolio/export.csv`);
  const text = await csv.text();
  assert.match(text, /^symbol,broker,kind,instrument,quantity,avg_price,ltp,market_value_inr,unrealized_pnl_inr\n/);
  assert.match(text, /RELIANCE,upstox,holding,NSE:RELIANCE,10,2412.5,2450,24500,375/);
});
