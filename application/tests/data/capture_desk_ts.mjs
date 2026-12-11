// Capture script for desk_ts_parity.json: RUNS the TypeScript in
// vibe-trading/backend/services/intradayEdge.ts over fixed inputs and writes
// the outputs. Not endorsed as correct, only recorded as the parity oracle.
//
//   (cd vibe-trading && npm install)      # zod etc. must resolve
//   node application/tests/data/capture_desk_ts.mjs
//
// Node >= 22.18 (native type stripping). Non-finite numbers are written as
// the strings "NaN" / "Infinity" / "-Infinity" because JSON has no literal.
import { writeFileSync } from "node:fs";
import {
  calculatePositionPlan,
  classifyMacroSentiment,
  computeNoTradeDayVerdict,
  evaluateCandidateFilters,
} from "../../../vibe-trading/backend/services/intradayEdge.ts";

const enc = (_k, v) =>
  typeof v === "number" && !Number.isFinite(v) ? String(v) : v === undefined ? null : v;
const dec = (v) => (v === "NaN" || v === "Infinity" || v === "-Infinity" ? Number(v) : v);

const BASE = {
  price: 100, dayChangePct: 1, avgDailyVolume: 1_000_000, bid: 99.95, ask: 100,
  atr14: 2, atrTimeframe: "Daily", beta: 1.2, bookObserved: true, bidDepthQty: 1000,
  plannedQty: 100, chasingConfirmed: false, isCircuitProne: false, isT2T: false,
  isLowFreeFloat: false, corporateActionVerified: false, catalystType: "Earnings",
  isFreshNews: true, vwapStatus: "Above VWAP", orbBreakoutWithVolume: true,
  relativeStrengthVsNifty: "Outperforming",
};

function mk(p) {
  return {
    id: "c", symbol: "X", name: "X", sector: "S", source: "t", currentPrice: p.price,
    gapPct: 0, dayChangePct: p.dayChangePct, niftyChangePct: 0, near52WeekExtreme: false,
    chasingConfirmed: p.chasingConfirmed, status: "RAW",
    positionPlan: { calculatedQuantity: p.plannedQty },
    filters: {
      liquidity: { avgDailyVolume: p.avgDailyVolume, bidPrice: p.bid, askPrice: p.ask,
        bookObserved: p.bookObserved, bidDepthQty: p.bidDepthQty },
      volatility: { atr14: p.atr14, atrTimeframe: p.atrTimeframe, beta: p.beta },
      restrictions: { isCircuitProne: p.isCircuitProne, isT2T: p.isT2T,
        isLowFreeFloat: p.isLowFreeFloat, corporateActionVerified: p.corporateActionVerified },
      catalyst: { type: p.catalystType, isFreshNews: p.isFreshNews },
      technicalSetup: { vwapStatus: p.vwapStatus, orbBreakoutWithVolume: p.orbBreakoutWithVolume,
        relativeStrengthVsNifty: p.relativeStrengthVsNifty },
    },
  };
}

