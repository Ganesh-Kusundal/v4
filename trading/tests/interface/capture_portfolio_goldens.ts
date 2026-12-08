/**
 * One-time golden capture for the P2 portfolio parity suite.
 * Runs the TS simulateSeededPortfolio pure core over the shared fixtures
 * and writes golden/portfolio.json. Re-run only when fixtures change.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { simulateSeededPortfolio } from "../../../vibe-trading/backend/services/backtestData.ts";

const root = resolve(import.meta.dirname, "../../..");
function load(name: string) {
  return JSON.parse(
    readFileSync(resolve(root, `trading/tests/interface/golden/${name}.json`), "utf-8"),
  ) as { symbol: string; bars: Array<Record<string, unknown>> };
}

const a = load("simulate_fixture");
const b = load("portfolio_fixture");
const barsA = a.bars.map((bar) => ({ ...bar, volume: 1000 }));
const barsB = b.bars.map((bar) => ({ ...bar, volume: 1000 }));

const sim = simulateSeededPortfolio(
  { [a.symbol]: barsA, [b.symbol]: barsB },
  [a.symbol, b.symbol],
  { fastMa: 12, slowMa: 35, initialCapital: 100000, feeRate: 0.0005 },
);

const out = {
  equity_curve: sim.equityCurve,
  daily_rets: sim.dailyRets,
  trade_markers: sim.tradeMarkers,
  trade_log: sim.tradeLog,
  final_equity: sim.finalEquity,
  max_drawdown: sim.maxDd,
  total_fees: sim.totalFees,
  wins: sim.wins,
  total_closed: sim.totalClosed,
  min_len: sim.minLen,
};
const path = resolve(root, "trading/tests/interface/golden/portfolio.json");
writeFileSync(path, JSON.stringify(out, null, 2) + "\n");
console.log(`wrote ${path} trades=${sim.tradeMarkers.length} final=${sim.finalEquity}`);
