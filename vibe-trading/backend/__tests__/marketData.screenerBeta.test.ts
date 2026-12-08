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

// Spec 0006 AC-6 screener path: buildScreenerItem prefers the measured
// unclamped OLS beta (30+ aligned daily return pairs) and only falls back to
// the legacy clamped helper for short histories. The measured helper matches
// closes by array position, so these fixtures keep the stock and bench
// arrays position-aligned with identical bar stamps.

const N_BARS = 40; // 39 return pairs, above the measured threshold of 30.
const SHORT_BARS = 20; // 19 return pairs: below measured, above legacy (15).

function benchCloses(n: number): number[] {
  // Alternating up/down benchmark returns so the variance is nonzero.
  const closes = [20000];
  for (let i = 1; i < n; i++) {
    closes.push(closes[i - 1] * (1 + (i % 2 === 0 ? 0.01 : -0.005)));
  }
  return closes;
}

function scaledCloses(bench: number[], slope: number): number[] {
  const closes = [1000];
  for (let i = 1; i < bench.length; i++) {
    const rm = (bench[i] - bench[i - 1]) / bench[i - 1];
    closes.push(closes[i - 1] * (1 + slope * rm));
  }
  return closes;
}

// Daily gateway bars ending 2026-12-03 (18:30Z stamps read as the next IST
// date, matching the screener test convention).
function dailyBarPayload(closes: number[]) {
  const lastStamp = Date.UTC(2026, 11, 3, 18, 30);
  return closes.map((c, i) => ({
    t: lastStamp - (closes.length - 1 - i) * 86_400_000,
    o: c,
    h: c,
    l: c,
    c,
    v: 2_000_000,
  }));
}

const CURATED = [
  "SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "RELIANCE", "TCS",
  "INFY", "HCLTECH", "TATAMOTORS", "MARUTI", "SUNPHARMA", "CIPLA", "TATASTEEL",
  "HINDALCO", "ITC", "LT", "BHARTIARTL",
];

function installScreenerMock(targetSymbol: string, targetCloses: number[], bench: number[]) {
  resetGatewayCache();
  resetMarketDataCache();
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  // No NODE_TEST_CONTEXT: the screener live-quote and lake paths must run.
  // The lake loader stays null because duckdbService spawns python rather
  // than fetching (no core lake route is stubbed).

  const benchBars = dailyBarPayload(bench);
  // A neutral 1x series for every other symbol: present, but not asserted.
  const neutralBench = benchCloses(targetCloses.length);
  const neutralBars = dailyBarPayload(neutralBench);

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown, status = 200) =>
      new Response(JSON.stringify(b), {
        status,
        headers: { "content-type": "application/json" },
      });

    // Core universe route: exactly the curated 18, so every item takes the
    // curated path and no universe extras are resolved.
    if (u.includes("core.test/api/charts/symbols")) {
      return json({
        symbols: CURATED.map((symbol) => ({ symbol, exchange: "NSE" })),
        source: "datalake",
      });
    }
    if (u.includes("gw.test/v1/history/batch")) {
      return json([]);
    }
    if (u.includes("gw.test/v1/quotes") || u.includes("gw.test/v1/quote/")) {
      const quotes: Record<string, unknown> = {};
      for (const symbol of CURATED) {
        const closes = symbol === targetSymbol ? targetCloses : neutralBench;
        quotes[`NSE:${symbol}`] = {
          instrument: `NSE:${symbol}`,
          ltp: closes[closes.length - 1],
          prev_close: closes[closes.length - 2],
          volume: 900_000,
          ts: Date.UTC(2026, 11, 4, 3, 45, 0),
        };
      }
      quotes["IDX:NIFTY"] = {
        instrument: "IDX:NIFTY",
        ltp: bench[bench.length - 1],
        prev_close: bench[bench.length - 2],
        ts: Date.UTC(2026, 11, 4, 3, 45, 0),
      };
      quotes["IDX:SENSEX"] = {
        instrument: "IDX:SENSEX",
        ltp: 84000,
        prev_close: 83500,
        ts: Date.UTC(2026, 11, 4, 3, 45, 0),
      };
      return json({ quotes, errors: {} });
    }
    if (u.includes("gw.test/v1/history/")) {
      if (u.includes("timeframe=15m")) {
        return json({
          instrument: "NSE:X",
          timeframe: "15m",
          source: "gateway",
          bars: [],
        });
      }
      if (u.includes("IDX:NIFTY")) {
        return json({ instrument: "IDX:NIFTY", timeframe: "1d", source: "gateway", bars: benchBars });
      }
      if (u.includes("IDX:SENSEX")) {
        return json({ instrument: "IDX:SENSEX", timeframe: "1d", source: "gateway", bars: benchBars });
      }
      if (u.includes(`NSE:${targetSymbol}`)) {
        return json({
          instrument: `NSE:${targetSymbol}`,
          timeframe: "1d",
          source: "gateway",
          bars: dailyBarPayload(targetCloses),
        });
      }
      return json({ instrument: "NSE:X", timeframe: "1d", source: "gateway", bars: neutralBars });
    }
    if (u.includes("gw.test")) {
      return json({ error: { code: "off", message: "off" } }, 501);
    }
    return json({ error: { code: "no_direct", message: "u" } }, 599);
  }) as typeof fetch;
}

