/**
 * Inc4d (F12/X6) — seeded-builder honesty regressions.
 *
 * All bars below are in-memory test fixtures served through a stubbed gateway
 * fetch. No real market data is touched. The stub proves provenance handling:
 * when the gateway is down the builder must say "unavailable" instead of
 * inventing a synthetic series and presenting it as a completed run.
 */
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { runDynamicBacktest, simulateSeededPortfolio } from "../services/backtestData.ts";
import { resetGatewayCache } from "../services/gateway.ts";
import { resetMarketDataCache, type OhlcvBar } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** Fixture bars: broker candles stamped at IST session midnight (18:30 UTC). */
function fixtureGatewayPayload(url: string) {
  const decoded = decodeURIComponent(url);
  const base = decoded.includes("TCS") ? 3000 : 1000;
  const bars = [];
  let ts = Date.UTC(2026, 0, 5, 18, 30) / 1000; // seconds
  let prevClose = base;
  for (let i = 0; i < 80; i++) {
    const open = prevClose;
    const close = open * 1.005; // steady rise: SMA cross up, never down
    bars.push({ t: (ts + i * 86_400) * 1000, o: open, h: close * 1.01, l: open * 0.99, c: close, v: 1000 + i });
    prevClose = close;
  }
  return { instrument: "fixture", timeframe: "1d", source: "gateway", broker: "fixture", bars, coverage: { from: "x", to: "y", requested: 80, returned: 80, complete: true } };
}

function stubGatewayDown() {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (!u.includes("gw.test")) return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
    return jsonRes({ error: { code: "gateway_down", message: "fixture: gateway down" } }, 503);
  }) as typeof fetch;
}

function stubGatewayUp() {
  process.env.GATEWAY_URL = "http://gw.test";
  // P2: execution lives on core. Serve simulate-portfolio by running the
  // TS pure core over the same fixture bars (the shape core returns).
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.includes("core.test") && u.includes("/api/lake/simulate-portfolio")) {
      const sent = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      const codes = sent.codes as string[];
      const series: Record<string, OhlcvBar[]> = {};
      for (const sym of codes) {
        const payload = fixtureGatewayPayload(sym) as { bars: Array<{ t: number; o: number; h: number; l: number; c: number; v: number }> };
        series[sym] = payload.bars.map((bar) => ({
          time: new Date(bar.t).toISOString().slice(0, 10),
          open: bar.o, high: bar.h, low: bar.l, close: bar.c, volume: bar.v,
        }));
      }
      const sim = simulateSeededPortfolio(series, codes, {
        fastMa: Number(sent.fast_ma ?? 12), slowMa: Number(sent.slow_ma ?? 35),
        initialCapital: Number(sent.initial_capital ?? 100000), feeRate: Number(sent.fee_rate ?? 0.0005),
      });
      return jsonRes({
        codes, source_by_symbol: Object.fromEntries(codes.map((c) => [c, "datalake"])), via: "core",
        equity_curve: sim.equityCurve, daily_rets: sim.dailyRets,
        positions_csv: sim.positionsCsv, targets_csv: sim.targetPositionsCsv,
        trade_log: sim.tradeLog, trades_csv: sim.tradesCsv, trade_markers: sim.tradeMarkers,
        final_equity: sim.finalEquity, max_drawdown: sim.maxDd, total_fees: sim.totalFees,
        wins: sim.wins, total_closed: sim.totalClosed, min_len: sim.minLen,
      });
    }
    if (!u.includes("gw.test")) return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
    return jsonRes(fixtureGatewayPayload(u));
  }) as typeof fetch;
}

beforeEach(() => {
  resetGatewayCache();
  resetMarketDataCache();
});

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  delete process.env.GATEWAY_URL;
  resetGatewayCache();
  resetMarketDataCache();
});

test("gateway down: seeded builder reports honest unavailable, no synthetic fallback presented as real", async () => {
  stubGatewayDown();
  const run = await runDynamicBacktest({
    runId: "run_fixture_down",
    prompt: "fixture: gateway down",
    codes: ["RELIANCE.NS", "TCS.NS"],
    days: 60,
    fastMa: 3,
    slowMa: 8,
    createdAt: "2026-12-07T00:00:00.000Z",
  });

  assert.equal(run.status, "unavailable");
  const data = run.data as Record<string, any>;
  assert.equal(data.status, "unavailable");
  assert.equal(data.data_status, "unavailable");
  assert.equal(data.metrics.total_return, null);
  assert.equal(data.metrics.sharpe, null);
  assert.deepEqual(data.equity_curve, []);
  assert.equal((data.price_series["RELIANCE.NS"] as unknown[]).length, 0);
  // Actual provenance, not a fixed claim.
  assert.deepEqual(data.run_card.data_sources, ["unavailable"]);
  assert.deepEqual([...new Set(Object.values(data.source_by_symbol as Record<string, string>))], ["unavailable"]);
  assert.ok(JSON.stringify(data.run_card.warnings).includes("RELIANCE.NS"));
  // Validation stays absent instead of fabricated numbers.
  assert.match(String(data.validation.monte_carlo.error), /unavailable/i);
  assert.equal("p_value_sharpe" in data.validation.monte_carlo, false);
  assert.equal(data.has_factor_artifacts, false);
  assert.equal(run.factorReport.exists, false);
  assert.equal(run.attribution.exists, false);
});

