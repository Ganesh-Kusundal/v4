import assert from "node:assert/strict";
import { test } from "node:test";

import { evaluateCandidateFilters } from "../services/intradayEdge.ts";
import type { StockCandidate } from "../services/intradayEdge.ts";

function candidate(over: {
  price?: number;
  bid?: number;
  ask?: number;
  avgDailyVolume?: number;
  bookObserved?: boolean;
  bidDepthQty?: number | null;
  plannedQty?: number;
}): StockCandidate {
  const price = over.price ?? 500;
  const base = {
    id: "cand_test",
    symbol: "LIQTEST",
    name: "Liquidity Test",
    sector: "Testing",
    source: "Sector Peer" as const,
    currentPrice: price,
    gapPct: 0.5,
    dayChangePct: 1.2,
    niftyChangePct: 0.4,
    near52WeekExtreme: false,
    chasingConfirmed: true,
    status: "RAW" as const,
    positionPlan: {
      totalCapital: 100_000,
      maxRiskPct: 1,
      maxRiskAmount: 1_000,
      plannedEntry: price,
      plannedStopLoss: price - 10,
      riskPerShare: 10,
      calculatedQuantity: over.plannedQty ?? 100,
      capitalDeployed: price * (over.plannedQty ?? 100),
      capitalAllocationPct: (price * (over.plannedQty ?? 100) * 100) / 100_000,
      keyLevelsNote: "",
    },
  };
  return {
    ...base,
    filters: {
      liquidity: {
        avgDailyVolume: over.avgDailyVolume ?? 5_000_000,
        bidPrice: over.bid ?? price,
        askPrice: over.ask ?? price + 0.05,
        spread: (over.ask ?? price + 0.05) - (over.bid ?? price),
        passed: true,
        ...(over.bookObserved === undefined ? {} : { bookObserved: over.bookObserved }),
        ...(over.bidDepthQty === undefined ? {} : { bidDepthQty: over.bidDepthQty }),
      },
      volatility: {
        atr14: price * 0.015,
        atrTimeframe: "Daily",
        atrPctOfPrice: 1.5,
        beta: 1.1,
        passed: true,
      },
      restrictions: {
        isCircuitProne: false,
        isT2T: false,
        isLowFreeFloat: false,
        corporateActionVerified: true,
        passed: true,
      },
      catalyst: { type: "Sector News", description: "x", isFreshNews: true, passed: true },
      technicalSetup: {
        vwapStatus: "Above VWAP (Support Holding)",
        orbTimeframe: "15m",
        orbBreakoutWithVolume: true,
        relativeStrengthVsNifty: "Strong Outperformer",
        passed: true,
      },
    },
  } as StockCandidate;
}

const gate = (c: StockCandidate) => evaluateCandidateFilters(c).filters.liquidity;
const reasons = (c: StockCandidate) => evaluateCandidateFilters(c).summary.autoRejectReasons;

test("a real book's wide spread fails the liquidity gate", () => {
  const got = gate(candidate({ price: 500, bid: 500, ask: 502, bookObserved: true, bidDepthQty: 5_000 }));
  assert.equal(got.passed, false);
  assert.ok(reasons(candidate({ price: 500, bid: 500, ask: 502, bookObserved: true, bidDepthQty: 5_000 }))
    .some((r) => /spread/i.test(r)));
});

test("a synthesized tick is not treated as a verified spread", () => {
  // The draft's bid/ask are manufactured from price when the gateway had no
  // book; that must not read as a tight spread that passed inspection.
  const c = candidate({ price: 500, bid: 500, ask: 500.05, bookObserved: false, avgDailyVolume: 5_000_000 });
  assert.equal(gate(c).passed, true);
  assert.ok(reasons(c).every((r) => !/spread/i.test(r)));
});

test("a ₹10 stock is not rejected on a tick the code invented", () => {
  // The synthesized step is floored at ₹0.05, which is 0.5% of a ₹10 price —
  // wide enough to fail a spread test that never measured anything.
  const c = candidate({ price: 10, bid: 10, ask: 10.05, bookObserved: false, avgDailyVolume: 5_000_000 });
  assert.equal(gate(c).passed, true, reasons(c).join(" | "));
});

test("volume still decides when no book was observed", () => {
  const c = candidate({ price: 500, bid: 500, ask: 500.05, bookObserved: false, avgDailyVolume: 50_000 });
  assert.equal(gate(c).passed, false);
  assert.ok(reasons(c).some((r) => /volume/i.test(r)));
});

test("the top bid must cover the planned position", () => {
  const thin = candidate({ bookObserved: true, bidDepthQty: 20, plannedQty: 100 });
  assert.equal(gate(thin).passed, false);
  assert.ok(reasons(thin).some((r) => /top of book/i.test(r)), reasons(thin).join(" | "));

  const deep = candidate({ bookObserved: true, bidDepthQty: 400, plannedQty: 100 });
  assert.equal(gate(deep).passed, true);
});

test("a hand-entered candidate keeps the spread check", () => {
  // No book marker at all: the values came from a human or a demo day, so the
  // spread leg stays enforced exactly as before.
  const c = candidate({ price: 141, bid: 141, ask: 143, avgDailyVolume: 25_000 });
  assert.equal(gate(c).passed, false);
  assert.ok(reasons(c).some((r) => /spread/i.test(r)));
});

test("a book with no size reported judges on spread and volume only", () => {
  const c = candidate({ price: 500, bid: 500, ask: 500.1, bookObserved: true, bidDepthQty: null });
  assert.equal(gate(c).passed, true);
});
