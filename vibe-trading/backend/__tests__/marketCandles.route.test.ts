import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createMarketRouter } from "../routes/marketRoutes.ts";
import type { GatewayHistoryPayload } from "../services/gateway.ts";
import type { OhlcvBar } from "../services/marketData.ts";

interface RecordedCall {
  symbol: string;
  days: number;
  allowSyntheticFallback: boolean | undefined;
}

const calls: RecordedCall[] = [];
const lakeCalls: Array<{ symbol: string; days: number; interval?: string }> = [];
const gwCalls: Array<{ symbol: string; timeframe: string }> = [];
let nextResponse: { bars: OhlcvBar[]; source: string } = { bars: [], source: "unavailable" };
let nextLakeResponse: { bars: OhlcvBar[]; source: string } = { bars: [], source: "unavailable" };
let nextGatewayResponse: GatewayHistoryPayload | null = null;

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(
    createMarketRouter({
      loadSeries: async (symbol, days = 180, opts = {}) => {
        calls.push({
          symbol,
          days,
          allowSyntheticFallback: opts.allowSyntheticFallback,
        });
        return nextResponse;
      },
      loadDatalakeCandles: async (symbol, days = 126, deps = {}) => {
        lakeCalls.push({ symbol, days, interval: deps.interval });
        return nextLakeResponse;
      },
      loadGatewayHistory: async (symbol, timeframe = "1d") => {
        gwCalls.push({ symbol, timeframe });
        return nextGatewayResponse;
      },
    }),
  );
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

test("GET /api/market/candles returns 400 when symbol is missing or blank", async () => {
  calls.length = 0;

  const missingRes = await fetch(`${base}/api/market/candles`);
  assert.equal(missingRes.status, 400);
  const missingBody = (await missingRes.json()) as { error: string };
  assert.equal(missingBody.error, "symbol query parameter is required");

  const blankRes = await fetch(`${base}/api/market/candles?symbol=%20%20%20`);
  assert.equal(blankRes.status, 400);
  const blankBody = (await blankRes.json()) as { error: string };
  assert.equal(blankBody.error, "symbol query parameter is required");

  assert.equal(calls.length, 0);
});

test("GET /api/market/candles maps 1M, 6M, and 1Y ranges and returns source and bars", async () => {
  const sampleBars: OhlcvBar[] = [
    { time: "2026-11-20", open: 1290, high: 1305, low: 1285, close: 1300, volume: 4200000 },
  ];

  const cases: Array<{ range: string; expectedDays: number; source: string; bars: OhlcvBar[] }> = [
    { range: "1M", expectedDays: 22, source: "gateway", bars: sampleBars },
    { range: "6M", expectedDays: 126, source: "datalake", bars: sampleBars },
    { range: "1Y", expectedDays: 252, source: "unavailable", bars: [] },
  ];

  for (const tc of cases) {
    calls.length = 0;
    nextResponse = { bars: tc.bars, source: tc.source };

    const res = await fetch(
      `${base}/api/market/candles?symbol=%20RELIANCE.NS%20&range=${tc.range}&interval=1d`,
    );
    assert.equal(res.status, 200);
    const body = (await res.json()) as {
      symbol: string;
      range: string;
      interval: string;
      source: string;
      bars: OhlcvBar[];
    };

    assert.equal(body.symbol, "RELIANCE.NS");
    assert.equal(body.range, tc.range);
    assert.equal(body.interval, "1d");
    assert.equal(body.source, tc.source);
    assert.deepEqual(body.bars, tc.bars);

    assert.equal(calls.length, 1);
    assert.equal(calls[0].symbol, "RELIANCE.NS");
    assert.equal(calls[0].days, tc.expectedDays);
    assert.equal(calls[0].allowSyntheticFallback, false);
  }
});

