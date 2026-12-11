// W0 T3 (single-process refactor): capture current TS outputs over a fixed
// input table into tests/golden/fixtures/ts_parity/*.json. Running this test
// (re)writes the fixtures; the values are today's behavior, recorded as the
// parity oracle for the later Python ports — not endorsed as correct.
//
// Indicators/options were captured in wave 0 (W0 T3). Sizing/gates/fees
// were captured at the END of wave 1 by INT, after W1C (corrections C11/R9),
// so they record post-W1C behavior (one fee model, null vol/regime).

import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { test } from "node:test";

import {
  calculatePositionPlan,
  evaluateCandidateFilters,
  type StockCandidate,
} from "../services/intradayEdge.ts";
import { calculateNseIntradayCharges } from "../services/intradayAnalytics.ts";
import { priceRoundTrip } from "../services/intradayFees.ts";
import {
  olsBeta,
  sessionVwap,
  wilderAtr,
} from "../services/intradayIndicators.ts";
import { bsmPriceAndGreeks } from "../services/optionsMath.ts";
import type { IntradayBar } from "../services/marketData.ts";

const OUT_DIR = new URL("../../../tests/golden/fixtures/ts_parity/", import.meta.url);

function bar(
  time: string,
  o: number,
  h: number,
  l: number,
  c: number,
  v: number,
): IntradayBar {
  return { time, open: o, high: h, low: l, close: c, volume: v };
}

const VWAP_BARS: IntradayBar[] = [
  bar("2026-12-04T09:15:00", 100, 110, 90, 100, 1000),
  bar("2026-12-04T09:30:00", 100, 120, 95, 115, 2000),
  bar("2026-12-04T09:45:00", 115, 115, 100, 105, 1000),
  bar("2026-12-07T09:15:00", 200, 210, 190, 200, 0),
  bar("2026-12-07T09:30:00", 200, 220, 195, 215, 500),
];

// 20 bars, close rising 100..119, fixed range 2 around the close.
const ATR_BARS: IntradayBar[] = Array.from({ length: 20 }, (_, i) =>
  bar(
    `2026-12-04T09:${String(15 + i).padStart(2, "0")}:00`,
    100 + i,
    101 + i,
    99 + i,
    100 + i,
    1000,
  ),
);

// 40 daily closes each: stock = 100 + 0.8i + pattern, bench = 200 + 0.4i + pattern.
const STOCK_CLOSES: number[] = Array.from({ length: 40 }, (_, i) => 100 + 0.8 * i + (i % 3));
const BENCH_CLOSES: number[] = Array.from({ length: 40 }, (_, i) => 200 + 0.4 * i + (i % 2));

const OPTION_CASES = [
  { label: "atm-call", optionType: "call", S: 100, K: 100, T: 0.25, r: 0.06, sigma: 0.2, q: 0 },
  { label: "atm-put", optionType: "put", S: 100, K: 100, T: 0.25, r: 0.06, sigma: 0.2, q: 0 },
  { label: "itm-call", optionType: "call", S: 100, K: 90, T: 0.5, r: 0.06, sigma: 0.25, q: 0.01 },
  { label: "otm-put", optionType: "put", S: 100, K: 110, T: 0.5, r: 0.06, sigma: 0.3, q: 0 },
  { label: "deep-otm-call", optionType: "call", S: 100, K: 150, T: 0.1, r: 0.06, sigma: 0.15, q: 0 },
] as const;

