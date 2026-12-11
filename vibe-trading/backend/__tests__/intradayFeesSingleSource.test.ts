import assert from "node:assert/strict";
import { test } from "node:test";

import { calculateNseIntradayCharges } from "../services/intradayAnalytics.ts";
import { calculatePositionPlan } from "../services/intradayEdge.ts";
import { priceRoundTrip } from "../services/intradayFees.ts";

// Hand-computed from execution/src/tradex_execution/fees.py (per-leg q2 half-up),
// qty 100, buy 1000, sell 1010:
//  buy  (100000): brok 20 (cap) + exch 3.45 + sebi 0.20 + stamp 3.00 + gst 4.26 = 30.91
//  sell (101000): brok 20 (cap) + exch 3.48 + sebi 0.20 + stamp 3.03 + gst 4.26 = 30.97
//  MIS STT: sell only 25.25 -> total 87.13
//  CNC STT: 0.1% both legs 100 + 101 = 201 -> total 262.88
test("exact path is product aware (MIS vs CNC)", () => {
  const mis = priceRoundTrip("LONG", 1000, 1010, 100, "MIS");
  assert.equal(mis.stt, 25.25);
  assert.equal(mis.total, 87.13);
  const cnc = priceRoundTrip("LONG", 1000, 1010, 100, "CNC");
  assert.equal(cnc.stt, 201);
  assert.equal(cnc.total, 262.88);
});

test("float entry point agrees with the exact path for MIS and CNC", () => {
  for (const product of ["MIS", "CNC"] as const) {
    const exact = priceRoundTrip("LONG", 1000, 1010, 100, product);
    const f = calculateNseIntradayCharges(100, 1000, 1010, product);
    assert.equal(f.totalCharges, exact.total, product);
    assert.equal(f.stt, exact.stt, product);
    assert.equal(f.brokerage, exact.brokerage, product);
    assert.equal(f.stampDuty, exact.stampDuty, product);
    assert.equal(f.gst, exact.gst, product);
  }
  // A case where one rounding on combined turnover differs from per-leg rounding.
  const exact = priceRoundTrip("LONG", 333.35, 334.15, 7, "MIS");
  assert.equal(calculateNseIntradayCharges(7, 333.35, 334.15, "MIS").totalCharges, exact.total);
});

test("CNC sizing prices the stop with delivery STT, not the intraday schedule", () => {
  const plan = calculatePositionPlan(1_000_000, 1, 1000, 990, "", { productMode: "CNC" });
  assert.ok(plan.calculatedQuantity > 0);
  const qty = plan.calculatedQuantity;
  assert.equal(plan.feesAtStop, priceRoundTrip("LONG", 1000, 990, qty, "CNC").total);
  assert.notEqual(plan.feesAtStop, priceRoundTrip("LONG", 1000, 990, qty, "MIS").total);
});