test("GET /api/market/candles defaults range to 6M and interval to 1d and falls back to 126 days", async () => {
  calls.length = 0;
  nextResponse = { bars: [], source: "unavailable" };

  const defaultRes = await fetch(`${base}/api/market/candles?symbol=AAPL`);
  assert.equal(defaultRes.status, 200);
  const defaultBody = (await defaultRes.json()) as {
    symbol: string;
    range: string;
    interval: string;
    source: string;
    bars: OhlcvBar[];
  };
  assert.equal(defaultBody.symbol, "AAPL");
  assert.equal(defaultBody.range, "6M");
  assert.equal(defaultBody.interval, "1d");
  assert.equal(defaultBody.source, "unavailable");
  assert.deepEqual(defaultBody.bars, []);
  assert.equal(calls[0].days, 126);
  assert.equal(calls[0].allowSyntheticFallback, false);

  calls.length = 0;
  const fallbackRes = await fetch(`${base}/api/market/candles?symbol=AAPL&range=CUSTOM`);
  assert.equal(fallbackRes.status, 200);
  assert.equal(calls[0].days, 126);
});

test("GET /api/market/candles falls back to local DuckDB datalake when primary loadSeries returns unavailable", async () => {
  calls.length = 0;
  nextResponse = { bars: [], source: "unavailable" };
  nextLakeResponse = {
    source: "datalake",
    bars: [{ time: "2026-11-06", open: 230, high: 242, low: 229, close: 240.78, volume: 12000 }],
  };

  try {
    const res = await fetch(`${base}/api/market/candles?symbol=NSE:WELSPUNLIV&range=3M&interval=1d`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as { source: string; bars: OhlcvBar[] };
    assert.equal(body.source, "datalake");
    assert.equal(body.bars.length, 1);
    assert.equal(body.bars[0].close, 240.78);
  } finally {
    nextLakeResponse = { bars: [], source: "unavailable" };
  }
});

test("GET /api/market/candles merges datalake + gateway 5m bars with gateway winning overlaps", async () => {
  lakeCalls.length = 0;
  gwCalls.length = 0;

  // 2026-12-07 09:15 IST = 2026-12-07T03:45:00Z = 1796615100000 ms (or compute via Date.UTC)
  const overlapMs = Date.UTC(2026, 11, 7, 3, 45, 0); // 2026-12-07 09:15 IST
  const liveMs = Date.UTC(2026, 11, 7, 3, 50, 0);    // 2026-12-07 09:20 IST

  nextLakeResponse = {
    source: "datalake",
    bars: [
      { time: "2026-12-04 15:25", open: 1320, high: 1322, low: 1319, close: 1321, volume: 10000 },
      { time: "2026-12-07 09:15", open: 1322, high: 1323, low: 1321, close: 1322.5, volume: 5000 },
    ],
  };
  nextGatewayResponse = {
    instrument: "NSE:RELIANCE",
    timeframe: "5m",
    source: "broker",
    broker: "upstox",
    bars: [
      { t: overlapMs, o: 1322, h: 1325, l: 1321, c: 1324.5, v: 99999 },
      { t: liveMs, o: 1324.5, h: 1327, l: 1324, c: 1326.8, v: 85000 },
    ],
    coverage: { from: "", to: "", requested: 2, returned: 2, complete: true },
  };

  try {
    const res = await fetch(`${base}/api/market/candles?symbol=RELIANCE&interval=5m&range=5D`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as {
      symbol: string;
      range: string;
      interval: string;
      source: string;
      bars: OhlcvBar[];
    };

    assert.equal(body.symbol, "RELIANCE");
    assert.equal(body.interval, "5m");
    assert.equal(body.range, "5D");
    assert.equal(body.source, "gateway+datalake");
    assert.deepEqual(
      body.bars.map((b) => b.time),
      ["2026-12-04 15:25", "2026-12-07 09:15", "2026-12-07 09:20"],
    );
    // Gateway overrides overlapping 09:15 bar
    assert.equal(body.bars[1].close, 1324.5);
    assert.equal(body.bars[1].volume, 99999);
    assert.equal(body.bars[2].close, 1326.8);
    assert.equal(lakeCalls[0]?.interval, "5m");
    assert.equal(gwCalls[0]?.timeframe, "5m");
  } finally {
    nextLakeResponse = { bars: [], source: "unavailable" };
    nextGatewayResponse = null;
  }
});

test("GET /api/market/candles returns unavailable without synthetic bars when both 5m sources are empty", async () => {
  nextLakeResponse = { bars: [], source: "unavailable" };
  nextGatewayResponse = null;

  const res = await fetch(`${base}/api/market/candles?symbol=RELIANCE&interval=5m&range=1D`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { source: string; bars: OhlcvBar[] };
  assert.equal(body.source, "unavailable");
  assert.deepEqual(body.bars, []);
});
