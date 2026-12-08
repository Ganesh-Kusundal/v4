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

import { runDynamicBacktest } from "../services/backtestData.ts";
import { resetGatewayCache } from "../services/gateway.ts";
import { resetMarketDataCache, type OhlcvBar } from "../services/marketData.ts";


interface SeededTradeMarker {
  time: string;
  code: string;
  side: "BUY" | "SELL";
  price: number;
  qty: number;
  reason: string;
}

interface SeededSimulation {
  equityCurve: Array<{ time: string; equity: number; drawdown: number }>;
  dailyRets: number[];
  positionsCsv: Array<Record<string, string>>;
  targetPositionsCsv: Array<Record<string, string>>;
  tradeLog: Array<Record<string, string>>;
  tradesCsv: Array<Record<string, string>>;
  tradeMarkers: SeededTradeMarker[];
  finalEquity: number;
  maxDd: number;
  totalFees: number;
  wins: number;
  totalClosed: number;
  alignedDates: string[];
  minLen: number;
}

function computeSma(bars: OhlcvBar[], period: number): Array<{ time: string; value: number }> {
  const out: Array<{ time: string; value: number }> = [];
  let sum = 0;
  for (let i = 0; i < bars.length; i++) {
    sum += bars[i].close;
    if (i >= period) sum -= bars[i - period].close;
    if (i >= period - 1) {
      out.push({ time: bars[i].time, value: Number((sum / period).toFixed(4)) });
    }
  }
  return out;
}


