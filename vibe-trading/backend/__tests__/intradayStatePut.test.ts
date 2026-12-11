import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, afterEach, before, test } from "node:test";
import express from "express";
import { createIntradayRouter } from "../routes/intradayRoutes.ts";
import {
  buildDemoScenario,
  getServerIntradayState,
  setServerIntradayState,
  type IntradayEdgeState,
  type StockCandidate,
} from "../services/intradayEdge.ts";

const realFetch = globalThis.fetch;

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createIntradayRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

function fixtureState(): IntradayEdgeState {
  const candidate = {
    id: "cand_put",
    symbol: "PUTTEST",
    name: "Put Test",
    sector: "IT",
    source: "Sector Peer",
    currentPrice: 825,
    gapPct: 0.6,
    dayChangePct: 1.85,
    niftyChangePct: 0.1,
    near52WeekExtreme: false,
    chasingConfirmed: true,
    status: "FINAL_WATCHLIST",
    filters: {
      liquidity: { avgDailyVolume: 5_000_000, bidPrice: 824.9, askPrice: 825.1, spread: 0.2, passed: true },
      volatility: { atr14: 12, atrTimeframe: "Daily", atrPctOfPrice: 1.45, beta: 1.1, passed: true },
      restrictions: {
        // Server truth: T2T delivery-only. A client PUT must not clear this.
        isCircuitProne: false,
        isT2T: true,
        isLowFreeFloat: false,
        corporateActionVerified: true,
        passed: false,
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
    positionPlan: {
      totalCapital: 100_000,
      maxRiskPct: 1,
      maxRiskAmount: 1_000,
      plannedEntry: 825,
      plannedStopLoss: 817,
      plannedTarget: 850,
      side: "LONG",
      productMode: "MIS",
      riskPerShare: 8,
      calculatedQuantity: 100,
      capitalDeployed: 82_500,
      capitalAllocationPct: 82.5,
      keyLevelsNote: "",
    },
  } as unknown as StockCandidate;

  const baseState = buildDemoScenario("no_trade");
  return {
    ...baseState,
    activeDemo: "custom",
    candidates: [candidate],
  } as IntradayEdgeState;
}

// W1C T2: PUT /api/intraday/state accepts intents only. Computed/measured
// fields (restrictions, gate pass flags, derived plan numbers) sent by the
// client are ignored; the server's measured copy wins.
test("client cannot set restrictions or plan", async () => {
  setServerIntradayState(fixtureState());
  const serverCandidate = getServerIntradayState().candidates.find((c) => c.id === "cand_put");
  assert.ok(serverCandidate);
  const serverQuantity = serverCandidate.positionPlan.calculatedQuantity;
  assert.ok(serverQuantity > 0);

  const body = JSON.parse(JSON.stringify(getServerIntradayState())) as IntradayEdgeState;
  const cand = body.candidates.find((c) => c.id === "cand_put");
  assert.ok(cand);
  cand.filters.restrictions = {
    isCircuitProne: false,
    isT2T: false,
    isLowFreeFloat: false,
    corporateActionVerified: true,
    passed: true,
  };
  cand.filters.liquidity.passed = true;
  cand.filters.volatility.passed = true;
  cand.filters.catalyst.passed = true;
  cand.filters.technicalSetup.passed = true;
  cand.positionPlan.calculatedQuantity = 99999;
  cand.positionPlan.capitalDeployed = 1;
  cand.positionPlan.estimatedCharges = 1;
  cand.positionPlan.netRewardRatio = 99;
  cand.status = "FINAL_WATCHLIST";
  cand.currentPrice = 1;
  cand.orderId = "fake-order";
  cand.submissionUncertain = false;
  // Legitimate intents a PUT is allowed to carry:
  body.tradingDay.routineProgress.newsScanDone = true;
  body.tradingDay.manualNoTradeOverride = true;

  const res = await fetch(`${base}/api/intraday/state`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  assert.equal(res.status, 200);
  const payload = (await res.json()) as {
    state: IntradayEdgeState;
    computed: { isNoTradeDay: boolean };
  };
  const saved = payload.state.candidates.find((c) => c.id === "cand_put");
  assert.ok(saved);

  // Restrictions and plan are server-computed: the client's clearing of the
  // T2T restriction and its fabricated size must not survive the PUT.
  assert.equal(saved.filters.restrictions.isT2T, true);
  assert.equal(saved.filters.restrictions.passed, false);
  assert.notEqual(saved.positionPlan.calculatedQuantity, 99999);
  assert.equal(saved.positionPlan.calculatedQuantity, serverQuantity);
  assert.equal(saved.status, "REJECTED");
  assert.equal(saved.currentPrice, 825);
  assert.equal(saved.orderId, undefined);

  // Intents still land.
  assert.equal(payload.state.tradingDay.routineProgress.newsScanDone, true);
  assert.equal(payload.state.tradingDay.manualNoTradeOverride, true);
  assert.equal(payload.computed.isNoTradeDay, true);
});