const gateSpecs = {
  "base-pass": {},
  "drop--14.99": { dayChangePct: -14.99 }, "drop--15": { dayChangePct: -15 },
  "drop--15.01": { dayChangePct: -15.01 },
  "drop--15-verified": { dayChangePct: -15, corporateActionVerified: true },
  "spread-0.25": { bid: 100, ask: 100.25 }, "spread-0.26": { bid: 100, ask: 100.26 },
  "spread-0.24": { bid: 100, ask: 100.24 },
  "spread-wide-book-unobserved": { bid: 100, ask: 101, bookObserved: false },
  "spread-wide-book-null": { bid: 100, ask: 101, bookObserved: null },
  "atr15-0.35": { atrTimeframe: "15m", atr14: 0.35 }, "atr15-0.34": { atrTimeframe: "15m", atr14: 0.34 },
  "atr15-2.5": { atrTimeframe: "15m", atr14: 2.5 }, "atr15-2.51": { atrTimeframe: "15m", atr14: 2.51 },
  "atr15-1.0": { atrTimeframe: "15m", atr14: 1.0 }, "atr15-5.5": { atrTimeframe: "15m", atr14: 5.5 },
  "atrD-1.0": { atr14: 1.0 }, "atrD-0.99": { atr14: 0.99 }, "atrD-5.5": { atr14: 5.5 },
  "atrD-5.51": { atr14: 5.51 }, "atrD-0.35": { atr14: 0.35 }, "atrD-2.51": { atr14: 2.51 },
  "vol-100000": { avgDailyVolume: 100000 }, "vol-99999": { avgDailyVolume: 99999 },
  "book-300": { bidDepthQty: 300 }, "book-299": { bidDepthQty: 299 }, "book-299.5": { bidDepthQty: 299.5 },
  "book-0": { bidDepthQty: 0 }, "book-null": { bidDepthQty: null },
  "book-qty0-thin": { bidDepthQty: 1, plannedQty: 0 },
  "beta-1.0": { beta: 1.0 }, "beta-0.99": { beta: 0.99 }, "beta-null": { beta: null },
  "price-50": { price: 50, bid: 49.99, ask: 50, atr14: 1 },
  "price-49.99": { price: 49.99, bid: 49.98, ask: 49.99, atr14: 1 },
  "ext-10": { dayChangePct: 10 }, "ext-9.99": { dayChangePct: 9.99 },
  "ext-10-chasing": { dayChangePct: 10, chasingConfirmed: true },
  "t2t-null": { isT2T: null }, "t2t-true": { isT2T: true },
  "circuit-null": { isCircuitProne: null }, "circuit-true": { isCircuitProne: true },
  "float-true": { isLowFreeFloat: true }, "float-null": { isLowFreeFloat: null },
  "catalyst-none": { catalystType: "None", isFreshNews: false },
  "catalyst-stale": { isFreshNews: false },
  "tech-choppy": { vwapStatus: "Choppy Around VWAP" }, "tech-no-orb": { orbBreakoutWithVolume: false },
  "tech-weak-rs": { relativeStrengthVsNifty: "In-Line / Weak" },
  "multi-fail": { avgDailyVolume: 10, bid: 100, ask: 102, atr14: 0.1, isT2T: true, dayChangePct: -20 },
  "nf-atr-nan": { atr14: NaN }, "nf-atr-inf": { atr14: Infinity }, "nf-atr-neg-inf": { atr14: -Infinity },
  "nf-bid-nan": { bid: NaN }, "nf-ask-inf": { ask: Infinity }, "nf-price-nan": { price: NaN },
  "nf-volume-nan": { avgDailyVolume: NaN }, "nf-daychange-nan": { dayChangePct: NaN },
};
const gates = Object.entries(gateSpecs).map(([label, over]) => {
  const input = { ...BASE, ...over };
  const { filters, summary } = evaluateCandidateFilters(mk(input));
  return { label, input, output: { summary, spread: filters.liquidity.spread,
    atrPctOfPrice: filters.volatility.atrPctOfPrice,
    passed: [filters.liquidity.passed, filters.volatility.passed, filters.restrictions.passed,
      filters.catalyst.passed, filters.technicalSetup.passed] } };
});

const macro = [];
for (const us of [-5, -1, -0.76, -0.75, -0.74, -0.26, -0.25, -0.24, 0, 0.24, 0.25, 0.26, 0.74, 0.75, 0.76, 2])
  for (const gift of ["Positive", "Flat", "Negative"])
    for (const crude of ["Up", "Flat", "Down"])
      for (const dollar of ["Up", "Flat", "Down"]) {
        const input = { usMarketsChangePct: us, giftNiftyBias: gift, crudeOilTrend: crude, dollarIndexTrend: dollar };
        macro.push({ input, output: classifyMacroSentiment(input) });
      }

const failing = { ...BASE, catalystType: "None", isFreshNews: false };
const verdictSpecs = {
  "no-candidates": { manual: false, cands: [] },
  "no-candidates-manual": { manual: true, cands: [] },
  "all-failing": { manual: false, cands: [failing, failing] },
  "one-passing": { manual: false, cands: [failing, BASE] },
  "all-passing": { manual: false, cands: [BASE] },
  "manual-override-with-passing": { manual: true, cands: [BASE] },
  "unknown-t2t-only": { manual: false, cands: [{ ...BASE, isT2T: null }] },
};
const verdicts = Object.entries(verdictSpecs).map(([label, { manual, cands }]) => ({
  label, manual, candidates: cands.map((c) => ({ ...BASE, ...c })),
  output: computeNoTradeDayVerdict({
    tradingDay: { manualNoTradeOverride: manual }, candidates: cands.map((c) => mk({ ...BASE, ...c })),
  }),
}));

