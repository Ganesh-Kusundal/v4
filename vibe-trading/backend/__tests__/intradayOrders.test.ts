import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { resetGatewayCache } from "../services/gateway.ts";
import { resetMarketDataCache } from "../services/marketData.ts";
import {
  buildBracketDto,
  buildDemoScenario,
  cancelOrder,
  confirmOrder,
  hydrateIntradayWorkspace,
  proposeOrder,
  resetOrderProposalsForTests,
  setServerIntradayState,
  type IntradayEdgeState,
  type StockCandidate,
} from "../services/intradayEdge.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  resetGatewayCache();
  resetMarketDataCache();
  resetOrderProposalsForTests();
});

function istMs(h: number, m: number): number {
  return Date.UTC(2026, 11, 4, h, m) - 5.5 * 3_600_000;
}

const bracketCalls: Array<{ body: Record<string, unknown>; idempotencyKey: string | null }> = [];
let bracketStatus = 200;
let bracketDetail = "broker bracket unsupported";
let bracketDropFirst = false;
let bracketDropped = false;
const cancelCalls: Array<{ orderId: string; idempotencyKey: string | null }> = [];
let cancelMode: "ok" | "drop-first" | "reject" = "ok";
let cancelDropped = false;

function installMock() {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  resetGatewayCache();
  resetMarketDataCache();
  bracketCalls.length = 0;
  bracketStatus = 200;
  bracketDropFirst = false;
  bracketDropped = false;
  cancelCalls.length = 0;
  cancelMode = "ok";
  cancelDropped = false;

  const dailyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 780 + i,
    h: 784 + i,
    l: 778 + i,
    c: 782 + i,
    v: 3_000_000,
  }));
  const niftyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 25000 + i * 5,
    h: 25050 + i * 5,
    l: 24980 + i * 5,
    c: 25010 + i * 5,
    v: 0,
  }));
  const bars5m = Array.from({ length: 12 }, (_, i) => {
    const mins = 9 * 60 + 15 + i * 5;
    const breakout = i >= 6;
    return {
      t: istMs(Math.floor(mins / 60), mins % 60),
      o: breakout ? 822 : 818,
      h: breakout ? 832 : 820,
      l: breakout ? 821 : 815,
      c: breakout ? 830 : 819,
      v: breakout ? 65_000 : 20_000,
    };
  });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown, status = 200) =>
      new Response(JSON.stringify(b), { status, headers: { "content-type": "application/json" } });

    if (u.includes("/api/intraday/restrictions/NSE:ORDTEST")) {
      return json({
        symbol: "ORDTEST",
        exchange: "NSE",
        series: "EQ",
        isT2T: "no",
        freeFloatPct: 42,
        circuitBandPct: null,
        exDates: [],
        tickSize: 0.05,
        lotSize: 1,
        source: "core_directory+corporate_action_store",
      });
    }
    if (u.includes("/orders/bracket")) {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      bracketCalls.push({
        body: JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>,
        idempotencyKey: headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? null,
      });
      if (bracketDropFirst && !bracketDropped) {
        bracketDropped = true;
        throw new TypeError("fetch failed");
      }
      if (bracketStatus === 200) return json({ order_id: "ord-123", status: "OPEN" });
      return json({ detail: bracketDetail }, bracketStatus);
    }
    if (u.includes("/orders/") && init?.method === "DELETE") {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      cancelCalls.push({
        orderId: u.split("/orders/")[1] ?? "",
        idempotencyKey: headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? null,
      });
      if (cancelMode === "reject") return json({ detail: "cancel rejected by core" }, 422);
      if (cancelMode === "drop-first" && !cancelDropped) {
        cancelDropped = true;
        throw new TypeError("fetch failed");
      }
      return json({ order_id: "ord-123", status: "CANCELLED" });
    }
    if (u.includes("/v1/quote/NSE:ORDTEST")) {
      return json({
        instrument: "NSE:ORDTEST",
        ltp: 835,
        prev_close: 810,
        ohlc: { open: 815, high: 838, low: 814, close: 835 },
        ts: istMs(15, 29),
        broker: "upstox",
      });
    }
    if (u.includes("/v1/history/NSE:ORDTEST") && u.includes("timeframe=5m")) {
      return json({ instrument: "NSE:ORDTEST", timeframe: "5m", source: "gateway", bars: bars5m });
    }
    if (u.includes("/v1/history/NSE:ORDTEST")) {
      return json({ instrument: "NSE:ORDTEST", timeframe: "1d", source: "gateway", bars: dailyBars });
    }
    if (u.includes("/v1/history/IDX:NIFTY")) {
      return json({ instrument: "IDX:NIFTY", timeframe: "1d", source: "gateway", bars: niftyBars });
    }
    if (u.includes("/v1/news")) {
      return json({
        items: [{ heading: "ORDTEST wins large contract", published_time: Date.now() - 3_600_000, article_link: "https://example.com/n" }],
      });
    }
    if (u.includes("/v1/instruments/resolve")) {
      return json({ canonical_id: "NSE:ORDTEST", tick_size: 0.05 });
    }
    if (u.includes("/v1/depth/NSE:ORDTEST")) {
      return json({ instrument: "NSE:ORDTEST", bids: [[834.9, 1500]], asks: [[835.1, 1200]] });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
}

