import assert from "node:assert/strict";
import { test } from "node:test";

import {
  computeJournalAnalytics,
  type JournalEntry,
} from "../services/intradayEdge.ts";

function entry(partial: Partial<JournalEntry> & Pick<JournalEntry, "id" | "date" | "result" | "pnl">): JournalEntry {
  return {
    symbol: "TCS",
    sector: "IT",
    catalystType: "Sector News",
    marketSentiment: "Bullish",
    selectionReason: "fixture",
    criteriaScore: "5/5",
    entry: 100,
    stopLoss: 95,
    processFollowed: true,
    notes: "",
    ...partial,
  };
}

// Wins 3000, 1000; losses -1000, -3000; one Breakeven (0); one No-Trade.
const ENTRIES: JournalEntry[] = [
  entry({ id: "w1", date: "2026-12-01", result: "Profit", pnl: 3000 }),
  entry({ id: "l1", date: "2026-12-02", result: "Loss", pnl: -1000 }),
  entry({ id: "b1", date: "2026-12-03", result: "Breakeven", pnl: 0 }),
  entry({ id: "w2", date: "2026-12-01", result: "Profit", pnl: 1000 }),
  entry({ id: "l2", date: "2026-12-04", result: "Loss", pnl: -3000 }),
  entry({ id: "n1", date: "2026-12-04", result: "No-Trade", pnl: 0 }),
];

test("journal expectancy: avg win/loss, payoff ratio, expectancy per trade (spec 0006 AC-13)", () => {
  const got = computeJournalAnalytics(ENTRIES);
  assert.equal(got.avgWin, 2000);
  assert.equal(got.avgLoss, -2000);
  assert.equal(got.payoffRatio, 1);
  // Expectancy over trades (Breakeven included, No-Trade excluded):
  // net 0 over 5 trades = 0.
  assert.equal(got.expectancyPerTrade, 0);
  assert.equal(got.tradeCount, 5);
  assert.equal(got.overallWinRatePct, 40, "2 wins of 5 trades (Breakeven counts as a trade)");
});

test("journal equity curve is cumulative by date, stable for equal dates, trades only", () => {
  const got = computeJournalAnalytics(ENTRIES);
  // Ordered by date; same-date insertion order kept (w1 before w2 on 12-01).
  assert.deepEqual(got.equityCurve, [
    { date: "2026-12-01", cumulativePnl: 3000 },
    { date: "2026-12-01", cumulativePnl: 4000 },
    { date: "2026-12-02", cumulativePnl: 3000 },
    { date: "2026-12-03", cumulativePnl: 3000 },
    { date: "2026-12-04", cumulativePnl: 0 },
  ]);
});

test("journal expectancy handles empty and win-only ledgers without fabrication", () => {
  const empty = computeJournalAnalytics([]);
  assert.equal(empty.avgWin, 0);
  assert.equal(empty.avgLoss, 0);
  assert.equal(empty.payoffRatio, null, "no losses means payoff is undefined, not infinite");
  assert.equal(empty.expectancyPerTrade, 0);
  assert.deepEqual(empty.equityCurve, []);
  const winsOnly = computeJournalAnalytics([
    entry({ id: "a", date: "2026-12-01", result: "Profit", pnl: 500 }),
  ]);
  assert.equal(winsOnly.payoffRatio, null);
  assert.equal(winsOnly.expectancyPerTrade, 500);
});