test("capture TS parity fixtures into tests/golden/fixtures/ts_parity", () => {
  const indicators = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note:
      "W0 T3 capture of current TS outputs over fixed inputs. Sizing/gates/fees " +
      "fixtures were captured separately at end of wave 1 (corrections C11/R9).",
    functions: {
      sessionVwap: [{ label: "hand-fixture-with-day-reset", bars: VWAP_BARS, output: sessionVwap(VWAP_BARS) }],
      wilderAtr: [
        { label: "rising-20-bars-period-14", bars: ATR_BARS, period: 14, output: wilderAtr(ATR_BARS, 14) },
        { label: "too-few-bars-period-14", bars: ATR_BARS.slice(0, 13), period: 14, output: wilderAtr(ATR_BARS.slice(0, 13), 14) },
      ],
      olsBeta: [
        {
          label: "forty-closes",
          stockCloses: STOCK_CLOSES,
          benchCloses: BENCH_CLOSES,
          output: olsBeta(STOCK_CLOSES, BENCH_CLOSES),
        },
        {
          label: "too-few-pairs",
          stockCloses: [100, 101],
          benchCloses: [100, 101],
          output: olsBeta([100, 101], [100, 101]),
        },
      ],
    },
  };

  const options = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note: "W0 T3 capture of bsmPriceAndGreeks (Black-Scholes-Merton) over fixed inputs.",
    functions: {
      bsmPriceAndGreeks: OPTION_CASES.map((c) => ({
        label: c.label,
        input: { optionType: c.optionType, S: c.S, K: c.K, T: c.T, r: c.r, sigma: c.sigma, q: c.q },
        output: bsmPriceAndGreeks(c.optionType, c.S, c.K, c.T, c.r, c.sigma, c.q),
      })),
    },
  };

  // --- End-of-wave-1 capture (INT, C11): sizing / gates / fees, post-W1C ---
  const sizingCases = [
    { label: "long-mis", totalCapital: 100000, maxRiskPct: 1, plannedEntry: 500, plannedStopLoss: 490, options: { plannedTarget: 520, tickSize: 0.05, side: "LONG" as const, productMode: "MIS" as const } },
    { label: "short-mis", totalCapital: 100000, maxRiskPct: 1, plannedEntry: 500, plannedStopLoss: 510, options: { plannedTarget: 480, tickSize: 0.05, side: "SHORT" as const, productMode: "MIS" as const } },
    { label: "long-cnc", totalCapital: 200000, maxRiskPct: 0.5, plannedEntry: 2500, plannedStopLoss: 2450, options: { plannedTarget: 2600, tickSize: 0.05, side: "LONG" as const, productMode: "CNC" as const } },
  ];
  const sizing = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note: "End-of-wave-1 capture (C11) of calculatePositionPlan post-W1C (single fee model).",
    functions: {
      calculatePositionPlan: sizingCases.map((c) => ({
        label: c.label,
        input: { totalCapital: c.totalCapital, maxRiskPct: c.maxRiskPct, plannedEntry: c.plannedEntry, plannedStopLoss: c.plannedStopLoss, options: c.options },
        output: calculatePositionPlan(c.totalCapital, c.maxRiskPct, c.plannedEntry, c.plannedStopLoss, "", c.options),
      })),
    },
  };

  const candidate = (
    label: string,
    mutate: (c: StockCandidate) => void,
  ): { label: string; candidate: StockCandidate } => {
    const price = 500;
    const plan = calculatePositionPlan(100000, 1, price, 490, "", { plannedTarget: 520 });
    const c = {
      id: `cand_${label}`,
      symbol: "FIXTURETEST",
      name: "Fixture Test",
      sector: "Testing",
      source: "Sector Peer",
      currentPrice: price,
      gapPct: 0.5,
      dayChangePct: 1.2,
      niftyChangePct: 0.4,
      near52WeekExtreme: false,
      chasingConfirmed: true,
      status: "RAW",
      filters: {
        liquidity: { avgDailyVolume: 5000000, bidPrice: 499.95, askPrice: 500.05, spread: 0.1, passed: true },
        volatility: { atr14: 7.5, atrTimeframe: "Daily", atrPctOfPrice: 1.5, beta: 1.1, passed: true },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: { type: "Sector News", description: "x", isFreshNews: true, passed: true },
        technicalSetup: { vwapStatus: "Above VWAP (Support Holding)", orbTimeframe: "15m", orbBreakoutWithVolume: true, relativeStrengthVsNifty: "Strong Outperformer", passed: true },
      },
      positionPlan: plan,
    } as unknown as StockCandidate;
    mutate(c);
    return { label, candidate: c };
  };
  const gateCases = [
    candidate("all-pass", () => {}),
    candidate("circuit-unknown", (c) => { c.filters.restrictions.isCircuitProne = null; }),
    candidate("t2t", (c) => { c.filters.restrictions.isT2T = true; }),
    candidate("illiquid", (c) => { c.filters.liquidity.avgDailyVolume = 1000; }),
  ];
  const gates = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note: "End-of-wave-1 capture (C11) of evaluateCandidateFilters post-W1C (fail-closed gates).",
    functions: {
      evaluateCandidateFilters: gateCases.map((g) => ({
        label: g.label,
        input: g.candidate,
        output: evaluateCandidateFilters(g.candidate),
      })),
    },
  };

  const feeCases = [
    { label: "long-mis-500", side: "LONG" as const, entry: 500, exit: 520, quantity: 100, product: "MIS" as const },
    { label: "short-mis-500", side: "SHORT" as const, entry: 500, exit: 480, quantity: 100, product: "MIS" as const },
    { label: "long-cnc-2500", side: "LONG" as const, entry: 2500, exit: 2600, quantity: 40, product: "CNC" as const },
  ];
  const feeRows = feeCases.map((c) => {
    const roundTrip = priceRoundTrip(c.side, c.entry, c.exit, c.quantity, c.product);
    const legacy = calculateNseIntradayCharges(c.quantity, c.entry, c.exit, c.product);
    return {
      label: c.label,
      input: { side: c.side, entry: c.entry, exit: c.exit, quantity: c.quantity, product: c.product },
      priceRoundTrip: roundTrip,
      calculateNseIntradayCharges: legacy,
    };
  });
  const fees = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note: "End-of-wave-1 capture (C11). known_disagreements compares the two fee surfaces per case (existing behavior disagreements, recorded not resolved).",
    functions: {
      priceRoundTrip: feeRows.map((r) => ({ label: r.label, input: r.input, output: r.priceRoundTrip })),
      calculateNseIntradayCharges: feeRows.map((r) => ({ label: r.label, input: r.input, output: r.calculateNseIntradayCharges })),
    },
    known_disagreements: feeRows
      .filter((r) => Math.abs(r.priceRoundTrip.total - r.calculateNseIntradayCharges.totalCharges) > 0.005)
      .map((r) => ({
        label: r.label,
        priceRoundTrip_total: r.priceRoundTrip.total,
        calculateNseIntradayCharges_total: r.calculateNseIntradayCharges.totalCharges,
        note: "Totals differ between the two fee surfaces for this case (post-W1C capture).",
      })),
  };

  mkdirSync(OUT_DIR, { recursive: true });
  writeFileSync(new URL("indicators.json", OUT_DIR), JSON.stringify(indicators, null, 2) + "\n");
  writeFileSync(new URL("options.json", OUT_DIR), JSON.stringify(options, null, 2) + "\n");
  writeFileSync(new URL("sizing.json", OUT_DIR), JSON.stringify(sizing, null, 2) + "\n");
  writeFileSync(new URL("gates.json", OUT_DIR), JSON.stringify(gates, null, 2) + "\n");
  writeFileSync(new URL("fees.json", OUT_DIR), JSON.stringify(fees, null, 2) + "\n");

  assert.ok(Array.isArray(indicators.functions.sessionVwap[0].output));
  assert.equal(indicators.functions.wilderAtr[1].output, null);
  assert.equal(indicators.functions.olsBeta[1].output.beta, null);
  assert.ok(options.functions.bsmPriceAndGreeks.length === OPTION_CASES.length);
});
