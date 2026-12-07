import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import {
  gatewayExpiredCandles,
  gatewayExpiredFutures,
  gatewayExpiredOptions,
  gatewayFundamentalsBatch,
  gatewayFutures,
  gatewayHistoryBatch,
  gatewayInstrumentsResolve,
  gatewayInstrumentsSearch,
  gatewayQuotesBatch,
  resetGatewayCache,
} from "../services/gateway.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("gatewayQuotesBatch uses POST /v1/quotes and parses quotes and errors", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  let seenBody: unknown = null;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u === "http://gw.test/v1/quotes") {
      seenBody = JSON.parse(String(init?.body ?? "{}"));
      return jsonRes({
        quotes: {
          "NSE:RELIANCE": {
            instrument: "NSE:RELIANCE",
            ltp: 1300.5,
            bid: 1300,
            ask: 1301,
            volume: 10000,
            oi: null,
            prev_close: 1290,
            ohlc: { open: 1295, high: 1305, low: 1292, close: 1300.5 },
            ts: 1764018000000,
            broker: "upstox",
          },
        },
        errors: {
          "NSE:MISSING": { code: "not_found", message: "missing" },
        },
      });
    }
    return jsonRes({ error: { code: "unexpected", message: u } }, 500);
  }) as typeof fetch;

  const res = await gatewayQuotesBatch(["NSE:RELIANCE", "NSE:MISSING"]);
  assert.deepEqual(seenBody, { instruments: ["NSE:RELIANCE", "NSE:MISSING"] });
  assert.equal(res.quotes["NSE:RELIANCE"]?.ltp, 1300.5);
  assert.equal(res.errors["NSE:MISSING"]?.code, "not_found");
});

test("gatewayQuotesBatch falls back to GET /v1/quote/{id} when batch endpoint returns 501", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const singleIds: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/v1/quotes")) {
      return jsonRes({ error: { code: "capability_not_supported", message: "off" } }, 501);
    }
    if (u.includes("/v1/quote/")) {
      const id = decodeURIComponent(u.split("/v1/quote/")[1] ?? "");
      singleIds.push(id);
      return jsonRes({
        instrument: id,
        ltp: 500,
        bid: 499,
        ask: 501,
        volume: 100,
        oi: null,
        ohlc: null,
        ts: null,
        broker: "upstox",
      });
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const res = await gatewayQuotesBatch(["NSE:TCS", "NSE:INFY"]);
  assert.deepEqual(singleIds.sort(), ["NSE:INFY", "NSE:TCS"]);
  assert.equal(res.quotes["NSE:TCS"]?.ltp, 500);
  assert.equal(res.quotes["NSE:INFY"]?.ltp, 500);
});

test("gatewayHistoryBatch handles POST /v1/history/batch array response", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u === "http://gw.test/v1/history/batch") {
      const parsed = JSON.parse(String(init?.body ?? "{}")) as { requests?: unknown[] };
      assert.equal(parsed.requests?.length, 2);
      return jsonRes([
        {
          instrument: "NSE:RELIANCE",
          timeframe: "1d",
          source: "gateway",
          broker: "upstox",
          bars: [{ t: 1764000000000, o: 100, h: 102, l: 99, c: 101, v: 1000 }],
          coverage: { from: "a", to: "b", requested: 1, returned: 1, complete: true },
        },
        {
          instrument_id: "NSE:NONE",
          error: { code: "no_data", message: "empty" },
        },
      ]);
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const items = await gatewayHistoryBatch([
    { instrument_id: "NSE:RELIANCE", timeframe: "1d" },
    { instrument_id: "NSE:NONE", timeframe: "1d" },
  ]);
  assert.equal(items.length, 2);
  assert.ok("bars" in items[0]);
  assert.ok("error" in items[1]);
});

test("gatewayFundamentalsBatch parses batch items and instruments/derivatives helpers map parameters", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const seenUrls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    seenUrls.push(u);
    if (u.endsWith("/v1/fundamentals/batch")) {
      return jsonRes({
        items: [{ instrument: "NSE:TCS", fields: { sector: "Technology", pe: 28.4 } }],
      });
    }
    if (u.includes("/v1/instruments/search?")) {
      return jsonRes([{ instrument_id: "NSE:RELIANCE", symbol: "RELIANCE", exchange: "NSE", asset_class: "EQ" }]);
    }
    if (u.includes("/v1/instruments/resolve?")) {
      return jsonRes({ instrument_id: "NSE:RELIANCE", tick_size: 0.05, per_broker: { upstox: "NSE_EQ|INE002A01018" } });
    }
    if (u.includes("/v1/futures/")) {
      return jsonRes({ underlying: "NSE:NIFTY", contracts: [{ expiry: "2026-12-31", ltp: 24500 }] });
    }
    if (u.includes("/v1/expired/options/")) {
      return jsonRes({ underlying: "NSE:NIFTY", expiry: "2026-11-26", contracts: [] });
    }
    if (u.includes("/v1/expired/futures/")) {
      return jsonRes({ underlying: "NSE:NIFTY", expiry: "2026-11-26", contracts: [] });
    }
    if (u.includes("/v1/expired/candles?")) {
      return jsonRes({ key: "NSE_FO|12345|26-11-2026", candles: [[1764000000, 100, 105, 99, 102, 500, 1000]] });
    }
    return jsonRes({}, 404);
  }) as typeof fetch;

  const fund = await gatewayFundamentalsBatch(["TCS.NS"]);
  assert.equal(fund?.items.length, 1);

  const search = await gatewayInstrumentsSearch("REL", "EQ", 10);
  assert.equal(search?.length, 1);
  assert.equal(search?.[0]?.instrument_id, "NSE:RELIANCE");

  const resolved = await gatewayInstrumentsResolve("RELIANCE", "EQ");
  assert.equal(resolved?.instrument_id, "NSE:RELIANCE");
  assert.equal(resolved?.tick_size, 0.05);

  const futures = await gatewayFutures("NIFTY", "upstox");
  assert.equal(futures?.underlying, "NSE:NIFTY");

  const expOpt = await gatewayExpiredOptions("NIFTY", "2026-11-26");
  assert.equal(expOpt?.expiry, "2026-11-26");

  const expFut = await gatewayExpiredFutures("NIFTY", "2026-11-26");
  assert.equal(expFut?.expiry, "2026-11-26");

  const expCandles = await gatewayExpiredCandles("NSE_FO|12345|26-11-2026", "day", "2026-11-01", "2026-11-26");
  assert.equal(Array.isArray(expCandles?.candles), true);
  assert.ok(seenUrls.some((u) => u.includes("asset_class=EQ")));
});
