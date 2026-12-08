import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { getGatewayQuoteSummary } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

// Gateway daily candles: closes run 3950..(3949+days), stamped at IST session
// midnight so the bar labels are the session dates.
function gatewayBarsPayload(instrument: string, days = 10) {
  const bars = [];
  const start = Date.UTC(2026, 10, 2) / 1000 - 6 * 3600;
  for (let i = 0; i < days; i++) {
    bars.push({
      t: (start + i * 86_400) * 1000,
      o: 3940 + i,
      h: 3960 + i,
      l: 3880 + i,
      c: 3950 + i,
      v: 1_000_000,
    });
  }
  return {
    instrument,
    timeframe: "1d",
    source: "gateway",
    broker: "upstox",
    bars,
    coverage: { from: "x", to: "y", requested: days, returned: days, complete: true },
  };
}

const GATEWAY_QUOTE = {
  instrument: "NSE:XYZCO",
  ltp: 4100.5,
  bid: 4100,
  ask: 4101,
  volume: 123456,
  oi: null,
  prev_close: 4000,
  ohlc: { open: 4050, high: 4125, low: 4040, close: 4100.5 },
  ts: 1_764_018_000_000, // 21:00 UTC, which is 02:30 IST the next day
  broker: "upstox",
};

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const OFF = { error: { code: "no_healthy_broker", message: "cooling", retryable: true } };

/**
 * Gateway stub keyed by instrument id, so a test can decide which id answers.
 * Any request outside the gateway is counted — the app reads no feed directly.
 */
function stubRouter(opts: { quote?: "hit" | "fail"; history?: "hit" | "fail" } = {}) {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.CORE_API_URL;
  const mode = { quote: opts.quote ?? "hit", history: opts.history ?? "hit" };
  const calls = { direct: 0, quotes: [] as string[], histories: [] as string[] };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (!u.includes("gw.test")) {
      calls.direct += 1;
      return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
    }
    if (u.includes("/v1/quote/")) {
      const id = decodeURIComponent(u.split("/v1/quote/")[1] ?? "");
      calls.quotes.push(id);
      return mode.quote === "fail" ? jsonRes(OFF, 503) : jsonRes({ ...GATEWAY_QUOTE, instrument: id });
    }
    if (u.includes("/v1/history/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "");
      calls.histories.push(id);
      return mode.history === "fail" ? jsonRes(OFF, 503) : jsonRes(gatewayBarsPayload(id));
    }
    return jsonRes({ error: { code: "capability_not_supported", message: "off" } }, 501);
  }) as typeof fetch;
  return calls;
}

test("quote summary overlays gateway LTP and tags source=gateway when the gateway answers", async () => {
  const calls = stubRouter();
  const got = await getGatewayQuoteSummary("XYZCO", "IN");
  assert.deepEqual(calls.histories, ["NSE:XYZCO"]);
  assert.deepEqual(calls.quotes, ["NSE:XYZCO"]);
  assert.equal(got.source, "gateway");
  assert.equal(got.last, 4100.5);
  // Spec 0006 AC-1: the quote stamp (2025-11-25) has no bar in the 2026 series,
  // so the newest bar session (2026-11-10) dates the card, not the stale stamp.
  assert.equal(got.as_of, "2026-11-10");
  // sparkline and volatility stay series-derived
  assert.ok(got.sparkline.length > 0);
  assert.equal(typeof got.ann_vol_pct, "number");
  assert.equal(calls.direct, 0);
});

test("a proxied id is labelled yahoo, not gateway", async () => {
  const calls = stubRouter();
  const got = await getGatewayQuoteSummary("MSFT", "GLOBAL");
  // A GLOBAL-scope US root must not burn a broker probe on the way to the proxy.
  assert.deepEqual(calls.histories, ["YH:MSFT"]);
  assert.deepEqual(calls.quotes, ["YH:MSFT"]);
  assert.equal(got.source, "yahoo");
  assert.equal(got.last, 4100.5);
  assert.equal(calls.direct, 0);
});

test("a fully unavailable gateway and unconfigured core reports unavailable instead of synthetic prices", async () => {
  const calls = stubRouter({ quote: "fail", history: "fail" });
  const got = await getGatewayQuoteSummary("FALLBACKCO", "IN");
  assert.deepEqual(calls.histories, ["NSE:FALLBACKCO", "YH:FALLBACKCO.NS"]);
  assert.deepEqual(calls.quotes, ["NSE:FALLBACKCO", "YH:FALLBACKCO.NS"]);
  assert.equal(got.source, "unavailable");
  assert.equal(got.last, 0);
  assert.equal(got.change_1d_pct, null);
  assert.equal(got.sparkline.length, 0);
  assert.equal(calls.direct, 0);
});

test("quote summary falls back to Core Parquet datalake for Indian equities when gateway history fails", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  const coreUrls: string[] = [];
  const startSec = Math.floor(Date.UTC(2026, 10, 2, 0, 0) / 1000);
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("core.test/api/charts/history/")) {
      coreUrls.push(u);
      return jsonRes({
        symbol: "CORECO",
        exchange: "NSE",
        interval: "1D",
        source: "datalake",
        bars: Array.from({ length: 8 }, (_, i) => ({
          time: startSec + i * 86_400,
          open: 1500 + i,
          high: 1515 + i,
          low: 1490 + i,
          close: 1505 + i,
          volume: 500_000,
        })),
      });
    }
    return jsonRes(OFF, 503);
  }) as typeof fetch;

  const got = await getGatewayQuoteSummary("CORECO", "IN");
  assert.equal(coreUrls.length, 1);
  assert.ok(coreUrls[0].includes("NSE:CORECO"), coreUrls[0]);
  assert.equal(got.source, "datalake");
  assert.equal(got.last, 1512);
  assert.ok(got.sparkline.length === 8);
});

test("a seconds-epoch feed stamp dates the same session as its ms form", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/v1/quote/")) {
      return jsonRes({ ...GATEWAY_QUOTE, ts: Math.floor(GATEWAY_QUOTE.ts / 1000) });
    }
    if (u.includes("/v1/history/")) return jsonRes(gatewayBarsPayload("NSE:SECONDCO"));
    return jsonRes({ error: { code: "capability_not_supported", message: "off" } }, 501);
  }) as typeof fetch;
  const got = await getGatewayQuoteSummary("SECONDCO", "IN");
  assert.equal(got.source, "gateway");
  // Same AC-1 fallback as the ms form: bar-less stamp day yields newest bar day.
  assert.equal(got.as_of, "2026-11-10");
});

test("an index summary reads its IDX: id for the series and the quote", async () => {
  const calls = stubRouter();
  const got = await getGatewayQuoteSummary("^NSEI", "IN");
  assert.deepEqual(calls.histories, ["IDX:NIFTY"]);
  assert.deepEqual(calls.quotes, ["IDX:NIFTY"]);
  assert.equal(got.symbol, "^NSEI");
  assert.equal(got.source, "gateway");
  assert.ok(got.last > 0);
  assert.equal(calls.direct, 0);
});