function stubCorePortfolio(
  priceSeries: Record<string, OhlcvBar[]>,
  codes: string[],
  opts: { fastMa: number; slowMa: number; initialCapital?: number; feeRate?: number },
): SeededSimulation {
  const { fastMa, slowMa } = opts;
  const initialCapital = opts.initialCapital ?? 100_000;
  const feeRate = opts.feeRate ?? 0.0005;

  const indicatorSeries: Record<string, Record<string, Array<{ time: string; value: number }>>> = {};
  for (const sym of codes) {
    const bars = priceSeries[sym] ?? [];
    indicatorSeries[sym] = {
      [`SMA_${fastMa}`]: computeSma(bars, fastMa),
      [`SMA_${slowMa}`]: computeSma(bars, slowMa),
    };
  }

  const primaryBars = priceSeries[codes[0]] ?? [];
  const minLen = codes.length > 0 ? Math.min(...codes.map((c) => (priceSeries[c] ?? []).length)) : 0;
  const alignedDates = primaryBars.slice(-minLen).map((b) => b.time);

  const smaLookup = new Map<string, { fast: Map<string, number>; slow: Map<string, number> }>();
  for (const sym of codes) {
    smaLookup.set(sym, {
      fast: new Map(indicatorSeries[sym][`SMA_${fastMa}`].map((p) => [p.time, p.value])),
      slow: new Map(indicatorSeries[sym][`SMA_${slowMa}`].map((p) => [p.time, p.value])),
    });
  }

  let cash = initialCapital;
  let peak = initialCapital;
  let maxDd = 0;
  let totalFees = 0;
  const equityCurve: SeededSimulation["equityCurve"] = [];
  const dailyRets: number[] = [];
  const positionsCsv: Array<Record<string, string>> = [];
  const targetPositionsCsv: Array<Record<string, string>> = [];
  const tradeLog: Array<Record<string, string>> = [];
  const tradesCsv: Array<Record<string, string>> = [];
  const tradeMarkers: SeededTradeMarker[] = [];

  const heldQty = new Map<string, number>();
  const entryPrice = new Map<string, number>();
  const entryFee = new Map<string, number>();
  let wins = 0;
  let totalClosed = 0;

  // Pending signals formed at a close, executed at the next bar's open.
  const pending = new Map<string, "BUY" | "SELL">();

  for (let i = 0; i < minLen; i++) {
    const dt = alignedDates[i];
    const offset = (sym: string) => (priceSeries[sym] ?? []).length - minLen + i;

    // 1. Execute pending signals from the prior close at today's open.
    for (const sym of codes) {
      const action = pending.get(sym);
      if (!action) continue;
      pending.delete(sym);
      const bar = priceSeries[sym][offset(sym)];
      const execPrice = bar.open > 0 ? bar.open : bar.close;
      if (action === "BUY" && !heldQty.has(sym)) {
        const budget = cash / Math.max(1, codes.length);
        const fee = budget * feeRate;
        const qty = Math.max(1, Math.floor((budget - fee) / execPrice));
        const cost = qty * execPrice + fee;
        if (cost <= cash) {
          cash -= cost;
          totalFees += fee;
          heldQty.set(sym, qty);
          entryPrice.set(sym, execPrice);
          entryFee.set(sym, fee);
          tradeMarkers.push({ time: dt, code: sym, side: "BUY", price: execPrice, qty, reason: `SMA${fastMa} crossed above SMA${slowMa} (prior close)` });
          const row = { timestamp: dt, symbol: sym, side: "BUY", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: "0.00" };
          tradeLog.push(row);
          tradesCsv.push(row);
        }
      } else if (action === "SELL" && heldQty.has(sym)) {
        const qty = heldQty.get(sym)!; // Sell exactly what was bought.
        const ep = entryPrice.get(sym) ?? execPrice;
        const ef = entryFee.get(sym) ?? 0;
        const fee = qty * execPrice * feeRate;
        const pnl = (execPrice - ep) * qty - ef - fee;
        cash += qty * execPrice - fee;
        totalFees += fee;
        totalClosed++;
        if (pnl > 0) wins++;
        heldQty.delete(sym);
        entryPrice.delete(sym);
        entryFee.delete(sym);
        tradeMarkers.push({ time: dt, code: sym, side: "SELL", price: execPrice, qty, reason: `SMA${fastMa} crossed below SMA${slowMa} (prior close)` });
        const row = { timestamp: dt, symbol: sym, side: "SELL", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: pnl.toFixed(2) };
        tradeLog.push(row);
        tradesCsv.push(row);
      }
    }

    // 2. Mark-to-close equity (cash is already net of executed fees).
    let holdings = 0;
    for (const sym of codes) {
      const qty = heldQty.get(sym);
      if (qty) holdings += qty * priceSeries[sym][offset(sym)].close;
    }
    const equity = cash + holdings;
    if (equity > peak) peak = equity;
    const dd = peak > 0 ? (equity - peak) / peak : 0;
    if (dd < maxDd) maxDd = dd;
    const prevEquity = equityCurve.length > 0 ? equityCurve[equityCurve.length - 1].equity : initialCapital;
    dailyRets.push(i === 0 ? 0 : prevEquity > 0 ? equity / prevEquity - 1 : 0);
    equityCurve.push({ time: dt, equity: Number(equity.toFixed(2)), drawdown: Number(dd.toFixed(5)) });

    // 3. Evaluate today's close signals for the next open (never same-bar).
    if (i < minLen - 1) {
      for (const sym of codes) {
        const f = smaLookup.get(sym)!.fast.get(dt);
        const s = smaLookup.get(sym)!.slow.get(dt);
        if (f === undefined || s === undefined) continue;
        if (!heldQty.has(sym) && f > s * 1.002) pending.set(sym, "BUY");
        else if (heldQty.has(sym) && f < s * 0.998) pending.set(sym, "SELL");
      }
    }

    const posRow: Record<string, string> = { timestamp: dt };
    const tgtRow: Record<string, string> = { timestamp: dt };
    for (const sym of codes) {
      const w = heldQty.has(sym) ? (1 / codes.length).toFixed(4) : "0.0000";
      posRow[sym] = w;
      tgtRow[sym] = w;
    }
    positionsCsv.push(posRow);
    targetPositionsCsv.push(tgtRow);
  }

  // Force-close anything still open at the final close so win rate is realized.
  const finalDate = alignedDates[minLen - 1] ?? "";
  for (const sym of codes) {
    const qty = heldQty.get(sym);
    if (!qty) continue;
    const bar = priceSeries[sym][(priceSeries[sym] ?? []).length - 1];
    const execPrice = bar?.close ?? 0;
    if (execPrice <= 0) continue;
    const ep = entryPrice.get(sym) ?? execPrice;
    const ef = entryFee.get(sym) ?? 0;
    const fee = qty * execPrice * feeRate;
    const pnl = (execPrice - ep) * qty - ef - fee;
    cash += qty * execPrice - fee;
    totalFees += fee;
    totalClosed++;
    if (pnl > 0) wins++;
    heldQty.delete(sym);
    tradeMarkers.push({ time: finalDate, code: sym, side: "SELL", price: execPrice, qty, reason: "end_of_window" });
    const row = { timestamp: finalDate, symbol: sym, side: "SELL", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: pnl.toFixed(2) };
    tradeLog.push(row);
    tradesCsv.push(row);
  }
  if (equityCurve.length > 0) {
    equityCurve[equityCurve.length - 1] = {
      ...equityCurve[equityCurve.length - 1],
      equity: Number(cash.toFixed(2)),
    };
  }

  return { equityCurve, dailyRets, positionsCsv, targetPositionsCsv, tradeLog, tradesCsv, tradeMarkers, finalEquity: cash, maxDd, totalFees, wins, totalClosed, alignedDates, minLen };
}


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
      const sim = stubCorePortfolio(series, codes, {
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
  const sim = stubCorePortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000 });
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
  const free = stubCorePortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000, feeRate: 0 });
  const charged = stubCorePortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000, feeRate: 0.01 });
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
  const sim = stubCorePortfolio({ "AAA.NS": bars }, ["AAA.NS"], { fastMa: 2, slowMa: 3, initialCapital: 100_000 });
  const buy = sim.tradeMarkers.find((m) => m.side === "BUY");
  const sell = sim.tradeMarkers.find((m) => m.side === "SELL");
  assert.ok(buy && sell, `expected BUY and SELL, got ${JSON.stringify(sim.tradeMarkers)}`);
  assert.equal(sell.qty, buy.qty);
  const sellRow = sim.tradeLog.find((r) => r.side === "SELL");
  assert.equal(Number(sellRow!.qty), buy.qty);
});