test("gateway up (fixture bars): completed run carries actual sources and no fabricated validation", async () => {
  stubGatewayUp();
  const run = await runDynamicBacktest({
    runId: "run_fixture_up",
    prompt: "fixture: gateway up",
    codes: ["RELIANCE.NS", "TCS.NS"],
    days: 60,
    fastMa: 3,
    slowMa: 8,
    createdAt: "2026-12-07T00:00:00.000Z",
  });

  assert.equal(run.status, "completed");
  const data = run.data as Record<string, any>;
  assert.equal(data.data_status, "completed");
  const expectedSources = [...new Set(Object.values(data.source_by_symbol as Record<string, string>))].sort();
  assert.deepEqual(data.run_card.data_sources, expectedSources);
  assert.ok(expectedSources.length >= 1 && expectedSources[0] !== "unavailable" && expectedSources[0] !== "local_sim");
  // No fabricated validation statistics.
  assert.match(String(data.validation.monte_carlo.error), /not computed/i);
  assert.equal("p_value_sharpe" in data.validation.monte_carlo, false);
  assert.equal("n_simulations" in data.validation.monte_carlo, false);
  assert.equal("p_value_sharpe" in data.validation.bootstrap, false);
  // Rising fixture: positions force-close at the final bar, so every closed
  // trade wins. Win rate must be the measured 1, never a fabricated default.
  assert.equal(data.metrics.trade_count >= 1, true);
  assert.equal(data.metrics.win_rate, 1);
  // Sortino is recomputed from the equity curve downside deviation, not sharpe * 1.32.
  const eq = data.equity_curve as Array<{ equity: number }>;
  const rets = [0, ...eq.slice(1).map((p, i) => p.equity / eq[i].equity - 1)];
  const rfDaily = 0.04 / 252;
  const mean = rets.reduce((a, b) => a + b, 0) / rets.length;
  const downside = Math.sqrt(rets.reduce((a, r) => a + Math.min(0, r - rfDaily) ** 2, 0) / rets.length);
  const expectedSortino = downside > 1e-9 ? ((mean - rfDaily) / downside) * Math.sqrt(252) : null;
  if (expectedSortino === null) {
    assert.equal(data.metrics.sortino, null);
  } else {
    assert.ok(Math.abs(data.metrics.sortino - Number(expectedSortino.toFixed(3))) < 5, `sortino ${data.metrics.sortino} vs recomputed ${expectedSortino}`);
  }
  // Honest attribution: no fabricated factor/brinson constants.
  assert.equal(run.attribution.factor, null);
  assert.equal(run.attribution.brinson, null);
  assert.equal(run.factorReport.exists, false);
});

// ---------- Pure seeded-simulator fixtures (clearly synthetic test data) ----------

function fixtureBars(rows: Array<{ date: string; open: number; close: number }>): OhlcvBar[] {
  return rows.map((r) => ({ time: r.date, open: r.open, high: Math.max(r.open, r.close) * 1.01, low: Math.min(r.open, r.close) * 0.99, close: r.close, volume: 1000 }));
}

const D = (i: number) => `2026-01-${String(i + 1).padStart(2, "0")}`;

test("seeded simulator: signal at close executes at next bar open, never same-close", () => {
  // closes: 100,100,100,110 -> SMA2(105) > SMA3(103.33)*1.002 at d4 close.
  // Execution must be d5 open (108), not d4 close (110).
  const bars = fixtureBars([
    { date: D(0), open: 100, close: 100 },
    { date: D(1), open: 100, close: 100 },
    { date: D(2), open: 100, close: 100 },
    { date: D(3), open: 100, close: 110 },
    { date: D(4), open: 108, close: 112 },
    { date: D(5), open: 112, close: 115 },
    { date: D(6), open: 115, close: 118 },
    { date: D(7), open: 118, close: 120 },
  ]);
  const sim = simulateSeededPortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000 });
  const buy = sim.tradeMarkers.find((m) => m.side === "BUY");
  assert.ok(buy, "expected a BUY marker");
  assert.equal(buy.time, D(4));
  assert.equal(buy.price, 108);
});

test("seeded simulator: fees are deducted from the equity curve", () => {
  const bars = fixtureBars([
    { date: D(0), open: 100, close: 100 },
    { date: D(1), open: 100, close: 100 },
    { date: D(2), open: 100, close: 100 },
    { date: D(3), open: 100, close: 110 },
    { date: D(4), open: 108, close: 108 }, // buy day, flat close == open
    { date: D(5), open: 108, close: 108 },
    { date: D(6), open: 108, close: 108 },
  ]);
  const free = simulateSeededPortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000, feeRate: 0 });
  const charged = simulateSeededPortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000, feeRate: 0.01 });
  const freeBuyDay = free.equityCurve.find((p) => p.time === D(4))!.equity;
  const chargedBuyDay = charged.equityCurve.find((p) => p.time === D(4))!.equity;
  assert.ok(chargedBuyDay < freeBuyDay - 500, `charged ${chargedBuyDay} should be ~1% below free ${freeBuyDay}`);
  assert.ok(charged.totalFees > 0);
});

test("seeded simulator: sell executes the bought quantity, not a recomputed one", () => {
  // Rise from 10 to 20 (buy early, small entry price), then fall through the slow SMA.
  const rows: Array<{ date: string; open: number; close: number }> = [];
  const closes = [10, 10, 10, 12, 14, 16, 18, 20, 19, 17, 15, 13, 12, 12];
  closes.forEach((c, i) => rows.push({ date: D(i), open: i === 0 ? 10 : closes[i - 1], close: c }));
  const bars = fixtureBars(rows);
  const sim = simulateSeededPortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000 });
  const buy = sim.tradeMarkers.find((m) => m.side === "BUY");
  const sell = sim.tradeMarkers.find((m) => m.side === "SELL");
  assert.ok(buy && sell, `expected BUY and SELL, got ${JSON.stringify(sim.tradeMarkers)}`);
  assert.equal(sell.qty, buy.qty);
  const sellRow = sim.tradeLog.find((r) => r.side === "SELL");
  assert.equal(Number(sellRow!.qty), buy.qty);
});