const SZ = { totalCapital: 100000, maxRiskPct: 1, plannedEntry: 500, plannedStopLoss: 490,
  options: { plannedTarget: 520, tickSize: 0.05, side: "LONG", productMode: "MIS" } };
const sizeSpecs = {
  "cnc-short": { totalCapital: 200000, maxRiskPct: 0.5, plannedEntry: 2500, plannedStopLoss: 2550,
    options: { plannedTarget: 2400, tickSize: 0.05, side: "SHORT", productMode: "CNC" } },
  "tick-0.1": { plannedEntry: 123.46, plannedStopLoss: 120.07, options: { ...SZ.options, plannedTarget: 130.04, tickSize: 0.1 } },
  "tick-0.01": { plannedEntry: 77.777, plannedStopLoss: 75.123, options: { ...SZ.options, plannedTarget: 80.555, tickSize: 0.01 } },
  "tick-0.5": { plannedEntry: 1001.3, plannedStopLoss: 990.2, options: { ...SZ.options, plannedTarget: 1020.8, tickSize: 0.5 } },
  "tick-bad-negative": { options: { ...SZ.options, tickSize: -1 } },
  "tick-tie-0.025": { plannedEntry: 100.025, plannedStopLoss: 99.025, options: { ...SZ.options, plannedTarget: 101.025 } },
  "shrink-step-large-qty": { totalCapital: 5_000_000, maxRiskPct: 2, plannedEntry: 20, plannedStopLoss: 19.9,
    options: { ...SZ.options, plannedTarget: 20.5 } },
  "shrink-tight-sl": { totalCapital: 100000, maxRiskPct: 1, plannedEntry: 500, plannedStopLoss: 499.5,
    options: { ...SZ.options, plannedTarget: 501 } },
  "shrink-small-qty": { totalCapital: 3000, maxRiskPct: 1, plannedEntry: 100, plannedStopLoss: 90 },
  "shrink-single-step": { totalCapital: 100000, maxRiskPct: 0.1, plannedEntry: 100, plannedStopLoss: 99.5 },
  "qty-zero": { totalCapital: 100, plannedEntry: 500, plannedStopLoss: 490 },
  "zero-risk": { plannedEntry: 500, plannedStopLoss: 500 },
  "sl-zero": { plannedStopLoss: 0 },
  "no-target": { options: { ...SZ.options, plannedTarget: undefined } },
  "target-wrong-side": { options: { ...SZ.options, plannedTarget: 480 } },
  "risk-pct-low-clamp": { maxRiskPct: 0 }, "risk-pct-high-clamp": { maxRiskPct: 50 },
  "nan-capital": { totalCapital: NaN }, "nan-entry": { plannedEntry: NaN },
  "nan-sl": { plannedStopLoss: NaN }, "inf-target": { options: { ...SZ.options, plannedTarget: Infinity } },
  "short-mis-no-target": { plannedEntry: 500, plannedStopLoss: 510, options: { side: "SHORT", productMode: "MIS" } },
};
const sizing = Object.entries(sizeSpecs).map(([label, over]) => {
  const input = { ...SZ, ...over };
  const p = calculatePositionPlan(input.totalCapital, input.maxRiskPct, input.plannedEntry,
    input.plannedStopLoss, "", input.options);
  return { label, input, output: p };
});

writeFileSync(new URL("./desk_ts_parity.json", import.meta.url), JSON.stringify({
  generated_by: "application/tests/data/capture_desk_ts.mjs (runs vibe-trading/backend/services/intradayEdge.ts)",
  gates, macro, verdicts, sizing,
}, enc, 1));
console.log({ gates: gates.length, macro: macro.length, verdicts: verdicts.length, sizing: sizing.length });
