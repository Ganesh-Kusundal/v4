/**
 * Inc4d (F13/X6) — TS simulator chronology regressions.
 *
 * Pure in-memory fixture bars only (clearly synthetic test data, fed to the
 * simulator's pure core). No market data is loaded.
 *
 * Chronology contract: prior-bar signal executes at today's open, THEN
 * intrabar protection (stop/target) is evaluated on the whole bar — including
 * a position opened at that same open. When one bar touches both stop and
 * target, the conservative stop-first fill is used.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { simulateBacktest, type BacktestParamsLike } from "../services/backtestEngine.ts";
import type { OhlcvBar } from "../services/marketData.ts";

function bar(date: string, open: number, high: number, low: number, close: number): OhlcvBar {
  return { time: date, open, high, low, close, volume: 1000 };
}

const BASE: BacktestParamsLike = {
  symbol: "AAA.NS",
  strategy: "sma_crossover",
  fast_period: 2,
  slow_period: 3,
  rsi_oversold: 32,
  rsi_overbought: 68,
  bollinger_std: 2,
  position_size_pct: 100,
  stop_loss_pct: 8,
  take_profit_pct: 0,
  commission_bps: 0,
  slippage_bps: 0,
  initial_capital: 100_000,
  risk_free_rate_pct: 0,
  lookback_days: 252,
  start_date: null,
  end_date: null,
};

test("entry at today's open can stop out on the entry bar itself", () => {
  // closes 100,100,100,110 => prior-bar SMA signal long at d5 open (108).
  // Entry-day bar range 108..112 / 95..112: low 95 <= stop 108*0.92=99.36.
  // Old order (protection before entry) could never stop out here.
  const bars = [
    bar("2026-01-01", 100, 101, 99, 100),
    bar("2026-01-02", 100, 101, 99, 100),
    bar("2026-01-03", 100, 101, 99, 100),
    bar("2026-01-04", 100, 111, 99, 110),
    bar("2026-01-05", 108, 112, 95, 60),
    bar("2026-01-06", 60, 61, 59, 60),
    bar("2026-01-07", 60, 61, 59, 60),
  ];
  const trades = simulateBacktest(bars, BASE).trades;
  assert.equal(trades.length, 1);
  assert.equal(trades[0].entry_date, "2026-01-05");
  assert.equal(trades[0].exit_date, "2026-01-05");
  assert.equal(trades[0].exit_reason, "stop_loss");
  assert.equal(trades[0].exit_price, 99.36);
});

test("both stop and target touched in one bar: conservative stop-first fill", () => {
  const bars = [
    bar("2026-01-01", 100, 101, 99, 100),
    bar("2026-01-02", 100, 101, 99, 100),
    bar("2026-01-03", 100, 101, 99, 100),
    bar("2026-01-04", 100, 111, 99, 110),
    bar("2026-01-05", 100, 130, 90, 60), // stop 92 and target 110 both inside range
    bar("2026-01-06", 60, 61, 59, 60),
    bar("2026-01-07", 60, 61, 59, 60),
  ];
  const trades = simulateBacktest(bars, { ...BASE, take_profit_pct: 10 }).trades;
  assert.equal(trades.length, 1);
  assert.equal(trades[0].exit_reason, "stop_loss");
  assert.equal(trades[0].exit_price, 92);
});

test("gap below stop fills at the open, worse than the stop level", () => {
  const bars = [
    bar("2026-01-01", 100, 101, 99, 100),
    bar("2026-01-02", 100, 101, 99, 100),
    bar("2026-01-03", 100, 101, 99, 100),
    bar("2026-01-04", 100, 111, 99, 110),
    bar("2026-01-05", 100, 101, 99, 100), // enter at 100, no hit
    bar("2026-01-06", 85, 86, 84, 85), // gaps to 85 < stop 92
    bar("2026-01-07", 85, 86, 84, 85),
  ];
  const trades = simulateBacktest(bars, BASE).trades;
  assert.equal(trades.length, 1);
  assert.equal(trades[0].exit_reason, "stop_loss");
  assert.equal(trades[0].exit_price, 85);
});

test("prior-bar signal is kept: entry uses today's open, not yesterday's close", () => {
  const bars = [
    bar("2026-01-01", 100, 101, 99, 100),
    bar("2026-01-02", 100, 101, 99, 100),
    bar("2026-01-03", 100, 101, 99, 100),
    bar("2026-01-04", 100, 111, 99, 110), // signal forms at this close
    bar("2026-01-05", 105, 106, 104, 105), // must enter here at 105
    bar("2026-01-06", 105, 106, 104, 100),
    bar("2026-01-07", 100, 101, 99, 95),
  ];
  const trades = simulateBacktest(bars, { ...BASE, stop_loss_pct: 0 }).trades;
  const closed = trades.find((t) => t.exit_reason === "signal" || t.exit_reason === "end_of_window");
  assert.ok(closed, `expected end_of_window trade, got ${JSON.stringify(trades)}`);
  assert.equal(closed.entry_date, "2026-01-05");
  assert.equal(closed.entry_price, 105);
});

test("currency-neutral money fields for .NS; *_usd kept only as documented legacy aliases", () => {
  const bars = [
    bar("2026-01-01", 100, 101, 99, 100),
    bar("2026-01-02", 100, 101, 99, 100),
    bar("2026-01-03", 100, 101, 99, 100),
    bar("2026-01-04", 100, 111, 99, 110),
    bar("2026-01-05", 105, 106, 104, 105),
    bar("2026-01-06", 105, 106, 104, 105),
    bar("2026-01-07", 106, 107, 105, 106),
  ];
  const sim = simulateBacktest(bars, { ...BASE, stop_loss_pct: 0, commission_bps: 5 });
  assert.equal(sim.metrics.currency, "INR");
  assert.equal(typeof sim.metrics.net_profit, "number");
  assert.equal(sim.metrics.net_profit_usd, sim.metrics.net_profit); // legacy alias, documented
  assert.equal(sim.metrics.total_fees_usd, sim.metrics.total_fees);
  assert.ok(sim.trades.length >= 1);
  assert.equal(sim.trades[0].pnl, sim.trades[0].pnl_usd);
  // No losing trade exists in this fixture, so profit factor is undefined (null), never 99.9.
  assert.equal(sim.metrics.profit_factor, null);
});
