/**
 * The sector panel's summary line ranks the sector list, and the metric the panel
 * is showing.
 *
 * Reported in the 2026-12-03 live check: "NSE Sector Performance … Nifty sectoral
 * indices ranked by 3M return" printed `Laggard GOLDBEES.NS -18.6%`. The list it
 * was computed over was the benchmark list (`breadth.top_performer`/`laggard` from
 * the overview API), so a gold ETF sat at the bottom of it; the sector rows
 * themselves were correct.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { rankSectorExtremes } from "../../shared/marketView.ts";

const SECTORS = [
  { symbol: "^CNXPHARMA", name: "Nifty Pharma", return_period_pct: 11.6, return_5d_pct: -1.2 },
  { symbol: "^NSEBANK", name: "Nifty Bank", return_period_pct: 4.1, return_5d_pct: 0.4 },
  { symbol: "^CNXIT", name: "Nifty IT", return_period_pct: 1.8, return_5d_pct: 2.8 },
  { symbol: "^CNXFMCG", name: "Nifty FMCG", return_period_pct: -3.4, return_5d_pct: 0.9 },
];

/** The rows the faulty line ranked over: the benchmark list, gold ETF included. */
const BENCHMARKS = [
  { symbol: "^NSEI", name: "Nifty 50", return_period_pct: 29.5, return_5d_pct: 1.1 },
  { symbol: "GOLDBEES.NS", name: "Gold BeES (INR)", return_period_pct: -18.6, return_5d_pct: 0.6 },
];

test("the panel's leader and laggard are rows of the list it was given", () => {
  const ranked = rankSectorExtremes(SECTORS, "period");
  assert.equal(ranked.leader?.symbol, "^CNXPHARMA");
  assert.equal(ranked.laggard?.symbol, "^CNXFMCG");
  // No benchmark can appear when the caller passes sectors — the reported
  // `Laggard GOLDBEES.NS` is unreachable from the sector panel now.
  const symbols = [ranked.leader?.symbol, ranked.laggard?.symbol];
  assert.deepEqual(symbols, ["^CNXPHARMA", "^CNXFMCG"]);
  assert.ok(!symbols.some((s) => BENCHMARKS.some((b) => b.symbol === s)));
});

test("the ranking follows the metric the panel is showing", () => {
  const period = rankSectorExtremes(SECTORS, "period");
  const fiveDay = rankSectorExtremes(SECTORS, "5d");

  assert.equal(fiveDay.leader?.symbol, "^CNXIT", "2.8% is the best 5D momentum");
  assert.equal(fiveDay.laggard?.symbol, "^CNXPHARMA", "-1.2% is the worst, despite the best 3M return");
  assert.notEqual(fiveDay.laggard?.symbol, period.laggard?.symbol);

  // `period` is the panel's default metric.
  assert.deepEqual(rankSectorExtremes(SECTORS), period);
});

test("an empty sector list has no winner to name", () => {
  assert.deepEqual(rankSectorExtremes([], "period"), { leader: null, laggard: null });
});

test("a row with no usable return is skipped, not sorted as NaN", () => {
  const rows = [
    { symbol: "^NSEBANK", name: "Nifty Bank", return_period_pct: 4.1, return_5d_pct: 0.4 },
    { symbol: "^CNXAUTO", name: "Nifty Auto", return_period_pct: Number.NaN, return_5d_pct: 0.1 },
  ];
  const ranked = rankSectorExtremes(rows, "period");
  assert.equal(ranked.leader?.symbol, "^NSEBANK");
  assert.equal(ranked.laggard?.symbol, "^NSEBANK", "the only rankable row is both ends");
});

test("the caller decides the list, so a benchmark ranking stays possible elsewhere", () => {
  // Documents the contract rather than the fix: the function ranks what it is
  // given. Passing the benchmark list still yields benchmark extremes, which is
  // what `breadth.top_performer`/`laggard` are for.
  const ranked = rankSectorExtremes(BENCHMARKS, "period");
  assert.equal(ranked.laggard?.symbol, "GOLDBEES.NS");
});
