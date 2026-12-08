import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { getIndianIntradayScreener, resetMarketDataCache } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.GATEWAY_URL;
  delete process.env.CORE_API_URL;
  delete process.env.NODE_TEST_CONTEXT;
});

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

// 2026-12-04 09:15 IST epoch ms.
const T0915 = Date.UTC(2026, 11, 4, 3, 45, 0);
const MIN = 60_000;

function dailyBars(close0: number, days = 60) {
  // IST session midnights ending 2026-12-04: stamps are 18:30 UTC, which
  // reads as the next IST date; last stamp is 2026-12-03T18:30Z.
  const lastStamp = Date.UTC(2026, 11, 3, 18, 30);
  return Array.from({ length: days }, (_, i) => ({
    t: lastStamp - (days - 1 - i) * 86_400_000,
    o: close0 + i,
    h: close0 + i + 5,
    l: close0 + i - 5,
    c: close0 + i,
    v: 2_000_000,
  }));
}

test("spec 0006 AC-7: screener covers the core universe with elapsed-window pace", async () => {
  resetGatewayCache();
  resetMarketDataCache();
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  // Deliberately no NODE_TEST_CONTEXT: the screener's live-quote path is part
  // of AC-7 and must run. The lake promise stays null via the core symbols
  // mock returning no lake rows (no core lake route is stubbed).

  // 25 universe symbols: the old eighteen plus seven beyond them.
  const universe = [
    "SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "RELIANCE", "TCS",
    "INFY", "HCLTECH", "TATAMOTORS", "MARUTI", "SUNPHARMA", "CIPLA", "TATASTEEL",
    "HINDALCO", "ITC", "LT", "BHARTIARTL", "ADANIENT", "BAJFINANCE", "HINDUNILVR",
    "NESTLEIND", "TITAN", "ULTRACEMCO", "ASIANPAINT",
  ];
  const quoteCalls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("core.test/api/charts/symbols")) {
      return jsonRes({
        symbols: universe.map((symbol) => ({ symbol, exchange: "NSE" })),
        source: "datalake",
      });
    }
    if (u.includes("gw.test/v1/quotes") || u.includes("gw.test/v1/quote/")) {
      quoteCalls.push(u);
      // TCS is the top mover (+5%); everyone else +0.5% over 1000 prev close.
      const isTcs = u.includes("TCS");
      return jsonRes({
        quotes: {
          "NSE:TCS": { instrument: "NSE:TCS", ltp: isTcs ? 1050 : 1005, prev_close: 1000, volume: 900_000, ts: T0915 + 60 * MIN },
        },
        errors: {},
      });
    }
    if (u.includes("gw.test/v1/history/batch")) {
      // Batch daily bars for universe extras: one payload per requested id.
      return jsonRes(
        universe.map((symbol) => ({
          instrument: `NSE:${symbol}`,
          timeframe: "1d",
          source: "gateway",
          bars: dailyBars(1000),
          coverage: { from: "x", to: "y", requested: 60, returned: 60, complete: true },
        })),
      );
    }
    if (u.includes("gw.test/v1/history/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "");
      if (u.includes("timeframe=15m")) {
        // Morning 15m bars with heavy volume. Pace uses wall-clock IST, so
        // scale the fixture volumes to stay above 1 at any time of day: the
        // traded total (4 x 800k = 3.2M) beats even the full-session
        // expectation (avgDailyVolume 2M at the 375-minute close), giving
        // pace 1.6 at the close and higher earlier. This keeps the > 1
        // assertion meaningful without recomputing wall-clock time.
        return jsonRes({
          instrument: id,
          timeframe: "15m",
          source: "gateway",
          bars: [0, 1, 2, 3].map((k) => ({
            t: T0915 + k * 15 * MIN,
            o: 1000,
            h: 1010,
            l: 995,
            c: 1005,
            v: 800_000,
          })),
        });
      }
      const base = id.includes("NIFTY") ? 25000 : id.includes("SENSEX") ? 84000 : 1000;
      return jsonRes({ instrument: id, timeframe: "1d", source: "gateway", bars: dailyBars(base) });
    }
    if (u.includes("gw.test")) {
      return jsonRes({ error: { code: "off", message: "off" } }, 501);
    }
    return jsonRes({ error: { code: "no_direct", message: "u" } }, 599);
  }) as typeof fetch;

  const got = await getIndianIntradayScreener();

  assert.ok(got.items.length > 18, `expected universe coverage beyond 18, got ${got.items.length}`);
  const symbols = new Set(got.items.map((i) => i.symbol));
  assert.ok(symbols.has("ADANIENT"), "symbol beyond the old eighteen appears");
  const tcs = got.items.find((i) => i.symbol === "TCS");
  assert.ok(tcs, "TCS row present");
  assert.ok(
    typeof tcs.paceRatio === "number" && tcs.paceRatio > 1,
    `top mover carries elapsed-window pace, got ${tcs.paceRatio}`,
  );
  assert.equal(tcs.paceMethod, "elapsed-fraction");
  assert.equal(tcs.volumeRatio, tcs.paceRatio, "volumeRatio now means pace ratio");
  const sorted = [...got.items].sort((a, b) => Math.abs(b.dayChangePct) - Math.abs(a.dayChangePct));
  assert.equal(got.items[0].symbol, sorted[0].symbol, "items sorted by absolute day change");
});
