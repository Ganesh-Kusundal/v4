/**
 * One-time golden capture for the P2 simulator parity suite.
 * Runs the TS simulateBacktest pure core over the shared fixture bars and
 * writes golden/simulate.json. Re-run only when the fixture changes.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { simulateBacktest, type BacktestParamsLike } from "../../../vibe-trading/backend/services/backtestEngine.ts";

const root = resolve(import.meta.dirname, "../../..");
const fixture = JSON.parse(
  readFileSync(resolve(root, "trading/tests/interface/golden/simulate_fixture.json"), "utf-8"),
) as {
  symbol: string;
  bars: Array<{ time: string; open: number; high: number; low: number; close: number }>;
  cases: Record<string, BacktestParamsLike>;
};

const bars = fixture.bars.map((b) => ({ ...b, volume: 1000 }));
const out: Record<string, unknown> = {};
for (const [name, params] of Object.entries(fixture.cases)) {
  out[name] = simulateBacktest(bars, { ...params, symbol: fixture.symbol });
}
const path = resolve(root, "trading/tests/interface/golden/simulate.json");
writeFileSync(path, JSON.stringify(out, null, 2) + "\n");
console.log(`wrote ${path} (${Object.keys(out).length} cases)`);