test("screener row with 30+ aligned pairs gets the measured beta (slope 2)", async () => {
  const bench = benchCloses(N_BARS);
  const target = scaledCloses(bench, 2);
  installScreenerMock("RELIANCE", target, bench);

  const got = await getIndianIntradayScreener();
  const row = got.items.find((i) => i.symbol === "RELIANCE");
  assert.ok(row, "RELIANCE row present");
  assert.ok(
    typeof row.beta === "number" && Math.abs(row.beta - 2) < 1e-6,
    `expected measured beta 2, got ${row.beta}`,
  );
});

test("measured beta above 3.5 is not clamped in the screener", async () => {
  const bench = benchCloses(N_BARS);
  const target = scaledCloses(bench, 4);
  installScreenerMock("TCS", target, bench);

  const got = await getIndianIntradayScreener();
  const row = got.items.find((i) => i.symbol === "TCS");
  assert.ok(row, "TCS row present");
  assert.ok(
    typeof row.beta === "number" && Math.abs(row.beta - 4) < 1e-6,
    `expected unclamped beta 4, got ${row.beta}`,
  );
  assert.notEqual(row.beta, 3.5, "legacy clamp must not cap the measured beta");
});

test("short history below the legacy threshold yields null beta, never a constant", async () => {
  const bench = benchCloses(10);
  const target = scaledCloses(bench, 2);
  installScreenerMock("INFY", target, bench);

  const got = await getIndianIntradayScreener();
  const row = got.items.find((i) => i.symbol === "INFY");
  if (row) {
    assert.equal(row.beta, null, `expected null beta, got ${row.beta}`);
  }
  // If the row is absent entirely (series too short for the loader), that is
  // also acceptable: no fabricated beta may appear anywhere.
  for (const item of got.items) {
    assert.ok(
      item.beta === null || (typeof item.beta === "number" && Number.isFinite(item.beta)),
      `beta for ${item.symbol} must be null or finite, got ${item.beta}`,
    );
  }
});

test("history between legacy and measured thresholds uses the legacy beta", async () => {
  const bench = benchCloses(SHORT_BARS);
  const target = scaledCloses(bench, 2);
  installScreenerMock("ITC", target, bench);

  const got = await getIndianIntradayScreener();
  const row = got.items.find((i) => i.symbol === "ITC");
  assert.ok(row, "ITC row present");
  // 19 return pairs: measured needs 30, so the legacy clamped helper answers.
  // Its slope is also 2 (inside the clamp), reported to 2 decimals.
  assert.equal(row.beta, 2, `expected legacy beta 2, got ${row.beta}`);
});
