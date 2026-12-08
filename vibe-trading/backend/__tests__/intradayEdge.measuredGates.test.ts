import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { resetGatewayCache } from "../services/gateway.ts";
import { resetMarketDataCache } from "../services/marketData.ts";
import {
  buildDemoScenario,
  createIndianCandidateInWorkspace,
  setServerIntradayState,
} from "../services/intradayEdge.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  resetGatewayCache();
  resetMarketDataCache();
});

function istMs(h: number, m: number): number {
  return Date.UTC(2026, 11, 4, h, m) - 5.5 * 3_600_000;
}

function installFetchMock(symbol: string, opts: { bars5m: unknown[]; newsAgeMs: number }) {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  resetMarketDataCache();

  const dailyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 2490 + i * 2,
    h: 2530 + i * 2,
    l: 2480 + i * 2,
    c: 2500 + i * 2,
    v: 3_000_000,
  }));
  const niftyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 25000 + i * 5,
    h: 25100 + i * 5,
    l: 24950 + i * 5,
    c: 25000 + i * 5,
    v: 0,
  }));

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown) =>
      new Response(JSON.stringify(b), { status: 200, headers: { "content-type": "application/json" } });

    if (u.includes(`/v1/quote/NSE:${symbol}`)) {
      return json({
        instrument: `NSE:${symbol}`,
        ltp: 2560,
        bid: 2559.9,
        ask: 2560.1,
        volume: 3_500_000,
        prev_close: 2500,
        ohlc: { open: 2515, high: 2562, low: 2510, close: 2560 },
        ts: istMs(15, 29),
        broker: "upstox",
      });
    }
    if (u.includes(`/v1/history/NSE:${symbol}`) && u.includes("timeframe=5m")) {
      return json({ instrument: `NSE:${symbol}`, timeframe: "5m", source: "gateway", bars: opts.bars5m });
    }
    if (u.includes(`/v1/history/NSE:${symbol}`)) {
      return json({ instrument: `NSE:${symbol}`, timeframe: "1d", source: "gateway", bars: dailyBars });
    }
    if (u.includes("/v1/history/IDX:NIFTY")) {
      return json({ instrument: "IDX:NIFTY", timeframe: "1d", source: "gateway", bars: niftyBars });
    }
    if (u.includes("/v1/news")) {
      return json({
        items: [
          {
            heading: `${symbol} wins large enterprise contract`,
            published_time: Date.now() - opts.newsAgeMs,
            article_link: "https://example.com/news",
          },
        ],
      });
    }
    if (u.includes("/v1/instruments/resolve")) {
      return json({ canonical_id: `NSE:${symbol}`, tick_size: 0.05 });
    }
    if (u.includes(`/v1/depth/NSE:${symbol}`)) {
      return json({ instrument: `NSE:${symbol}`, bids: [[2559.9, 1500]], asks: [[2560.1, 1200]] });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
}

test("missing intraday metrics never fall back to daily-percent VWAP, ORB, or freshness guesses", async () => {
  installFetchMock("NOMTA", { bars5m: [], newsAgeMs: 8 * 86_400_000 });
  setServerIntradayState(buildDemoScenario("no_trade"));

  const created = await createIndianCandidateInWorkspace({ symbol: "NOMTA", sector: "IT" });
  const c = created.candidate;

  assert.equal(c.dayChangePct, 2.4);
  assert.equal(c.filters.technicalSetup.vwapStatus, "Choppy Around VWAP");
  assert.equal(c.filters.technicalSetup.orbBreakoutWithVolume, false);
  assert.equal(c.filters.catalyst.isFreshNews, false);
});

test("measured intraday metrics drive the volatility gate timeframe and ATR value", async () => {
  const bars5m = Array.from({ length: 12 }, (_, i) => {
    const mins = 9 * 60 + 15 + i * 5;
    const isBreakout = i >= 6;
    return {
      t: istMs(Math.floor(mins / 60), mins % 60),
      o: isBreakout ? 2535 : 2515,
      h: isBreakout ? 2562 : 2528,
      l: isBreakout ? 2532 : 2510,
      c: isBreakout ? 2558 : 2522,
      v: isBreakout ? 65_000 : 20_000,
    };
  });
  installFetchMock("WITHMTA", { bars5m, newsAgeMs: 3_600_000 });
  setServerIntradayState(buildDemoScenario("no_trade"));

  const created = await createIndianCandidateInWorkspace({ symbol: "WITHMTA", sector: "IT" });
  const c = created.candidate;

  assert.ok((c.intradaySnapshot?.atr15m ?? 0) > 0);
  assert.equal(c.filters.volatility.atrTimeframe, "15m");
  assert.equal(c.filters.volatility.atr14, c.intradaySnapshot?.atr15m);
  assert.equal(c.filters.technicalSetup.vwapStatus, "Above VWAP (Support Holding)");
  assert.equal(c.filters.technicalSetup.orbBreakoutWithVolume, true);
  assert.equal(c.filters.catalyst.isFreshNews, true);
});

test("spec 0006: measured pace, range completeness, and news evidence ride the snapshot", async () => {
  const bars5m = Array.from({ length: 12 }, (_, i) => {
    const mins = 9 * 60 + 15 + i * 5;
    const isBreakout = i >= 6;
    return {
      t: istMs(Math.floor(mins / 60), mins % 60),
      o: isBreakout ? 2535 : 2515,
      h: isBreakout ? 2562 : 2528,
      l: isBreakout ? 2532 : 2510,
      c: isBreakout ? 2558 : 2522,
      v: isBreakout ? 65_000 : 20_000,
    };
  });
  installFetchMock("EVDMTA", { bars5m, newsAgeMs: 3_600_000 });
  setServerIntradayState(buildDemoScenario("no_trade"));

  const created = await createIndianCandidateInWorkspace({ symbol: "EVDMTA", sector: "IT" });
  const snap = created.candidate.intradaySnapshot;
  assert.ok(snap, "snapshot present");
  assert.equal(snap.orComplete, true, `09:15 bar present (session ${snap.sessionDate}) so the range is complete`);
  assert.ok(snap.volumePaceRatio !== null && snap.volumePaceRatio !== undefined && snap.volumePaceRatio > 0, `pace ${snap.volumePaceRatio}`);
  assert.equal(snap.volumePaceMethod, "elapsed-fraction", "no prior intraday bars in fixture");
  assert.ok((snap.newsEvidenceCount ?? 0) >= 1, "fresh headline stored as evidence");
  assert.equal(created.candidate.filters.liquidity.volumePaceRatio, snap.volumePaceRatio);
});

test("spec 0006: a manual candidate without measured blocks fails Gates 4 and 5 closed", () => {
  // A hand-built candidate (no gateway import) must never pass catalyst or
  // technical gates on its say-so: unverified stays unverified.
  const state = buildDemoScenario("no_trade");
  const manual = state.candidates[0];
  assert.equal(manual.intradaySnapshot, undefined);
  assert.equal(manual.filters.catalyst.passed, false);
  assert.equal(manual.filters.technicalSetup.passed, false);
});
