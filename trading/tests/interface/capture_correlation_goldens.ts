/**
 * One-time golden capture for the P2 correlation parity suite.
 * Runs the TS computeCorr over fixture returns for both methods and the
 * full computeCorrelationAnalysis-shaped matrix/regime via the pure
 * helpers exported from marketData. Writes golden/correlation.json.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { computeCorr } from "../../../vibe-trading/backend/services/marketData.ts";
import type { OhlcvBar } from "../../../vibe-trading/backend/services/marketData.ts";

const root = resolve(import.meta.dirname, "../../..");
function loadBars(name: string): OhlcvBar[] {
  const fx = JSON.parse(
    readFileSync(resolve(root, `trading/tests/interface/golden/${name}.json`), "utf-8"),
  ) as { bars: Array<Record<string, number | string>> };
  return fx.bars.map((b) => ({ ...b, volume: 1000 })) as OhlcvBar[];
}

const series: Record<string, OhlcvBar[]> = {
  "FIXTURE.NS": loadBars("simulate_fixture"),
  "FIXTURE2.NS": loadBars("portfolio_fixture"),
  "FIXTURE3.NS": loadBars("correlation_fixture"),
};

function alignedReturns(sym: string, dates: string[]): number[] {
  const byDate = new Map(series[sym].map((b) => [b.time, b.close]));
  const closes = dates.map((d) => byDate.get(d)!);
  const rets: number[] = [];
  for (let i = 1; i < closes.length; i++) rets.push((closes[i] - closes[i - 1]) / Math.max(1e-9, closes[i - 1]));
  return rets;
}

const codes = Object.keys(series);
const common = series[codes[0]]
  .map((b) => b.time)
  .filter((d) => codes.every((c) => series[c].some((b) => b.time === d)))
  .sort();
const rets = Object.fromEntries(codes.map((c) => [c, alignedReturns(c, common)]));

function matrixFor(method: "pearson" | "spearman") {
  return codes.map((row, i) =>
    codes.map((col, j) => (i === j ? 1 : computeCorr(rets[row], rets[col], method))),
  );
}

const out = {
  labels: codes,
  common_dates: common.length,
  pearson: matrixFor("pearson"),
  spearman: matrixFor("spearman"),
};
const path = resolve(root, "trading/tests/interface/golden/correlation.json");
writeFileSync(path, JSON.stringify(out, null, 2) + "\n");
console.log(`wrote ${path} pearson00=${out.pearson[0][0]} pearson01=${out.pearson[0][1]}`);
