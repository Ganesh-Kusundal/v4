import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { coreRestrictions } from "../services/coreClient.ts";
import { evaluateCandidateFilters, type StockCandidate } from "../services/intradayEdge.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

function candidate(restrictions: StockCandidate["filters"]["restrictions"], dayChangePct = 1.2): StockCandidate {
  const price = 500;
  return {
    id: "cand_restr",
    symbol: "RESTRTEST",
    name: "Restriction Test",
    sector: "Testing",
    source: "Sector Peer",
    currentPrice: price,
    gapPct: 0.5,
    dayChangePct,
    niftyChangePct: 0.4,
    near52WeekExtreme: false,
    chasingConfirmed: true,
    status: "RAW",
    filters: {
      liquidity: {
        avgDailyVolume: 5_000_000,
        bidPrice: 499.95,
        askPrice: 500.05,
        spread: 0.1,
        passed: true,
      },
      volatility: {
        atr14: 7.5,
        atrTimeframe: "Daily",
        atrPctOfPrice: 1.5,
        beta: 1.1,
        passed: true,
      },
      restrictions,
      catalyst: { type: "Sector News", description: "x", isFreshNews: true, passed: true },
      technicalSetup: {
        vwapStatus: "Above VWAP (Support Holding)",
        orbTimeframe: "15m",
        orbBreakoutWithVolume: true,
        relativeStrengthVsNifty: "Strong Outperformer",
        passed: true,
      },
    },
    positionPlan: {
      totalCapital: 100_000,
      maxRiskPct: 1,
      maxRiskAmount: 1_000,
      plannedEntry: price,
      plannedStopLoss: 490,
      riskPerShare: 10,
      calculatedQuantity: 100,
      capitalDeployed: price * 100,
      capitalAllocationPct: 50,
      keyLevelsNote: "",
    },
  } as StockCandidate;
}

test("Gate 3 fails closed when circuit status is unknown", () => {
  const evaluated = evaluateCandidateFilters(
    candidate({
      isCircuitProne: null,
      isT2T: false,
      isLowFreeFloat: false,
      corporateActionVerified: true,
      passed: true,
    }),
  );
  assert.equal(evaluated.filters.restrictions.passed, false);
  assert.ok(evaluated.summary.autoRejectReasons.some((r) => r.includes("Circuit status unverified")));
});

test("Gate 3 warns but passes when only free float is unknown", () => {
  const evaluated = evaluateCandidateFilters(
    candidate({
      isCircuitProne: false,
      isT2T: false,
      isLowFreeFloat: null,
      corporateActionVerified: true,
      passed: true,
    }),
  );
  assert.equal(evaluated.filters.restrictions.passed, true);
  assert.ok(evaluated.summary.warnings.some((w) => w.includes("Free float unverified")));
});

test("Gate 3 fails an abnormal drop when corporate action state is unknown", () => {
  const evaluated = evaluateCandidateFilters(
    candidate(
      {
        isCircuitProne: false,
        isT2T: false,
        isLowFreeFloat: false,
        corporateActionVerified: null as unknown as boolean,
        passed: true,
      },
      -18,
    ),
  );
  assert.equal(evaluated.filters.restrictions.passed, false);
  assert.ok(
    evaluated.summary.autoRejectReasons.some((r) => r.includes("corporate action")),
  );
});

test("coreRestrictions maps the core payload and returns null on 404", async () => {
  process.env.CORE_API_URL = "http://core.test";
  const seen: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    seen.push(u);
    if (u.includes("/api/intraday/restrictions/NSE:TCS")) {
      return new Response(
        JSON.stringify({
          symbol: "TCS",
          exchange: "NSE",
          series: "EQ",
          isT2T: "no",
          freeFloatPct: 42.5,
          circuitBandPct: null,
          exDates: ["2026-12-10"],
          tickSize: 0.05,
          lotSize: 1,
          source: "core_directory+corporate_action_store",
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({ detail: "unknown instrument" }), { status: 404 });
  }) as typeof fetch;

  const got = await coreRestrictions("NSE", "TCS");
  assert.equal(got?.series, "EQ");
  assert.equal(got?.isT2T, "no");
  assert.equal(got?.freeFloatPct, 42.5);
  assert.equal(got?.exDates[0], "2026-12-10");

  const missing = await coreRestrictions("NSE", "NOSUCH");
  assert.equal(missing, null);
  assert.ok(seen.some((u) => u.includes("/api/intraday/restrictions/NSE:NOSUCH")));
});

test("unknown beta warns unverified instead of the below-1.0 warning", () => {
  const c = candidate({
    isCircuitProne: false,
    isT2T: false,
    isLowFreeFloat: false,
    corporateActionVerified: true,
    passed: true,
  });
  (c.filters.volatility as { beta: number | null }).beta = null;
  const evaluated = evaluateCandidateFilters(c);
  assert.ok(evaluated.summary.warnings.some((w) => w.includes("Beta unverified")));
  assert.ok(!evaluated.summary.warnings.some((w) => w.includes("Beta below 1.0")));
});