function fixtureState(
  overrides: { target?: number; cooldown?: boolean; side?: "LONG" | "SHORT"; entry?: number; stop?: number } = {},
): IntradayEdgeState {
  const candidate = {
    id: "cand_ord",
    symbol: "ORDTEST",
    name: "Ord Test",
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
        isCircuitProne: false,
        isT2T: false,
        isLowFreeFloat: false,
        corporateActionVerified: false,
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
    positionPlan: {
      totalCapital: 100_000,
      maxRiskPct: 1,
      maxRiskAmount: 1_000,
      plannedEntry: overrides.entry ?? 825,
      plannedStopLoss: overrides.stop ?? 817,
      plannedTarget: overrides.target ?? 850,
      side: overrides.side,
      productMode: "MIS",
      riskPerShare: 8,
      calculatedQuantity: 100,
      capitalDeployed: 82_500,
      capitalAllocationPct: 82.5,
      keyLevelsNote: "",
    },
  } as unknown as StockCandidate;

  const base = buildDemoScenario("no_trade");
  return {
    ...base,
    activeDemo: "custom",
    revengeCooldownActive: overrides.cooldown ?? false,
    candidates: [candidate],
  } as IntradayEdgeState;
}

test("propose then confirm submits one bracket and marks the trade active", async () => {
  installMock();
  setServerIntradayState(fixtureState());

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, true);
  if (!proposal.ok) return;
  assert.equal(proposal.summary.symbol, "ORDTEST");
  assert.equal(proposal.summary.entry, 835);
  assert.equal(proposal.summary.stopLoss, 817);
  assert.equal(proposal.summary.target, 850);
  assert.ok(proposal.summary.quantity > 0);

  const confirmed = await confirmOrder(proposal.token);
  assert.equal(confirmed.ok, true);
  if (!confirmed.ok) return;
  assert.equal(confirmed.orderId, "ord-123");
  assert.equal(bracketCalls.length, 1);
  const call = bracketCalls[0];
  assert.equal(call.body["instrument_id"], "NSE:ORDTEST");
  assert.equal(call.body["side"], "BUY");
  assert.equal(call.body["order_type"], "LIMIT");
  assert.equal(call.body["price"], "835.00");
  assert.equal(call.body["stop_loss_price"], "817.00");
  assert.equal(call.body["target_price"], "850.00");
  assert.equal(call.body["product"], "MIS");
  assert.ok(call.idempotencyKey);

  const active = confirmed.workspace.state.candidates.find((c) => c.id === "cand_ord");
  assert.equal(active?.status, "ACTIVE_TRADE");
  assert.equal(active?.orderId, "ord-123");

  const reuse = await confirmOrder(proposal.token);
  assert.equal(reuse.ok, false);
  assert.equal(bracketCalls.length, 1);
});

test("propose refuses a pair that does not bracket the entry", async () => {
  installMock();
  setServerIntradayState(fixtureState({ target: 820 }));

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, false);
  if (proposal.ok) return;
  assert.equal(proposal.status, 422);
});

test("propose refuses during revenge cooldown", async () => {
  installMock();
  setServerIntradayState(fixtureState({ cooldown: true }));

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, false);
  if (proposal.ok) return;
  assert.equal(proposal.status, 423);
});

test("core refusal surfaces verbatim and the candidate stays in monitor state", async () => {
  installMock();
  bracketStatus = 422;
  setServerIntradayState(fixtureState());

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, true);
  if (!proposal.ok) return;

  const confirmed = await confirmOrder(proposal.token);
  assert.equal(confirmed.ok, false);
  if (confirmed.ok) return;
  assert.equal(confirmed.status, 422);
  assert.ok(confirmed.detail.includes("broker bracket unsupported"));
});

