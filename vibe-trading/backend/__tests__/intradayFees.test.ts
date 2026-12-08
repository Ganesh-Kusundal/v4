import assert from "node:assert/strict";
import { test } from "node:test";

import { priceIntradayLeg, priceRoundTrip } from "../services/intradayFees.ts";
import { calculatePositionPlan } from "../services/intradayEdge.ts";

// Parity vectors generated 2026-12-08 from
// tradex_execution.fees INTRADAY_SCHEDULE.breakdown (Python 3.13):
// [side, price, qty, broker, exchange, sebi, stamp, stt, gst, total]
const VECTORS: Array<[string, number, number, number, number, number, number, number, number, number]> = [
  ["BUY", 500, 100, 15.0, 1.73, 0.1, 1.5, 0.0, 3.03, 21.36],
  ["SELL", 490, 100, 14.7, 1.69, 0.1, 1.47, 12.25, 2.97, 33.18],
  ["BUY", 2500, 40, 20.0, 3.45, 0.2, 3.0, 0.0, 4.26, 30.91],
  ["SELL", 2540, 37, 20.0, 3.24, 0.19, 2.82, 23.5, 4.22, 53.97],
  ["SELL", 500, 100, 15.0, 1.73, 0.1, 1.5, 12.5, 3.03, 33.86],
];

test("priceIntradayLeg matches Python INTRADAY_SCHEDULE vectors to 2 decimals", () => {
  for (const [side, price, qty, broker, exchange, sebi, stamp, stt, gst, total] of VECTORS) {
    const leg = priceIntradayLeg(side as "BUY" | "SELL", price, qty);
    assert.equal(leg.brokerage, broker, `${side} ${price}x${qty} brokerage`);
    assert.equal(leg.exchange, exchange, `${side} ${price}x${qty} exchange`);
    assert.equal(leg.sebi, sebi, `${side} ${price}x${qty} sebi`);
    assert.equal(leg.stampDuty, stamp, `${side} ${price}x${qty} stamp`);
    assert.equal(leg.stt, stt, `${side} ${price}x${qty} stt`);
    assert.equal(leg.gst, gst, `${side} ${price}x${qty} gst`);
    assert.equal(leg.total, total, `${side} ${price}x${qty} total`);
  }
});

test("priceRoundTrip sums entry and exit legs (LONG buy-sell, SHORT sell-buy)", () => {
  const long = priceRoundTrip("LONG", 500, 490, 100);
  assert.equal(long.total, 21.36 + 33.18);
  const short = priceRoundTrip("SHORT", 500, 510, 100);
  // SELL 500x100 = 33.86 (vector above); BUY 510x100: turnover 51000,
  // broker min(15.30,20)=15.30, exchange 1.76, sebi 0.10, stamp 1.53,
  // stt 0, gst 18% of (15.30+1.76+0.10)=3.09 -> total 21.78.
  assert.equal(short.total, 33.86 + 21.78);
});

test("sizer quantity is net of round-trip fees at the stop", () => {
  // Fee-free floor would be 100000*1%/10 = 100 shares. Fees at the stop are
  // positive, so the costed quantity must be below 100 and risk+fees must
  // respect the 1000 rupee budget.
  const plan = calculatePositionPlan(100_000, 1, 500, 490, "parity", {
    productMode: "MIS",
    tickSize: 0.05,
  });
  assert.ok(plan.calculatedQuantity < 100, `quantity ${plan.calculatedQuantity} must be fee-net`);
  assert.ok(plan.calculatedQuantity > 0);
  const riskAtStop = plan.calculatedQuantity * plan.riskPerShare + (plan.feesAtStop ?? 0);
  assert.ok(riskAtStop <= plan.maxRiskAmount + 1e-9, `${riskAtStop} <= ${plan.maxRiskAmount}`);
  assert.ok((plan.feesAtStop ?? 0) > 0);
  assert.equal(plan.side, "LONG", "existing plans default to LONG");
});

test("breakeven sits above entry for LONG and below entry for SHORT (spec 0006 AC-9)", () => {
  const long = calculatePositionPlan(100_000, 1, 500, 490, "", {
    productMode: "MIS",
    plannedTarget: 520,
    tickSize: 0.05,
  });
  assert.ok(long.breakevenPrice !== null && long.breakevenPrice !== undefined && long.breakevenPrice > 500);
  assert.ok(long.feesAtTarget !== null && long.feesAtTarget !== undefined && long.feesAtTarget > 0);
  const short = calculatePositionPlan(100_000, 1, 500, 510, "", {
    productMode: "MIS",
    side: "SHORT",
    plannedTarget: 480,
    tickSize: 0.05,
  });
  assert.equal(short.side, "SHORT");
  assert.ok(short.breakevenPrice !== null && short.breakevenPrice !== undefined && short.breakevenPrice < 500);
  // Lone target null: quantity still sized from stop risk, feesAtTarget null.
  const noTarget = calculatePositionPlan(100_000, 1, 500, 490, "", { productMode: "MIS", tickSize: 0.05 });
  assert.equal(noTarget.feesAtTarget ?? null, null);
  assert.ok(noTarget.calculatedQuantity > 0);
});
