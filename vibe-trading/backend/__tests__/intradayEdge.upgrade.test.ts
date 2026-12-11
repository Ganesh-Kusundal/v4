import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";
import { resetGatewayCache } from "../services/gateway.ts";
import { priceRoundTrip } from "../services/intradayFees.ts";
import { resetMarketDataCache } from "../services/marketData.ts";
import {
  buildDemoScenario,
  calculatePositionPlan,
  createIndianCandidateInWorkspace,
  refreshIndianCandidateInWorkspace,
  resetServerIntradayStateFromDisk,
  setServerIntradayState,
} from "../services/intradayEdge.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.INTRADAY_STATE_PATH;
});

test("calculatePositionPlan computes MIS 5x margin, statutory charges, tick rounding, and net R:R", () => {
  const mis = calculatePositionPlan(100_000, 1.0, 1000.03, 990.02, "test", {
    productMode: "MIS",
    plannedTarget: 1020.04,
    tickSize: 0.05,
  });
  assert.equal(mis.plannedEntry, 1000.05);
  assert.equal(mis.plannedStopLoss, 990);
  assert.equal(mis.plannedTarget, 1020.05);
  assert.equal(mis.productMode, "MIS");
  assert.equal(mis.marginMultiple, 5);
  assert.ok(mis.calculatedQuantity > 0);
  assert.equal(mis.marginRequired, Number((mis.capitalDeployed / 5).toFixed(2)));
  assert.ok((mis.estimatedCharges ?? 0) > 50);
  assert.ok((mis.breakevenMovePct ?? 0) > 0);
  assert.ok((mis.netRewardRatio ?? 0) > 1.8 && (mis.netRewardRatio ?? 0) < 2.05);

  const cnc = calculatePositionPlan(100_000, 1.0, 1000, 990, "test", {
    productMode: "CNC",
    plannedTarget: 1020,
    tickSize: 0.05,
  });
  assert.equal(cnc.marginMultiple, 1);
  assert.equal(cnc.marginRequired, cnc.capitalDeployed);
  assert.ok((cnc.estimatedCharges ?? 0) > (mis.estimatedCharges ?? 0));
});

// W1C T5 (D11): one fee model in calculatePositionPlan. estimatedCharges (and
// the net R:R built on it) must use the same priceRoundTrip as the sizing
// loop and feesAtTarget — for a SHORT the analytics helper hardcoded a LONG
// round trip, so STT landed on the wrong leg.
test("plan uses one fee model", () => {
  const short = calculatePositionPlan(100_000, 1.0, 825, 833, "test", {
    productMode: "MIS",
    plannedTarget: 800,
    side: "SHORT",
  });
  assert.ok(short.calculatedQuantity > 0);
  const expected = priceRoundTrip("SHORT", short.plannedEntry, 800, short.calculatedQuantity, "MIS").total;
  assert.equal(short.estimatedCharges, expected);
  assert.equal(short.feesAtTarget, expected);
  assert.equal(
    short.breakevenMovePct,
    Number(((expected / (short.calculatedQuantity * short.plannedEntry)) * 100).toFixed(3)),
  );

  const long = calculatePositionPlan(100_000, 1.0, 825, 817, "test", {
    productMode: "MIS",
    plannedTarget: 850,
    side: "LONG",
  });
  assert.ok(long.calculatedQuantity > 0);
  assert.equal(
    long.estimatedCharges,
    priceRoundTrip("LONG", long.plannedEntry, 850, long.calculatedQuantity, "MIS").total,
  );
  assert.equal(long.estimatedCharges, long.feesAtTarget);
});

test("workspace persists atomically to INTRADAY_STATE_PATH and survives disk reload", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "intraday-persist-"));
  const stateFile = path.join(tmpDir, "state.json");
  process.env.INTRADAY_STATE_PATH = stateFile;

  const custom = buildDemoScenario("no_trade");
  custom.activeDemo = "custom";
  custom.tradingDay.date = "2026-12-04";
  setServerIntradayState(custom);

  assert.equal(fs.existsSync(stateFile), true);
  // Reset in-memory state to default, then reload from disk
  delete process.env.INTRADAY_STATE_PATH;
  setServerIntradayState(buildDemoScenario("active_banking"));

  process.env.INTRADAY_STATE_PATH = stateFile;
  const reloaded = resetServerIntradayStateFromDisk();
  assert.equal(reloaded.state.tradingDay.date, "2026-12-04");
  assert.equal(reloaded.state.activeDemo, "custom");

  fs.rmSync(tmpDir, { recursive: true, force: true });
});

test("createIndianCandidateInWorkspace and refresh populate real 5m VWAP, ORB, 15m ATR, OLS beta & news", async () => {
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

  const istMs = (h: number, m: number) => Date.UTC(2026, 11, 4, h, m) - 5.5 * 3_600_000;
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

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown) =>
      new Response(JSON.stringify(b), { status: 200, headers: { "content-type": "application/json" } });

    if (u.includes("/v1/quote/NSE:REALTEST")) {
      return json({
        instrument: "NSE:REALTEST",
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
    if (u.includes("/v1/history/NSE:REALTEST") && u.includes("timeframe=5m")) {
      return json({ instrument: "NSE:REALTEST", timeframe: "5m", source: "gateway", bars: bars5m });
    }
    if (u.includes("/v1/history/NSE:REALTEST")) {
      return json({ instrument: "NSE:REALTEST", timeframe: "1d", source: "gateway", bars: dailyBars });
    }
    if (u.includes("/v1/history/IDX:NIFTY")) {
      return json({ instrument: "IDX:NIFTY", timeframe: "1d", source: "gateway", bars: niftyBars });
    }
    if (u.includes("/v1/news")) {
      return json({
        items: [
          {
            heading: "RealTest wins ₹1,200 Cr enterprise cloud contract",
            published_time: Date.now() - 3_600_000,
            article_link: "https://example.com/realtest",
          },
        ],
      });
    }
    if (u.includes("/v1/instruments/resolve")) {
      return json({ canonical_id: "NSE:REALTEST", tick_size: 0.05 });
    }
    if (u.includes("/v1/depth/NSE:REALTEST")) {
      return json({
        instrument: "NSE:REALTEST",
        bids: [[2559.9, 1500]],
        asks: [[2560.1, 1200]],
      });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;

  setServerIntradayState(buildDemoScenario("no_trade"));
  const created = await createIndianCandidateInWorkspace({ symbol: "REALTEST", sector: "IT" });
  assert.equal(created.alreadyExists, false);
  const c = created.candidate;
  assert.equal(c.filters.catalyst.isFreshNews, true);
  assert.ok(c.filters.catalyst.description.includes("enterprise cloud contract"));
  assert.equal(c.filters.technicalSetup.vwapStatus, "Above VWAP (Support Holding)");
  assert.equal(c.filters.technicalSetup.orbBreakoutWithVolume, true);
  assert.ok(c.intradaySnapshot);
  assert.equal(c.intradaySnapshot?.orb15High, 2528);
  assert.equal(c.intradaySnapshot?.orb15Low, 2510);
  assert.ok((c.intradaySnapshot?.atr15m ?? 0) > 0);
  assert.equal(c.intradaySnapshot?.tickSize, 0.05);
  assert.equal(c.intradaySnapshot?.newsHeadlines?.length, 1);

  const refreshed = await refreshIndianCandidateInWorkspace(c.id);
  assert.ok(refreshed);
  assert.equal(refreshed.candidate.symbol, "REALTEST");
});