test("lost confirm response marks the candidate in-flight and blocks a replacement proposal", async () => {
  installMock();
  bracketDropFirst = true;
  setServerIntradayState(fixtureState());

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, true);
  if (!proposal.ok) return;

  const first = await confirmOrder(proposal.token);
  assert.equal(first.ok, false);
  if (first.ok) return;
  assert.equal(first.state, "uncertain");
  assert.equal(first.status, 202);

  const blocked = await proposeOrder("cand_ord");
  assert.equal(blocked.ok, false);
  if (blocked.ok) return;
  assert.equal(blocked.status, 409);

  const retry = await confirmOrder(proposal.token);
  assert.equal(retry.ok, true);
  if (!retry.ok) return;
  assert.equal(retry.orderId, "ord-123");
  assert.equal(bracketCalls.length, 2);
  assert.equal(bracketCalls[0].idempotencyKey, bracketCalls[1].idempotencyKey);
});

test("explicit core rejection releases the candidate for a genuinely new proposal", async () => {
  installMock();
  bracketStatus = 422;
  setServerIntradayState(fixtureState());

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, true);
  if (!proposal.ok) return;

  const rejected = await confirmOrder(proposal.token);
  assert.equal(rejected.ok, false);
  if (rejected.ok) return;
  assert.equal(rejected.status, 422);
  assert.equal(rejected.state, "rejected");

  bracketStatus = 200;
  const reproposed = await proposeOrder("cand_ord");
  assert.equal(reproposed.ok, true);
});

test("cancel reuses one durable key across a lost response", async () => {
  installMock();
  setServerIntradayState(fixtureState());

  const proposal = await proposeOrder("cand_ord");
  assert.equal(proposal.ok, true);
  if (!proposal.ok) return;
  const confirmed = await confirmOrder(proposal.token);
  assert.equal(confirmed.ok, true);

  cancelMode = "drop-first";
  const first = await cancelOrder("cand_ord");
  assert.equal(first.ok, false);
  if (first.ok) return;
  assert.equal(first.state, "uncertain");

  const retry = await cancelOrder("cand_ord");
  assert.equal(retry.ok, true);
  assert.equal(cancelCalls.length, 2);
  assert.equal(cancelCalls[0].orderId, "ord-123");
  assert.ok(cancelCalls[0].idempotencyKey);
  assert.equal(cancelCalls[0].idempotencyKey, cancelCalls[1].idempotencyKey);
});

// Spec 0006 AC-9 defect regression: hydrate must preserve SHORT side.
test("hydrate preserves SHORT side through plan recalc", () => {
  const state = fixtureState({ side: "SHORT", entry: 825, stop: 833, target: 800 });
  const hydrated = hydrateIntradayWorkspace(state);
  const cand = hydrated.state.candidates.find((c) => c.id === "cand_ord");
  assert.equal(cand?.positionPlan?.side, "SHORT");
  const long = hydrateIntradayWorkspace(fixtureState({ side: "LONG" }));
  assert.equal(long.state.candidates.find((c) => c.id === "cand_ord")?.positionPlan?.side, "LONG");
});

test("SHORT plan proposes a SELL bracket with inverted geometry", () => {
  installMock();
  setServerIntradayState(fixtureState({ side: "SHORT", entry: 825, stop: 833, target: 800 }));
  const cand = fixtureState({ side: "SHORT", entry: 825, stop: 833, target: 800 }).candidates[0];
  const built = buildBracketDto(cand);
  assert.equal(built.ok, true);
  if (!built.ok) return;
  assert.equal(built.dto.side, "SELL");
  assert.equal(built.summary.side, "SELL");
  assert.ok(Number(built.dto.target_price) < Number(built.dto.price));
  assert.ok(Number(built.dto.price) < Number(built.dto.stop_loss_price));
});

test("SHORT plan refuses a non-bracketing long-geometry pair", () => {
  const cand = fixtureState({ side: "SHORT", entry: 825, stop: 817, target: 850 }).candidates[0];
  const built = buildBracketDto(cand);
  assert.equal(built.ok, false);
  if (built.ok) return;
  assert.equal(built.status, 422);
});

test("LONG plan still proposes a BUY bracket", () => {
  const cand = fixtureState({ side: "LONG" }).candidates[0];
  const built = buildBracketDto(cand);
  assert.equal(built.ok, true);
  if (!built.ok) return;
  assert.equal(built.dto.side, "BUY");
  assert.equal(built.summary.side, "BUY");
});
