import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  coreCancelOrder,
  coreRestrictions,
  coreSubmitBracket,
  coreWorkspaceGet,
  coreWorkspacePut,
  type CoreBracketDto,
} from "./coreClient.ts";
import { roundToTick } from "./intradayAnalytics.ts";
import { priceRoundTrip } from "./intradayFees.ts";
import {
  confirmOrderProposal,
  deleteStoredOrderProposal,
  getStoredOrderProposal,
  listStoredOrderProposals,
  registerOrderProposal,
  resetOrderProposalsForTests as resetSharedOrderProposals,
} from "./orderProposals.ts";
import {
  buildIndianCandidateFromMarket,
  formatInrCurrency,
  getIndianSectorHeatmap,
  type IndianMarketHeatmapResponse,
} from "./marketData.ts";

export type MacroSentiment = "Bullish" | "Mildly Positive" | "Flat" | "Bearish";
export type TrendDirection = "Up" | "Flat" | "Down";
export type GiftNiftyBias = "Positive" | "Flat" | "Negative";
export type AtrTimeframe = "Daily" | "15m";
export type CatalystType = "Quarterly Results" | "Sector News" | "Global Cues" | "None";
export type CandidateSource =
  | "Top Gainers"
  | "Top Losers"
  | "Volume Shockers"
  | "Gap-Up / Gap-Down"
  | "52W High / Low"
  | "Sector Peer"
  | "Telegram / WhatsApp Tip";
export type CandidateStatus = "RAW" | "REJECTED" | "FINAL_WATCHLIST" | "ACTIVE_TRADE";
export type VwapStatus =
  | "Above VWAP (Support Holding)"
  | "Below VWAP (Resistance Rejecting)"
  | "Choppy Around VWAP";
export type RelativeStrengthStatus =
  | "Strong Outperformer"
  | "Strong Underperformer"
  | "In-Line / Weak";

export interface MacroContext {
  usMarketsChangePct: number;
  giftNiftyBias: GiftNiftyBias;
  crudeOilTrend: TrendDirection;
  dollarIndexTrend: TrendDirection;
  overallSentiment: MacroSentiment;
}

export interface RoutineProgress {
  preMarketPrepDone: boolean;
  newsScanDone: boolean;
  postOpenScanDone: boolean;
  fivePointFilterDone: boolean;
  watchlistFinalized: boolean;
  positionSizingDone: boolean;
}

export interface NewsEventItem {
  id: string;
  category: "Quarterly Earnings" | "RBI / Policy" | "Inflation / Macro" | "Global Cues" | "Sector News";
  headline: string;
  impactedSector: string;
  loggedAt: string;
}

export interface SectorPerformance {
  sector: string;
  indexSymbol?: string;
  indexLevel?: number;
  /** Null when the gateway gave no session-correct baseline for the tile. */
  changePct: number | null;
  status: "Strong" | "Mixed" | "Weak";
  source?: string;
  liquidPeers: string[];
}

export type IntradayProductMode = "MIS" | "CNC";

export interface PositionPlan {
  totalCapital: number;
  maxRiskPct: number;
  maxRiskAmount: number;
  plannedEntry: number;
  plannedStopLoss: number;
  plannedTarget?: number;
  /** Spec 0006 AC-9: trade side; legacy plans without it read as LONG. */
  side?: "LONG" | "SHORT";
  productMode?: IntradayProductMode;
  tickSize?: number;
  riskPerShare: number;
  calculatedQuantity: number;
  capitalDeployed: number;
  capitalAllocationPct: number;
  marginRequired?: number;
  marginMultiple?: number;
  estimatedCharges?: number;
  breakevenMovePct?: number;
  /** Spec 0006 AC-9: round-trip fees if stopped out / if target hits. */
  feesAtStop?: number;
  feesAtTarget?: number | null;
  /** Spec 0006 AC-9: price where the round trip breaks even after fees. */
  breakevenPrice?: number | null;
  netRewardRatio?: number | null;
  keyLevelsNote: string;
}

export interface IntradayCandidateSnapshot {
  sessionDate?: string;
  vwap?: number;
  vwapUpper1?: number;
  vwapLower1?: number;
  orb15High?: number;
  orb15Low?: number;
  orb30High?: number;
  orb30Low?: number;
  /** Spec 0006 AC-3: false when the 09:15 open bar is missing. */
  orComplete?: boolean;
  orbDirection?: "BULLISH" | "BEARISH" | "INSIDE";
  breakoutVolumeMultiple?: number;
  /** Spec 0006 AC-4: elapsed-window volume pace and its method. */
  volumePaceRatio?: number | null;
  volumePaceMethod?: "same-minutes" | "elapsed-fraction" | null;
  atr15m?: number;
  atr15mPct?: number;
  dailyAtr14?: number;
  olsBeta?: number | null;
  tickSize?: number;
  /** Spec 0006 AC-5: count of stored fresh headlines backing Gate 4. */
  newsEvidenceCount?: number;
  newsHeadlines?: Array<{ title: string; publishedAt: string; url?: string }>;
  restrictionSource?: string;
  refreshedAt?: string;
}

export interface CandidateFilters {
  liquidity: {
    avgDailyVolume: number;
    bidPrice: number;
    askPrice: number;
    spread: number;
    /** False when the gateway had no book and the tick was synthesized. */
    bookObserved?: boolean;
    /** Shares resting at the top bid, from the real book; null when it said none. */
    bidDepthQty?: number | null;
    /** Spec 0006 AC-4: elapsed-window pace; null when unmeasured. */
    volumePaceRatio?: number | null;
    passed: boolean;
  };
  volatility: {
    atr14: number;
    atrTimeframe: AtrTimeframe;
    atrPctOfPrice: number;
    beta: number | null;
    passed: boolean;
  };
  restrictions: {
    /** Tri-state: null means the core directory did not say. */
    isCircuitProne: boolean | null;
    isT2T: boolean | null;
    isLowFreeFloat: boolean | null;
    corporateActionVerified: boolean | null;
    passed: boolean;
  };
  catalyst: {
    type: CatalystType;
    description: string;
    isFreshNews: boolean;
    passed: boolean;
  };
  technicalSetup: {
    vwapStatus: VwapStatus;
    orbTimeframe: "15m" | "30m";
    orbBreakoutWithVolume: boolean;
    relativeStrengthVsNifty: RelativeStrengthStatus;
    passed: boolean;
  };
}

export interface StockCandidate {
  id: string;
  symbol: string;
  name: string;
  sector: string;
  source: CandidateSource;
  currentPrice: number;
  gapPct: number;
  dayChangePct: number;
  niftyChangePct: number;
  near52WeekExtreme: boolean;
  chasingConfirmed: boolean;
  filters: CandidateFilters;
  status: CandidateStatus;
  positionPlan: PositionPlan;
  intradaySnapshot?: IntradayCandidateSnapshot;
  orderId?: string;
  /** Inc2a: durable cancel intent key, minted once per attached order. */
  cancelIdempotencyKey?: string;
  /** Inc2a: true while a submit/cancel outcome is uncertain; blocks replacement. */
  submissionUncertain?: boolean;
}

export interface JournalEntry {
  id: string;
  date: string;
  symbol: string;
  sector: string;
  catalystType: CatalystType;
  marketSentiment: MacroSentiment;
  selectionReason: string;
  criteriaScore: string;
  entry: number;
  stopLoss: number;
  result: "Profit" | "Loss" | "Breakeven" | "No-Trade";
  pnl: number;
  processFollowed: boolean;
  notes: string;
}

export interface IntradayEdgeState {
  activeDemo: "active_banking" | "no_trade" | "custom";
  tradingDay: {
    date: string;
    macroContext: MacroContext;
    routineProgress: RoutineProgress;
    isNoTradeDay: boolean;
    manualNoTradeOverride: boolean;
  };
  newsEvents: NewsEventItem[];
  sectors: SectorPerformance[];
  candidates: StockCandidate[];
  journalEntries: JournalEntry[];
  archivedDays: Array<{ date: string; symbols: string[] }>;
  revengeCooldownActive: boolean;
  lastLossSymbol: string | null;
}

export interface GateEvaluationSummary {
  passedCount: number;
  autoRejected: boolean;
  autoRejectReasons: string[];
  warnings: string[];
  allPassed: boolean;
}

export interface GuardrailAlert {
  id: string;
  severity: "warning" | "danger";
  rule: string;
  message: string;
}

export interface JournalBreakdownRow {
  label: string;
  trades: number;
  wins: number;
  winRatePct: number;
  netPnl: number;
}

export interface JournalAnalytics {
  totalLogged: number;
  tradeCount: number;
  noTradeDays: number;
  overallWinRatePct: number;
  totalNetPnl: number;
  /** Spec 0006 AC-13: mean winning pnl, mean losing pnl (negative), payoff. */
  avgWin: number;
  avgLoss: number;
  payoffRatio: number | null;
  expectancyPerTrade: number;
  /** Spec 0006 AC-13: cumulative pnl by entry date over trades only. */
  equityCurve: Array<{ date: string; cumulativePnl: number }>;
  processComparison: {
    followed: JournalBreakdownRow;
    skipped: JournalBreakdownRow;
  };
  byCatalyst: JournalBreakdownRow[];
  bySentiment: JournalBreakdownRow[];
}

export interface IntradayComputedPayload {
  isNoTradeDay: boolean;
  passingCount: number;
  watchlistCount: number;
  evaluations: Record<string, { filters: CandidateFilters; summary: GateEvaluationSummary }>;
  guardrails: GuardrailAlert[];
  journalAnalytics: JournalAnalytics;
}

export interface IntradayWorkspacePayload {
  state: IntradayEdgeState;
  computed: IntradayComputedPayload;
  /** True only for payloads produced from the canned demo scenario. */
  demo?: boolean;
}

export function classifyMacroSentiment(macro: Omit<MacroContext, "overallSentiment">): MacroSentiment {
  let score = 0;
  if (macro.usMarketsChangePct >= 0.75) score += 2;
  else if (macro.usMarketsChangePct >= 0.25) score += 1;
  else if (macro.usMarketsChangePct <= -0.75) score -= 2;
  else if (macro.usMarketsChangePct <= -0.25) score -= 1;

  if (macro.giftNiftyBias === "Positive") score += 1;
  else if (macro.giftNiftyBias === "Negative") score -= 1;

  // Lower crude & flat/down USD are typically supportive for Indian equities
  if (macro.crudeOilTrend === "Down") score += 0.5;
  else if (macro.crudeOilTrend === "Up") score -= 0.5;

  if (macro.dollarIndexTrend === "Down") score += 0.5;
  else if (macro.dollarIndexTrend === "Up") score -= 0.5;

  if (score >= 3) return "Bullish";
  if (score >= 1) return "Mildly Positive";
  if (score <= -1.5) return "Bearish";
  return "Flat";
}

export interface PositionPlanOptions {
  productMode?: IntradayProductMode;
  plannedTarget?: number;
  tickSize?: number;
  /** Spec 0006 AC-9: LONG (default) sizes a buy-entry bracket; SHORT sells first. */
  side?: "LONG" | "SHORT";
}

export function calculatePositionPlan(
  totalCapital: number,
  maxRiskPct: number,
  plannedEntry: number,
  plannedStopLoss: number,
  keyLevelsNote = "",
  options?: PositionPlanOptions,
): PositionPlan {
  const safeCapital = Math.max(0, Number.isFinite(totalCapital) ? totalCapital : 0);
  const safeRiskPct = Math.max(0.1, Math.min(10, Number.isFinite(maxRiskPct) ? maxRiskPct : 1));
  const tick =
    options?.tickSize && Number.isFinite(options.tickSize) && options.tickSize > 0
      ? options.tickSize
      : 0.05;
  const safeEntry = Math.max(0.05, Number.isFinite(plannedEntry) ? roundToTick(plannedEntry, tick) : 0.05);
  const safeSl = Math.max(0, Number.isFinite(plannedStopLoss) ? roundToTick(plannedStopLoss, tick) : 0);
  const productMode: IntradayProductMode = options?.productMode === "CNC" ? "CNC" : "MIS";
  const marginMultiple = productMode === "MIS" ? 5 : 1;
  const side: "LONG" | "SHORT" = options?.side === "SHORT" ? "SHORT" : "LONG";

  const rawTarget =
    typeof options?.plannedTarget === "number" &&
    Number.isFinite(options.plannedTarget) &&
    options.plannedTarget > 0
      ? roundToTick(options.plannedTarget, tick)
      : undefined;

  const maxRiskAmount = Number(((safeCapital * safeRiskPct) / 100).toFixed(2));
  const riskPerShare = Number(Math.abs(safeEntry - safeSl).toFixed(2));
  // Spec 0006 AC-9: quantity is net of round-trip fees at the stop. Start
  // from the fee-free floor, then shrink (5% steps, then singles) until
  // qty*riskPerShare + feesAtStop(qty) fits the rupee risk budget.
  let calculatedQuantity = riskPerShare > 0 ? Math.floor(maxRiskAmount / riskPerShare) : 0;
  const feesAtStopFor = (qty: number): number =>
    qty > 0 && safeSl > 0 ? priceRoundTrip(side, safeEntry, safeSl, qty, productMode).total : 0;
  while (calculatedQuantity > 0) {
    const totalRisk = calculatedQuantity * riskPerShare + feesAtStopFor(calculatedQuantity);
    if (totalRisk <= maxRiskAmount + 1e-9) break;
    const step = Math.max(1, Math.floor(calculatedQuantity * 0.05));
    calculatedQuantity = Math.max(0, calculatedQuantity - step);
  }
  const feesAtStop = feesAtStopFor(calculatedQuantity);
  const feesAtTarget =
    rawTarget !== undefined && calculatedQuantity > 0
      ? priceRoundTrip(side, safeEntry, rawTarget, calculatedQuantity, productMode).total
      : null;
  const capitalDeployed = Number((calculatedQuantity * safeEntry).toFixed(2));
  const marginRequired = Number((capitalDeployed / marginMultiple).toFixed(2));
  const capitalAllocationPct =
    safeCapital > 0 ? Number(((marginRequired / safeCapital) * 100).toFixed(1)) : 0;

  const exitForFee = rawTarget ?? safeEntry;
  // One fee model (W1C T5): estimated charges come from the same
  // priceRoundTrip the sizing loop and feesAtTarget use. The analytics
  // helper hardcoded a LONG round trip, so a SHORT priced STT on the wrong
  // leg here while feesAtStop/feesAtTarget priced it correctly.
  const estimatedCharges =
    calculatedQuantity > 0
      ? priceRoundTrip(side, safeEntry, exitForFee, calculatedQuantity, productMode).total
      : 0;
  const breakevenMovePct =
    calculatedQuantity > 0 && safeEntry > 0
      ? Number(((estimatedCharges / (calculatedQuantity * safeEntry)) * 100).toFixed(3))
      : 0;

  // Breakeven after round-trip fees at the target exit (or entry when no
  // target): LONG needs price to rise by fees/qty, SHORT to fall by it.
  let breakevenPrice: number | null = null;
  if (calculatedQuantity > 0) {
    const roundTripFees = feesAtTarget ?? feesAtStop;
    const perShareFees = roundTripFees / calculatedQuantity;
    breakevenPrice = Number(
      (side === "LONG" ? safeEntry + perShareFees : safeEntry - perShareFees).toFixed(2),
    );
  }

  let netRewardRatio: number | null = null;
  if (rawTarget !== undefined && riskPerShare > 0 && calculatedQuantity > 0) {
    const rewardPerShare = Math.abs(rawTarget - safeEntry);
    const netProfit = rewardPerShare * calculatedQuantity - estimatedCharges;
    const grossRisk = riskPerShare * calculatedQuantity;
    netRewardRatio = grossRisk > 0 ? Number((netProfit / grossRisk).toFixed(2)) : null;
  }

  return {
    totalCapital: safeCapital,
    maxRiskPct: safeRiskPct,
    maxRiskAmount,
    plannedEntry: safeEntry,
    plannedStopLoss: safeSl,
    ...(rawTarget !== undefined ? { plannedTarget: rawTarget } : {}),
    side,
    productMode,
    tickSize: tick,
    riskPerShare,
    calculatedQuantity,
    capitalDeployed,
    capitalAllocationPct,
    marginRequired,
    marginMultiple,
    estimatedCharges,
    breakevenMovePct,
    feesAtStop: Number(feesAtStop.toFixed(2)),
    feesAtTarget,
    breakevenPrice,
    netRewardRatio,
    keyLevelsNote,
  };
}

const MIN_TOP_BOOK_COVERAGE = 3;

/**
 * Gate 1. The spread leg is skipped only when the candidate says the book was
 * never observed — there the tick is synthesized from price and a fabricated
 * spread is not evidence either way. The size leg applies only when the book
 * reported a top bid.
 */
function liquidityGate(
  liquidity: Omit<CandidateFilters["liquidity"], "passed">,
  price: number,
  plannedQty: number,
): { passed: boolean; reasons: string[] } {
  const reasons: string[] = [];
  const spread = Number(Math.max(0, liquidity.askPrice - liquidity.bidPrice).toFixed(2));
  const spreadPct = (spread / Math.max(0.05, price)) * 100;
  if (liquidity.avgDailyVolume < 100_000) {
    reasons.push("Gate 1: Low avg daily volume (< 1,00,000 shares)");
  }
  if (liquidity.bookObserved !== false && spreadPct > 0.25) {
    reasons.push(`Gate 1: Wide bid-ask spread (₹${spread.toFixed(2)}, slippage risk)`);
  }
  const bidQty = liquidity.bidDepthQty;
  if (typeof bidQty === "number" && bidQty > 0 && plannedQty > 0 && bidQty < MIN_TOP_BOOK_COVERAGE * plannedQty) {
    reasons.push(
      `Gate 1: Thin top of book (${Math.round(bidQty)} shares bid vs ${plannedQty} planned, slippage risk)`,
    );
  }
  return { passed: reasons.length === 0, reasons };
}

export function evaluateCandidateFilters(candidate: StockCandidate): {
  filters: CandidateFilters;
  summary: GateEvaluationSummary;
} {
  const price = Math.max(0.05, candidate.currentPrice);
  const spread = Number(
    Math.max(0, candidate.filters.liquidity.askPrice - candidate.filters.liquidity.bidPrice).toFixed(2),
  );

  const gate1 = liquidityGate(
    candidate.filters.liquidity,
    price,
    candidate.positionPlan?.calculatedQuantity ?? 0,
  );
  const liquidityPassed = gate1.passed;

  const atrPctOfPrice = Number(((candidate.filters.volatility.atr14 / price) * 100).toFixed(2));
  const minAtrPct = candidate.filters.volatility.atrTimeframe === "15m" ? 0.35 : 1.0;
  const maxAtrPct = candidate.filters.volatility.atrTimeframe === "15m" ? 2.5 : 5.5;
  const volatilityPassed = atrPctOfPrice >= minAtrPct && atrPctOfPrice <= maxAtrPct;

  const hasHardRestriction =
    candidate.filters.restrictions.isCircuitProne === true ||
    candidate.filters.restrictions.isT2T === true ||
    candidate.filters.restrictions.isLowFreeFloat === true;
  // Circuit and T2T unknowns fail closed (exit trap risk). Free float unknown
  // warns only: it must not block otherwise liquid main-board names.
  const restrictionUnknownReject =
    candidate.filters.restrictions.isCircuitProne === null ||
    candidate.filters.restrictions.isT2T === null;
  const abnormalDropUnverified =
    candidate.dayChangePct <= -15 && candidate.filters.restrictions.corporateActionVerified !== true;
  const restrictionsPassed = !hasHardRestriction && !restrictionUnknownReject && !abnormalDropUnverified;

  const catalystPassed =
    candidate.filters.catalyst.type !== "None" && candidate.filters.catalyst.isFreshNews;

  const technicalPassed =
    candidate.filters.technicalSetup.vwapStatus !== "Choppy Around VWAP" &&
    candidate.filters.technicalSetup.orbBreakoutWithVolume &&
    candidate.filters.technicalSetup.relativeStrengthVsNifty !== "In-Line / Weak";

  const filters: CandidateFilters = {
    liquidity: {
      ...candidate.filters.liquidity,
      spread,
      passed: liquidityPassed,
    },
    volatility: {
      ...candidate.filters.volatility,
      atrPctOfPrice,
      passed: volatilityPassed,
    },
    restrictions: {
      ...candidate.filters.restrictions,
      passed: restrictionsPassed,
    },
    catalyst: {
      ...candidate.filters.catalyst,
      passed: catalystPassed,
    },
    technicalSetup: {
      ...candidate.filters.technicalSetup,
      passed: technicalPassed,
    },
  };

  const autoRejectReasons: string[] = [];
  if (!liquidityPassed) {
    autoRejectReasons.push(...gate1.reasons);
  }
  if (!volatilityPassed) {
    if (atrPctOfPrice < minAtrPct) {
      autoRejectReasons.push(`Gate 2: Stagnant / dead stock (ATR ${atrPctOfPrice.toFixed(2)}%)`);
    } else {
      autoRejectReasons.push(`Gate 2: Extreme volatility (ATR ${atrPctOfPrice.toFixed(2)}%)`);
    }
  }
  if (!restrictionsPassed) {
    if (candidate.filters.restrictions.isCircuitProne === true) {
      autoRejectReasons.push("Gate 3: Circuit-prone stock (exit trap risk)");
    } else if (candidate.filters.restrictions.isCircuitProne === null) {
      autoRejectReasons.push("Gate 3: Circuit status unverified (core directory did not say)");
    }
    if (candidate.filters.restrictions.isT2T === true) {
      autoRejectReasons.push("Gate 3: T2T (Trade-to-Trade) delivery-only segment");
    } else if (candidate.filters.restrictions.isT2T === null) {
      autoRejectReasons.push("Gate 3: T2T status unverified (core directory did not say)");
    }
    if (candidate.filters.restrictions.isLowFreeFloat === true) {
      autoRejectReasons.push("Gate 3: Low public free-float stock");
    }
    if (abnormalDropUnverified) {
      autoRejectReasons.push("Gate 3: Unverified ~20% drop — check split/bonus corporate action");
    }
  }

  const warnings: string[] = [];
  if (candidate.currentPrice < 50) {
    warnings.push("Low-price illusion (< ₹50): risk depends on volatility, SL & sizing, not price.");
  }
  if (candidate.dayChangePct >= 10 && !candidate.chasingConfirmed) {
    warnings.push("Extended move (+10%): confirm liquidity and technical setup before chasing.");
  }
  if (candidate.filters.catalyst.type !== "None" && !candidate.filters.catalyst.isFreshNews) {
    warnings.push("Catalyst freshness check failed: move may already be priced in.");
  }
  if (candidate.filters.volatility.beta === null) {
    warnings.push("Beta unverified: insufficient aligned history vs Nifty 50.");
  } else if (candidate.filters.volatility.beta < 1.0) {
    warnings.push("Beta below 1.0: historically moves less than Nifty.");
  }
  if (candidate.filters.restrictions.isLowFreeFloat === null) {
    warnings.push("Free float unverified: core directory carries no free-float figure for this symbol.");
  }

  const passedCount = [
    liquidityPassed,
    volatilityPassed,
    restrictionsPassed,
    catalystPassed,
    technicalPassed,
  ].filter(Boolean).length;

  return {
    filters,
    summary: {
      passedCount,
      autoRejected: autoRejectReasons.length > 0,
      autoRejectReasons,
      warnings,
      allPassed: passedCount === 5,
    },
  };
}

function getTodayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function buildDemoScenario(scenario: "active_banking" | "no_trade"): IntradayEdgeState {
  const today = getTodayIso();

  if (scenario === "no_trade") {
    const rawSeeds: StockCandidate[] = [
      {
        id: "cand_flat_1",
        symbol: "ITC",
        name: "ITC Ltd",
        sector: "FMCG",
        source: "Top Gainers",
        currentPrice: 482,
        gapPct: 0.4,
        dayChangePct: 0.85,
        niftyChangePct: 0.12,
        near52WeekExtreme: false,
        chasingConfirmed: true,
        status: "RAW",
        filters: {
          liquidity: { avgDailyVolume: 9_800_000, bidPrice: 482.0, askPrice: 482.05, spread: 0.05, passed: true },
          volatility: { atr14: 4.1, atrTimeframe: "Daily", atrPctOfPrice: 0.85, beta: 0.65, passed: false },
          restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
          catalyst: { type: "None", description: "No fresh earnings or sector catalyst", isFreshNews: false, passed: false },
          technicalSetup: { vwapStatus: "Choppy Around VWAP", orbTimeframe: "15m", orbBreakoutWithVolume: false, relativeStrengthVsNifty: "In-Line / Weak", passed: false },
        },
        positionPlan: calculatePositionPlan(100_000, 1, 482, 478, "Range-bound between ₹480–₹484"),
      },
      {
        id: "cand_flat_2",
        symbol: "INFY",
        name: "Infosys Ltd",
        sector: "IT",
        source: "Gap-Up / Gap-Down",
        currentPrice: 1840,
        gapPct: 0.6,
        dayChangePct: 1.1,
        niftyChangePct: 0.12,
        near52WeekExtreme: false,
        chasingConfirmed: true,
        status: "RAW",
        filters: {
          liquidity: { avgDailyVolume: 6_200_000, bidPrice: 1840.0, askPrice: 1840.2, spread: 0.2, passed: true },
          volatility: { atr14: 29.0, atrTimeframe: "Daily", atrPctOfPrice: 1.58, beta: 1.08, passed: true },
          restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
          catalyst: { type: "None", description: "Routine drift — no fresh news", isFreshNews: false, passed: false },
          technicalSetup: { vwapStatus: "Choppy Around VWAP", orbTimeframe: "15m", orbBreakoutWithVolume: false, relativeStrengthVsNifty: "In-Line / Weak", passed: false },
        },
        positionPlan: calculatePositionPlan(100_000, 1, 1840, 1825, "No volume confirmation on 15m ORB"),
      },
      {
        id: "cand_flat_3",
        symbol: "POWERGRID",
        name: "Power Grid Corp",
        sector: "Energy",
        source: "Top Losers",
        currentPrice: 318,
        gapPct: -0.3,
        dayChangePct: -1.15,
        niftyChangePct: 0.12,
        near52WeekExtreme: false,
        chasingConfirmed: true,
        status: "RAW",
        filters: {
          liquidity: { avgDailyVolume: 11_400_000, bidPrice: 318.0, askPrice: 318.05, spread: 0.05, passed: true },
          volatility: { atr14: 5.4, atrTimeframe: "Daily", atrPctOfPrice: 1.7, beta: 0.92, passed: true },
          restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
          catalyst: { type: "Sector News", description: "Old tariff news from 3 days ago (already priced in)", isFreshNews: false, passed: false },
          technicalSetup: { vwapStatus: "Choppy Around VWAP", orbTimeframe: "15m", orbBreakoutWithVolume: false, relativeStrengthVsNifty: "In-Line / Weak", passed: false },
        },
        positionPlan: calculatePositionPlan(100_000, 1, 318, 314, "Inside previous day's narrow range"),
      },
    ];
    const rawCandidates: StockCandidate[] = rawSeeds.map((c) => {
      const evaluated = evaluateCandidateFilters(c);
      return {
        ...c,
        filters: evaluated.filters,
        status: evaluated.summary.autoRejected ? "REJECTED" : "RAW",
      };
    });

    return {
      activeDemo: "no_trade",
      tradingDay: {
        date: today,
        macroContext: {
          usMarketsChangePct: 0.08,
          giftNiftyBias: "Flat",
          crudeOilTrend: "Flat",
          dollarIndexTrend: "Flat",
          overallSentiment: "Flat",
        },
        routineProgress: {
          preMarketPrepDone: true,
          newsScanDone: true,
          postOpenScanDone: true,
          fivePointFilterDone: true,
          watchlistFinalized: true,
          positionSizingDone: false,
        },
        isNoTradeDay: true,
        manualNoTradeOverride: false,
      },
      newsEvents: [
        {
          id: "evt_flat_1",
          category: "Inflation / Macro",
          headline: "No major domestic earnings or RBI announcements scheduled today.",
          impactedSector: "Broad Market",
          loggedAt: "08:45 IST",
        },
      ],
      sectors: [
        { sector: "Banking", changePct: 0.18, status: "Mixed", liquidPeers: ["HDFCBANK", "ICICIBANK", "AXISBANK"] },
        { sector: "IT", changePct: 0.24, status: "Mixed", liquidPeers: ["INFY", "TCS", "HCLTECH"] },
        { sector: "Pharma", changePct: -0.19, status: "Mixed", liquidPeers: ["SUNPHARMA", "CIPLA", "DRREDDY"] },
        { sector: "Auto", changePct: 0.09, status: "Mixed", liquidPeers: ["TATAMOTORS", "M&M", "MARUTI"] },
        { sector: "FMCG", changePct: 0.15, status: "Mixed", liquidPeers: ["ITC", "HINDUNILVR", "NESTLEIND"] },
        { sector: "Metals", changePct: -0.32, status: "Mixed", liquidPeers: ["TATASTEEL", "HINDALCO", "JSWSTEEL"] },
        { sector: "Energy", changePct: -0.21, status: "Mixed", liquidPeers: ["RELIANCE", "NTPC", "POWERGRID"] },
        { sector: "Realty", changePct: 0.11, status: "Mixed", liquidPeers: ["DLF", "GODREJPROP", "OBEROIRLTY"] },
      ],
      candidates: rawCandidates,
      journalEntries: [
        {
          id: "jrn_seed_nt1",
          date: today,
          symbol: "NO-TRADE",
          sector: "Cash",
          catalystType: "None",
          marketSentiment: "Flat",
          selectionReason: "Flat global cues, mixed sector heatmap, 0 stocks passed Gates 4 & 5",
          criteriaScore: "0/5",
          entry: 0,
          stopLoss: 0,
          result: "No-Trade",
          pnl: 0,
          processFollowed: true,
          notes: "Protected capital in a narrow 1%–1.5% choppy session. Cash is a position.",
        },
      ],
      archivedDays: [],
      revengeCooldownActive: false,
      lastLossSymbol: null,
    };
  }

  // Demo 1: Active Trading Day (Result + Sector Momentum)
  const activeSeeds: StockCandidate[] = [
    {
      id: "cand_bank_1",
      symbol: "SBIN",
      name: "State Bank of India (Earnings Beat)",
      sector: "Banking",
      source: "Gap-Up / Gap-Down",
      currentPrice: 825,
      gapPct: 3.4,
      dayChangePct: 4.1,
      niftyChangePct: 0.3,
      near52WeekExtreme: true,
      chasingConfirmed: true,
      status: "FINAL_WATCHLIST",
      filters: {
        liquidity: { avgDailyVolume: 18_200_000, bidPrice: 825.0, askPrice: 825.05, spread: 0.05, passed: true },
        volatility: { atr14: 15.8, atrTimeframe: "Daily", atrPctOfPrice: 1.92, beta: 1.4, passed: true },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: {
          type: "Quarterly Results",
          description: "Q3 net profit beat consensus by +28% with healthy NII expansion",
          isFreshNews: true,
          passed: true,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: true,
          relativeStrengthVsNifty: "Strong Outperformer",
          passed: true,
        },
      },
      positionPlan: calculatePositionPlan(
        100_000,
        1.0,
        825,
        817,
        "15m ORB High ₹824.50 · VWAP support ₹818.00",
      ),
    },
    {
      id: "cand_bank_2",
      symbol: "ICICIBANK",
      name: "ICICI Bank Ltd (Sector Peer)",
      sector: "Banking",
      source: "Sector Peer",
      currentPrice: 1280,
      gapPct: 1.4,
      dayChangePct: 2.35,
      niftyChangePct: 0.3,
      near52WeekExtreme: true,
      chasingConfirmed: true,
      status: "FINAL_WATCHLIST",
      filters: {
        liquidity: { avgDailyVolume: 14_600_000, bidPrice: 1280.0, askPrice: 1280.1, spread: 0.1, passed: true },
        volatility: { atr14: 22.4, atrTimeframe: "Daily", atrPctOfPrice: 1.75, beta: 1.25, passed: true },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: {
          type: "Sector News",
          description: "Sympathy momentum across private banks after sector earnings beat",
          isFreshNews: true,
          passed: true,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: true,
          relativeStrengthVsNifty: "Strong Outperformer",
          passed: true,
        },
      },
      positionPlan: calculatePositionPlan(
        100_000,
        1.0,
        1280,
        1268,
        "Pullback holding above VWAP ₹1,271 · 15m ORB breakout",
      ),
    },
    {
      id: "cand_bank_3",
      symbol: "AXISBANK",
      name: "Axis Bank Ltd (Sector Peer)",
      sector: "Banking",
      source: "Sector Peer",
      currentPrice: 1160,
      gapPct: 1.1,
      dayChangePct: 2.05,
      niftyChangePct: 0.3,
      near52WeekExtreme: false,
      chasingConfirmed: true,
      status: "FINAL_WATCHLIST",
      filters: {
        liquidity: { avgDailyVolume: 9_400_000, bidPrice: 1160.0, askPrice: 1160.1, spread: 0.1, passed: true },
        volatility: { atr14: 21.5, atrTimeframe: "Daily", atrPctOfPrice: 1.85, beta: 1.32, passed: true },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: {
          type: "Sector News",
          description: "Banking index +2.1% on broad institutional inflows",
          isFreshNews: true,
          passed: true,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: true,
          relativeStrengthVsNifty: "Strong Outperformer",
          passed: true,
        },
      },
      positionPlan: calculatePositionPlan(
        100_000,
        1.0,
        1160,
        1148,
        "Higher lows above VWAP ₹1,152",
      ),
    },
    {
      id: "cand_auto_1",
      symbol: "TATAMOTORS",
      name: "Tata Motors Ltd",
      sector: "Auto",
      source: "Volume Shockers",
      currentPrice: 920,
      gapPct: 1.6,
      dayChangePct: 2.6,
      niftyChangePct: 0.3,
      near52WeekExtreme: false,
      chasingConfirmed: true,
      status: "RAW",
      filters: {
        liquidity: { avgDailyVolume: 12_500_000, bidPrice: 920.0, askPrice: 920.1, spread: 0.1, passed: true },
        volatility: { atr14: 18.2, atrTimeframe: "Daily", atrPctOfPrice: 1.98, beta: 1.52, passed: true },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: {
          type: "Global Cues",
          description: "Crude oil drop & strong overnight US auto/risk-on rally",
          isFreshNews: true,
          passed: true,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: true,
          relativeStrengthVsNifty: "Strong Outperformer",
          passed: true,
        },
      },
      positionPlan: calculatePositionPlan(
        100_000,
        1.0,
        920,
        908,
        "Diversifies sector exposure beyond Banking",
      ),
    },
    {
      id: "cand_rej_tex",
      symbol: "SMALLTEX",
      name: "Small-Cap Textile Mill (+12% Illiquid Trap)",
      sector: "Textiles",
      source: "Top Gainers",
      currentPrice: 142,
      gapPct: 8.5,
      dayChangePct: 12.4,
      niftyChangePct: 0.3,
      near52WeekExtreme: true,
      chasingConfirmed: false,
      status: "REJECTED",
      filters: {
        liquidity: { avgDailyVolume: 25_000, bidPrice: 141.0, askPrice: 143.0, spread: 2.0, passed: false },
        volatility: { atr14: 9.8, atrTimeframe: "Daily", atrPctOfPrice: 6.9, beta: 1.75, passed: false },
        restrictions: { isCircuitProne: true, isT2T: false, isLowFreeFloat: true, corporateActionVerified: true, passed: false },
        catalyst: {
          type: "None",
          description: "Unverified spike on thin volume",
          isFreshNews: false,
          passed: false,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: false,
          relativeStrengthVsNifty: "Strong Outperformer",
          passed: false,
        },
      },
      positionPlan: calculatePositionPlan(100_000, 1.0, 142, 134, "Auto-rejected: only 25,000 avg daily volume"),
    },
    {
      id: "cand_rej_stag",
      symbol: "STAGCORP",
      name: "Stagnant Utility Co (Dead Stock)",
      sector: "Energy",
      source: "Top Gainers",
      currentPrice: 500,
      gapPct: 0.1,
      dayChangePct: 0.2,
      niftyChangePct: 0.3,
      near52WeekExtreme: false,
      chasingConfirmed: true,
      status: "REJECTED",
      filters: {
        liquidity: { avgDailyVolume: 1_800_000, bidPrice: 500.0, askPrice: 500.1, spread: 0.1, passed: true },
        volatility: { atr14: 2.0, atrTimeframe: "Daily", atrPctOfPrice: 0.4, beta: 0.42, passed: false },
        restrictions: { isCircuitProne: false, isT2T: false, isLowFreeFloat: false, corporateActionVerified: true, passed: true },
        catalyst: { type: "None", description: "Moving only between ₹499 and ₹501", isFreshNews: false, passed: false },
        technicalSetup: {
          vwapStatus: "Choppy Around VWAP",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: false,
          relativeStrengthVsNifty: "In-Line / Weak",
          passed: false,
        },
      },
      positionPlan: calculatePositionPlan(100_000, 1.0, 500, 498, "Auto-rejected: ₹2 ATR on ₹500 stock"),
    },
  ];
  const activeCandidates: StockCandidate[] = activeSeeds.map((c) => {
    const evaluated = evaluateCandidateFilters(c);
    return {
      ...c,
      filters: evaluated.filters,
      status: evaluated.summary.autoRejected ? "REJECTED" : c.status,
    };
  });

  return {
    activeDemo: "active_banking",
    tradingDay: {
      date: today,
      macroContext: {
        usMarketsChangePct: 1.2,
        giftNiftyBias: "Positive",
        crudeOilTrend: "Down",
        dollarIndexTrend: "Flat",
        overallSentiment: "Mildly Positive",
      },
      routineProgress: {
        preMarketPrepDone: true,
        newsScanDone: true,
        postOpenScanDone: true,
        fivePointFilterDone: true,
        watchlistFinalized: true,
        positionSizingDone: false,
      },
      isNoTradeDay: false,
      manualNoTradeOverride: false,
    },
    newsEvents: [
      {
        id: "evt_1",
        category: "Quarterly Earnings",
        headline: "SBIN beats Q3 estimates with +28% profit surprise and steady asset quality.",
        impactedSector: "Banking",
        loggedAt: "08:35 IST",
      },
      {
        id: "evt_2",
        category: "Global Cues",
        headline: "US tech & financials rallied +1.2% overnight; Brent crude eased -1.8%.",
        impactedSector: "Auto & Banking",
        loggedAt: "08:42 IST",
      },
      {
        id: "evt_3",
        category: "RBI / Policy",
        headline: "System liquidity commentary supportive for large private lenders.",
        impactedSector: "Banking",
        loggedAt: "08:55 IST",
      },
    ],
    sectors: [
      { sector: "Banking", changePct: 2.15, status: "Strong", liquidPeers: ["HDFCBANK", "ICICIBANK", "AXISBANK"] },
      { sector: "Auto", changePct: 1.48, status: "Strong", liquidPeers: ["TATAMOTORS", "M&M", "MARUTI"] },
      { sector: "IT", changePct: 0.72, status: "Strong", liquidPeers: ["INFY", "TCS", "HCLTECH"] },
      { sector: "Pharma", changePct: 0.14, status: "Mixed", liquidPeers: ["SUNPHARMA", "CIPLA", "DRREDDY"] },
      { sector: "FMCG", changePct: -0.18, status: "Mixed", liquidPeers: ["ITC", "HINDUNILVR", "BRITANNIA"] },
      { sector: "Energy", changePct: -0.45, status: "Mixed", liquidPeers: ["RELIANCE", "ONGC", "BPCL"] },
      { sector: "Metals", changePct: -1.12, status: "Weak", liquidPeers: ["TATASTEEL", "HINDALCO", "JSWSTEEL"] },
      { sector: "Realty", changePct: -1.35, status: "Weak", liquidPeers: ["DLF", "GODREJPROP", "OBEROIRLTY"] },
    ],
    candidates: activeCandidates,
    journalEntries: [
      {
        id: "jrn_001",
        date: today,
        symbol: "SBIN",
        sector: "Banking",
        catalystType: "Quarterly Results",
        marketSentiment: "Mildly Positive",
        selectionReason: "Q3 earnings beat + 15m ORB breakout above VWAP with 1.8Cr NSE volume",
        criteriaScore: "5/5",
        entry: 825,
        stopLoss: 817,
        result: "Profit",
        pnl: 3500,
        processFollowed: true,
        notes: "Sized strictly at 125 shares (₹1,000 max risk). Held above VWAP on pullback.",
      },
      {
        id: "jrn_002",
        date: "2026-11-24",
        symbol: "ICICIBANK",
        sector: "Banking",
        catalystType: "Sector News",
        marketSentiment: "Bullish",
        selectionReason: "Banking sector strength + relative outperformance vs Nifty",
        criteriaScore: "5/5",
        entry: 1240,
        stopLoss: 1230,
        result: "Profit",
        pnl: 2100,
        processFollowed: true,
        notes: "Wider ₹10 SL automatically reduced size to 100 shares; clean 2R target.",
      },
      {
        id: "jrn_003",
        date: "2026-11-21",
        symbol: "RANDOMMID",
        sector: "Textiles",
        catalystType: "None",
        marketSentiment: "Flat",
        selectionReason: "Chased +11% gainer without checking volume or bid-ask spread",
        criteriaScore: "2/5",
        entry: 250,
        stopLoss: 244,
        result: "Loss",
        pnl: -4200,
        processFollowed: false,
        notes: "Slipped to ₹253 on entry and got trapped in low liquidity. Lesson: never skip Gate 1.",
      },
    ],
    archivedDays: [
      { date: "2026-11-24", symbols: ["ICICIBANK", "SBIN", "INFY"] },
    ],
    revengeCooldownActive: false,
    lastLossSymbol: null,
  };
}

function formatInrServer(amount: number): string {
  if (!Number.isFinite(amount)) return "₹0";
  const sign = amount < 0 ? "-" : "";
  return `${sign}₹${Math.abs(amount).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

export function computeNoTradeDayVerdict(state: IntradayEdgeState): boolean {
  if (state.tradingDay.manualNoTradeOverride) return true;
  const passingCount = state.candidates.filter(
    (c) => evaluateCandidateFilters(c).summary.allPassed,
  ).length;
  return passingCount === 0 && state.candidates.length > 0;
}

export function computeWatchlistGuardrails(state: IntradayEdgeState): GuardrailAlert[] {
  const alerts: GuardrailAlert[] = [];
  const watchlist = state.candidates.filter(
    (c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE",
  );

  if (watchlist.length >= 2) {
    const sectors = new Set(watchlist.map((c) => c.sector));
    if (sectors.size === 1) {
      const onlySector = watchlist[0].sector;
      alerts.push({
        id: "sector-concentration",
        severity: "warning",
        rule: "Rule #8 · Sector Concentration",
        message: `100% of your watchlist (${watchlist.length} stocks) belongs to ${onlySector}. One negative sector headline can hit every trade at once — add a liquid peer from another strong sector.`,
      });
    }
  }

  const lowPriced = watchlist.filter((c) => c.currentPrice < 50);
  if (lowPriced.length > 0) {
    alerts.push({
      id: "low-price-illusion",
      severity: "warning",
      rule: "Rule #3 · Low-Price Illusion",
      message: `${lowPriced.map((c) => c.symbol).join(", ")} trade under ₹50. Low share price does not mean low risk — risk is governed by volatility, stop-loss, and position size.`,
    });
  }

  const extended = watchlist.filter((c) => c.dayChangePct >= 10);
  if (extended.length > 0) {
    alerts.push({
      id: "chasing-extended",
      severity: "danger",
      rule: "Rule #4 · Chasing Extended Move",
      message: `${extended.map((c) => `${c.symbol} (+${c.dayChangePct.toFixed(1)}%)`).join(", ")} are already up >10%. Confirm liquidity and avoid chasing extended breakouts.`,
    });
  }

  const overAllocatedSingle = watchlist.filter((c) => c.positionPlan.capitalAllocationPct >= 99.5);
  if (overAllocatedSingle.length > 0) {
    alerts.push({
      id: "single-trade-capital",
      severity: "warning",
      rule: "Capital Allocation Guardrail",
      message: `${overAllocatedSingle.map((c) => c.symbol).join(", ")} deploy ~100% of total capital on a single trade. Split capital sensibly across your 3–4 shortlisted setups.`,
    });
  }

  const totalDeployed = watchlist.reduce((sum, c) => sum + c.positionPlan.capitalDeployed, 0);
  const referenceCapital = watchlist[0]?.positionPlan.totalCapital ?? 100_000;
  if (watchlist.length > 1 && referenceCapital > 0 && totalDeployed > referenceCapital * 1.5) {
    alerts.push({
      id: "combined-capital",
      severity: "warning",
      rule: "Combined Watchlist Capital",
      message: `Combined planned deployment (${formatInrServer(totalDeployed)}) exceeds 1.5× base capital (${formatInrServer(referenceCapital)}). Trigger only the highest-conviction setups concurrently.`,
    });
  }

  return alerts;
}

function summarizeGroup(label: string, items: JournalEntry[]): JournalBreakdownRow {
  const trades = items.filter((e) => e.result !== "No-Trade");
  const wins = trades.filter((e) => e.result === "Profit").length;
  const netPnl = trades.reduce((sum, e) => sum + e.pnl, 0);
  return {
    label,
    trades: trades.length,
    wins,
    winRatePct: trades.length > 0 ? Number(((wins / trades.length) * 100).toFixed(1)) : 0,
    netPnl,
  };
}

export function computeJournalAnalytics(entries: JournalEntry[]): JournalAnalytics {
  const trades = entries.filter((e) => e.result !== "No-Trade");
  const wins = trades.filter((e) => e.result === "Profit").length;
  const noTradeDays = entries.filter((e) => e.result === "No-Trade").length;
  const totalNetPnl = trades.reduce((sum, e) => sum + e.pnl, 0);

  // Spec 0006 AC-13 expectancy inputs. Breakeven counts as a trade with pnl
  // 0 for win rate and curve (existing behaviour); averages run over actual
  // Profit/Loss rows. Payoff is null when either side is absent — undefined,
  // never an invented infinite or 99.9 sentinel.
  const winPnls = trades.filter((e) => e.result === "Profit").map((e) => e.pnl);
  const lossPnls = trades.filter((e) => e.result === "Loss").map((e) => e.pnl);
  const avgWin = winPnls.length > 0 ? winPnls.reduce((s, v) => s + v, 0) / winPnls.length : 0;
  const avgLoss = lossPnls.length > 0 ? lossPnls.reduce((s, v) => s + v, 0) / lossPnls.length : 0;
  const payoffRatio =
    winPnls.length > 0 && lossPnls.length > 0 && avgLoss !== 0
      ? Number((avgWin / Math.abs(avgLoss)).toFixed(2))
      : null;
  const expectancyPerTrade = trades.length > 0 ? totalNetPnl / trades.length : 0;
  const sortedTrades = trades
    .map((entry, index) => ({ entry, index }))
    .sort((a, b) => (a.entry.date < b.entry.date ? -1 : a.entry.date > b.entry.date ? 1 : a.index - b.index))
    .map(({ entry }) => entry);
  let runningPnl = 0;
  const equityCurve = sortedTrades.map((entry) => {
    runningPnl += entry.pnl;
    return { date: entry.date, cumulativePnl: runningPnl };
  });

  const followed = summarizeGroup(
    "Process Followed",
    entries.filter((e) => e.processFollowed),
  );
  const skipped = summarizeGroup(
    "Process Skipped",
    entries.filter((e) => !e.processFollowed),
  );

  const catalystTypes: CatalystType[] = ["Quarterly Results", "Sector News", "Global Cues", "None"];
  const byCatalyst = catalystTypes
    .map((cat) => summarizeGroup(cat, entries.filter((e) => e.catalystType === cat)))
    .filter((row) => row.trades > 0);

  const sentiments: MacroSentiment[] = ["Bullish", "Mildly Positive", "Flat", "Bearish"];
  const bySentiment = sentiments
    .map((s) => summarizeGroup(s, entries.filter((e) => e.marketSentiment === s)))
    .filter((row) => row.trades > 0);

  return {
    totalLogged: entries.length,
    tradeCount: trades.length,
    noTradeDays,
    overallWinRatePct: trades.length > 0 ? Number(((wins / trades.length) * 100).toFixed(1)) : 0,
    totalNetPnl,
    avgWin: Number(avgWin.toFixed(2)),
    avgLoss: Number(avgLoss.toFixed(2)),
    payoffRatio,
    expectancyPerTrade: Number(expectancyPerTrade.toFixed(2)),
    equityCurve,
    processComparison: { followed, skipped },
    byCatalyst,
    bySentiment,
  };
}

export function buildBlankFreshDay(
  prevJournal: JournalEntry[] = [],
  archivedDays: Array<{ date: string; symbols: string[] }> = [],
): IntradayEdgeState {
  return {
    activeDemo: "custom",
    tradingDay: {
      date: getTodayIso(),
      macroContext: {
        usMarketsChangePct: 0,
        giftNiftyBias: "Flat",
        crudeOilTrend: "Flat",
        dollarIndexTrend: "Flat",
        overallSentiment: "Flat",
      },
      routineProgress: {
        preMarketPrepDone: false,
        newsScanDone: false,
        postOpenScanDone: false,
        fivePointFilterDone: false,
        watchlistFinalized: false,
        positionSizingDone: false,
      },
      isNoTradeDay: false,
      manualNoTradeOverride: false,
    },
    newsEvents: [],
    sectors: [
      { sector: "Banking", changePct: 0.0, status: "Mixed", liquidPeers: ["HDFCBANK", "ICICIBANK", "AXISBANK"] },
      { sector: "IT", changePct: 0.0, status: "Mixed", liquidPeers: ["INFY", "TCS", "HCLTECH"] },
      { sector: "Pharma", changePct: 0.0, status: "Mixed", liquidPeers: ["SUNPHARMA", "CIPLA", "DRREDDY"] },
      { sector: "Auto", changePct: 0.0, status: "Mixed", liquidPeers: ["TATAMOTORS", "M&M", "MARUTI"] },
      { sector: "FMCG", changePct: 0.0, status: "Mixed", liquidPeers: ["ITC", "HINDUNILVR", "BRITANNIA"] },
      { sector: "Metals", changePct: 0.0, status: "Mixed", liquidPeers: ["TATASTEEL", "HINDALCO", "JSWSTEEL"] },
      { sector: "Energy", changePct: 0.0, status: "Mixed", liquidPeers: ["RELIANCE", "NTPC", "POWERGRID"] },
      { sector: "Realty", changePct: 0.0, status: "Mixed", liquidPeers: ["DLF", "GODREJPROP", "OBEROIRLTY"] },
    ],
    candidates: [],
    journalEntries: prevJournal,
    archivedDays,
    revengeCooldownActive: false,
    lastLossSymbol: null,
  };
}

export function hydrateIntradayWorkspace(rawState: IntradayEdgeState): IntradayWorkspacePayload {
  const macro = rawState.tradingDay.macroContext;
  const overallSentiment = classifyMacroSentiment({
    usMarketsChangePct: macro.usMarketsChangePct,
    giftNiftyBias: macro.giftNiftyBias,
    crudeOilTrend: macro.crudeOilTrend,
    dollarIndexTrend: macro.dollarIndexTrend,
  });

  const evaluations: Record<string, { filters: CandidateFilters; summary: GateEvaluationSummary }> = {};
  const normalizedCandidates = rawState.candidates.map((cand) => {
    const evalRes = evaluateCandidateFilters(cand);
    evaluations[cand.id] = evalRes;

    let nextStatus = cand.status;
    if (evalRes.summary.autoRejected) {
      nextStatus = "REJECTED";
    } else if (!evalRes.summary.allPassed && (nextStatus === "FINAL_WATCHLIST" || nextStatus === "ACTIVE_TRADE")) {
      nextStatus = "RAW";
    } else if (!evalRes.summary.autoRejected && nextStatus === "REJECTED") {
      nextStatus = "RAW";
    }

    const plan = calculatePositionPlan(
      cand.positionPlan?.totalCapital ?? 100_000,
      cand.positionPlan?.maxRiskPct ?? 1,
      cand.positionPlan?.plannedEntry ?? cand.currentPrice,
      cand.positionPlan?.plannedStopLoss ?? Math.max(1, cand.currentPrice * 0.99),
      cand.positionPlan?.keyLevelsNote ?? "",
      {
        productMode: cand.positionPlan?.productMode ?? "MIS",
        plannedTarget: cand.positionPlan?.plannedTarget,
        tickSize: cand.positionPlan?.tickSize ?? cand.intradaySnapshot?.tickSize,
        side: cand.positionPlan?.side ?? "LONG",
      },
    );

    return {
      ...cand,
      filters: evalRes.filters,
      status: nextStatus,
      positionPlan: plan,
    };
  });

  const nextStateBase: IntradayEdgeState = {
    ...rawState,
    tradingDay: {
      ...rawState.tradingDay,
      macroContext: {
        ...macro,
        overallSentiment,
      },
    },
    candidates: normalizedCandidates,
  };

  const isNoTradeDay = computeNoTradeDayVerdict(nextStateBase);
  const passingCount = Object.values(evaluations).filter((e) => e.summary.allPassed).length;
  const watchlistCount = normalizedCandidates.filter(
    (c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE",
  ).length;

  const state: IntradayEdgeState = {
    ...nextStateBase,
    tradingDay: {
      ...nextStateBase.tradingDay,
      isNoTradeDay,
    },
  };

  return {
    state,
    computed: {
      isNoTradeDay,
      passingCount,
      watchlistCount,
      evaluations,
      guardrails: computeWatchlistGuardrails(state),
      journalAnalytics: computeJournalAnalytics(state.journalEntries),
    },
  };
}

function isRunningUnderTest(): boolean {
  return Boolean(
    process.env.NODE_TEST_CONTEXT ||
      process.argv.some((a) => a === "--test" || a.endsWith(".test.ts") || a.endsWith(".test.js")) ||
      process.execArgv.some((a) => a === "--test"),
  );
}

function resolveStateFilePath(): string | null {
  const custom = process.env.INTRADAY_STATE_PATH?.trim();
  if (custom) return path.resolve(custom);
  if (isRunningUnderTest()) return null;
  return path.resolve(process.cwd(), ".data", "intraday-edge-state.json");
}

function loadInitialIntradayState(): IntradayEdgeState {
  const filePath = resolveStateFilePath();
  if (filePath) {
    try {
      if (fs.existsSync(filePath)) {
        const parsed = JSON.parse(fs.readFileSync(filePath, "utf-8")) as IntradayEdgeState;
        if (parsed && typeof parsed === "object" && parsed.tradingDay && Array.isArray(parsed.candidates)) {
          return hydrateIntradayWorkspace(parsed).state;
        }
      }
    } catch {
      // Fall back to default scenario on corrupted/unreadable file
    }
  }
  return hydrateIntradayWorkspace(buildDemoScenario("active_banking")).state;
}

let lastCoreRevision: number | null = null;

function intradayCoreLayoutId(): string {
  return `intraday-edge:${process.env.INTRADAY_WORKSPACE_ID?.trim() || "desk"}`;
}

function coreSyncEnabled(): boolean {
  if (process.env.INTRADAY_CORE_SYNC === "1") return true;
  return !isRunningUnderTest();
}

let coreSyncChain: Promise<void> = Promise.resolve();

function syncToCore(state: IntradayEdgeState): void {
  // Serialize puts so rapid successive persists chain revisions instead of
  // racing two revision-null writes against each other.
  coreSyncChain = coreSyncChain
    .then(async () => {
      const res = await coreWorkspacePut(
        intradayCoreLayoutId(),
        state as unknown as Record<string, unknown>,
        lastCoreRevision,
      );
      if (!res) return;
      if (res.ok) {
        lastCoreRevision = res.revision;
        return;
      }
      console.warn(
        `[intraday-edge] core workspace revision conflict (stored ${res.storedRevision}); adopting core copy.`,
      );
      await syncIntradayStateFromCore(true);
    })
    .catch(() => {
      // Offline: the local file copy stands and the next persist retries.
    });
}

/**
 * Startup/refresh sync from the core workspace blob (spec 0006 Task 7).
 * Core is the durable truth when reachable; the local JSON file remains the
 * offline fallback. Adopts the remote copy only when local state has not
 * mutated since the sync started (or when forced after a conflict).
 */
export async function syncIntradayStateFromCore(force = false): Promise<void> {
  if (!coreSyncEnabled()) return;
  const bootRef = serverIntradayState;
  try {
    const remote = await coreWorkspaceGet(intradayCoreLayoutId());
    if (!remote) {
      const put = await coreWorkspacePut(
        intradayCoreLayoutId(),
        serverIntradayState as unknown as Record<string, unknown>,
        lastCoreRevision,
      );
      if (put?.ok) lastCoreRevision = put.revision;
      return;
    }
    lastCoreRevision = remote.revision;
    const remoteState = remote.data as unknown as IntradayEdgeState;
    if (!remoteState?.tradingDay || !Array.isArray(remoteState.candidates)) return;
    if (!force && serverIntradayState !== bootRef) return;
    serverIntradayState = hydrateIntradayWorkspace(remoteState).state;
    persistIntradayState(serverIntradayState, { skipCore: true });
  } catch {
    // Offline fallback stands.
  }
}

function persistIntradayState(state: IntradayEdgeState, opts?: { skipCore?: boolean }): void {
  const filePath = resolveStateFilePath();
  if (filePath) {
    try {
      const dir = path.dirname(filePath);
      fs.mkdirSync(dir, { recursive: true });
      const tmpPath = `${filePath}.${process.pid}.tmp`;
      fs.writeFileSync(tmpPath, JSON.stringify(state, null, 2), "utf-8");
      fs.renameSync(tmpPath, filePath);
    } catch {
      // Non-fatal persistence failure (read-only fs etc.)
    }
  }
  if (!opts?.skipCore && coreSyncEnabled()) {
    syncToCore(state);
  }
}

let serverIntradayState: IntradayEdgeState = loadInitialIntradayState();

void syncIntradayStateFromCore();

export function resetServerIntradayStateFromDisk(): IntradayWorkspacePayload {
  lastCoreRevision = null;
  serverIntradayState = loadInitialIntradayState();
  return hydrateIntradayWorkspace(serverIntradayState);
}

export function getServerIntradayWorkspace(): IntradayWorkspacePayload {
  return hydrateIntradayWorkspace(serverIntradayState);
}

export function setServerIntradayState(next: IntradayEdgeState): IntradayWorkspacePayload {
  const hydrated = hydrateIntradayWorkspace(next);
  serverIntradayState = hydrated.state;
  persistIntradayState(serverIntradayState);
  return hydrated;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

const CANDIDATE_STATUSES: CandidateStatus[] = ["RAW", "REJECTED", "FINAL_WATCHLIST", "ACTIVE_TRADE"];

/**
 * W1C T2: build the next workspace from a client PUT body accepting intents
 * only. Computed/measured fields are server-owned and the client's copies
 * are ignored: gate pass flags, restriction flags, derived plan numbers
 * (quantity, deployed capital, fees, ratios), macro sentiment, no-trade
 * verdict, sectors, current price and order linkage for known candidates,
 * and restrictions/snapshot/order linkage for new ones (fail-closed nulls).
 * Intent fields overlay the current server state: demo selection, macro
 * inputs, routine checklist, manual no-trade override, news/journal/archive
 * lists, cooldown flags, candidate status + chasing confirmation, and the
 * plan inputs (capital, risk %, entry, stop, target, side, product, tick,
 * note) from which the server re-derives the plan during hydration.
 */
export function applyIntradayStateIntents(
  current: IntradayEdgeState,
  body: unknown,
): IntradayEdgeState {
  if (!isRecord(body)) return current;
  const next: IntradayEdgeState = structuredClone(current);

  if (
    body.activeDemo === "active_banking" ||
    body.activeDemo === "no_trade" ||
    body.activeDemo === "custom"
  ) {
    next.activeDemo = body.activeDemo;
  }

  if (isRecord(body.tradingDay)) {
    const td = body.tradingDay;
    if (isRecord(td.macroContext)) {
      const mc = td.macroContext;
      const cur = next.tradingDay.macroContext;
      if (typeof mc.usMarketsChangePct === "number" && Number.isFinite(mc.usMarketsChangePct)) {
        cur.usMarketsChangePct = mc.usMarketsChangePct;
      }
      if (mc.giftNiftyBias === "Positive" || mc.giftNiftyBias === "Flat" || mc.giftNiftyBias === "Negative") {
        cur.giftNiftyBias = mc.giftNiftyBias;
      }
      if (mc.crudeOilTrend === "Up" || mc.crudeOilTrend === "Flat" || mc.crudeOilTrend === "Down") {
        cur.crudeOilTrend = mc.crudeOilTrend;
      }
      if (mc.dollarIndexTrend === "Up" || mc.dollarIndexTrend === "Flat" || mc.dollarIndexTrend === "Down") {
        cur.dollarIndexTrend = mc.dollarIndexTrend;
      }
      // overallSentiment is computed by classifyMacroSentiment during hydration.
    }
    if (isRecord(td.routineProgress)) {
      const progress = next.tradingDay.routineProgress;
      for (const key of Object.keys(progress) as Array<keyof RoutineProgress>) {
        const value = td.routineProgress[key];
        if (typeof value === "boolean") progress[key] = value;
      }
    }
    if (typeof td.manualNoTradeOverride === "boolean") {
      next.tradingDay.manualNoTradeOverride = td.manualNoTradeOverride;
    }
    // date and isNoTradeDay are server/computed owned.
  }

  if (Array.isArray(body.newsEvents)) next.newsEvents = body.newsEvents as NewsEventItem[];
  if (Array.isArray(body.journalEntries)) next.journalEntries = body.journalEntries as JournalEntry[];
  if (Array.isArray(body.archivedDays)) {
    next.archivedDays = body.archivedDays as IntradayEdgeState["archivedDays"];
  }
  if (typeof body.revengeCooldownActive === "boolean") {
    next.revengeCooldownActive = body.revengeCooldownActive;
  }
  if (typeof body.lastLossSymbol === "string" || body.lastLossSymbol === null) {
    next.lastLossSymbol = body.lastLossSymbol;
  }
  // sectors are server-synced (heatmap endpoint); client copies are ignored.

  if (Array.isArray(body.candidates)) {
    const byId = new Map(current.candidates.map((c) => [c.id, c]));
    next.candidates = body.candidates.flatMap((raw): StockCandidate[] => {
      if (!isRecord(raw)) return [];
      const id = typeof raw.id === "string" ? raw.id : "";
      const server = id ? byId.get(id) : undefined;
      if (!id && !server) return [];
      const picked = server ? structuredClone(server) : (structuredClone(raw) as unknown as StockCandidate);

      if (typeof raw.status === "string" && CANDIDATE_STATUSES.includes(raw.status as CandidateStatus)) {
        picked.status = raw.status as CandidateStatus;
      }
      if (typeof raw.chasingConfirmed === "boolean") {
        picked.chasingConfirmed = raw.chasingConfirmed;
      }

      // Plan: intent inputs only. Derived numbers are recomputed by hydration.
      const rawPlan = isRecord(raw.positionPlan) ? raw.positionPlan : {};
      const planIntent: Record<string, unknown> = server
        ? { ...(server.positionPlan as unknown as Record<string, unknown>) }
        : {};
      for (const key of [
        "totalCapital",
        "maxRiskPct",
        "plannedEntry",
        "plannedStopLoss",
        "plannedTarget",
        "side",
        "productMode",
        "tickSize",
        "keyLevelsNote",
      ]) {
        if (rawPlan[key] !== undefined) planIntent[key] = rawPlan[key];
      }
      picked.positionPlan = planIntent as unknown as PositionPlan;

      if (!server) {
        // New candidate ids never acquire measured server fields from a PUT:
        // restrictions fail closed to unknown and order linkage is absent.
        if (!isRecord(picked.filters)) {
          picked.filters = {
            liquidity: { avgDailyVolume: 0, bidPrice: 0, askPrice: 0, spread: 0, passed: false },
            volatility: { atr14: 0, atrTimeframe: "Daily", atrPctOfPrice: 0, beta: null, passed: false },
            restrictions: {
              isCircuitProne: null,
              isT2T: null,
              isLowFreeFloat: null,
              corporateActionVerified: null,
              passed: false,
            },
            catalyst: { type: "None", description: "", isFreshNews: false, passed: false },
            technicalSetup: {
              vwapStatus: "Choppy Around VWAP",
              orbTimeframe: "15m",
              orbBreakoutWithVolume: false,
              relativeStrengthVsNifty: "In-Line / Weak",
              passed: false,
            },
          };
        }
        picked.filters.restrictions = {
          isCircuitProne: null,
          isT2T: null,
          isLowFreeFloat: null,
          corporateActionVerified: null,
          passed: false,
        };
        picked.intradaySnapshot = undefined;
        picked.orderId = undefined;
        picked.cancelIdempotencyKey = undefined;
        picked.submissionUncertain = undefined;
      }
      // Known candidates keep the server copy of every measured field
      // (filters incl. restrictions, snapshot, current price, order linkage);
      // only status/chasingConfirmed/plan-intents above came from the client.
      return [picked];
    });
  }

  return next;
}

export function getServerIntradayState(): IntradayEdgeState {
  return serverIntradayState;
}

export async function syncServerHeatmapFromIndianMarket(): Promise<{
  workspace: IntradayWorkspacePayload;
  heatmap: IndianMarketHeatmapResponse;
}> {
  const heatmap = await getIndianSectorHeatmap();
  const nextSectors: SectorPerformance[] = heatmap.sectors.map((s) => ({
    sector: s.sector,
    indexSymbol: s.indexSymbol,
    indexLevel: s.indexLevel,
    changePct: s.changePct,
    status: s.status,
    source: s.source,
    liquidPeers: s.liquidPeers,
  }));

  const hydrated = setServerIntradayState({
    ...serverIntradayState,
    tradingDay: {
      ...serverIntradayState.tradingDay,
      date: heatmap.as_of || serverIntradayState.tradingDay.date,
    },
    sectors: nextSectors,
  });

  return { workspace: hydrated, heatmap };
}

function classifyHeadlineCatalyst(headlines: Array<{ title: string }>, fallback?: CatalystType): CatalystType {
  if (fallback) return fallback;
  const primary = (headlines[0]?.title ?? "").toLowerCase();
  if (/(q[1-4]\b|quarter|results|earnings|profit|ebitda|revenue|dividend|guidance)/.test(primary)) {
    return "Quarterly Results";
  }
  if (/(fed|fomc|rbi|inflation|cpi|crude|tariff|us\s+market|nasdaq|global)/.test(primary)) {
    return "Global Cues";
  }
  return "Sector News";
}

async function buildLiveCandidateDraft(params: {
  symbol: string;
  sector?: string;
  source?: CandidateSource;
  catalystType?: CatalystType;
  catalystDescription?: string;
  orbMinutes?: 15 | 30;
  existing?: StockCandidate;
}): Promise<StockCandidate> {
  const orbMinutes: 15 | 30 = params.orbMinutes ?? (params.existing?.filters.technicalSetup.orbTimeframe === "30m" ? 30 : 15);
  const quote = await buildIndianCandidateFromMarket(params.symbol, params.sector, orbMinutes);
  const tickSize = quote.tickSize > 0 ? quote.tickSize : 0.05;
  const coreR = await coreRestrictions("NSE", quote.symbol).catch(() => null);
  const mainBoardSeries =
    coreR?.series != null && ["EQ", "BE", "BZ", "BL"].includes(coreR.series.toUpperCase());
  const sessionRefMs = Date.parse(quote.sessionDate ?? "");
  const nearbyExDate = (coreR?.exDates ?? []).some((d) => {
    const exMs = Date.parse(d);
    return (
      Number.isFinite(sessionRefMs) &&
      Number.isFinite(exMs) &&
      Math.abs(exMs - sessionRefMs) <= 3 * 86_400_000
    );
  });

  // Real top-of-book when the gateway had depth; otherwise synthesized tick.
  const realBid = typeof quote.bidPrice === "number" ? quote.bidPrice : null;
  const realAsk = typeof quote.askPrice === "number" ? quote.askPrice : null;
  const spreadStep =
    realBid !== null && realAsk !== null
      ? Number(Math.max(tickSize, realAsk - realBid).toFixed(2))
      : quote.currentPrice >= 1000
        ? 0.1
        : tickSize;

  const intraday = quote.intradayMetrics;
  const slDist =
    intraday && intraday.atr15m > 0
      ? Math.max(tickSize * 4, intraday.atr15m * 1.5, quote.atr14 * 0.35)
      : Math.max(1, quote.atr14 * 0.5);
  const estSl = roundToTick(Math.max(1, quote.currentPrice - slDist), tickSize);
  const estTarget = roundToTick(quote.currentPrice + slDist * 2, tickSize);

  const sectorMatch = serverIntradayState.sectors.find(
    (s) => s.sector.toLowerCase() === quote.sector.toLowerCase(),
  );
  const effectiveChange = quote.dayChangePct;
  const relSpread = effectiveChange - quote.niftyChangePct;

  const levelNotes: string[] = [];
  if (intraday) {
    levelNotes.push(`VWAP ${formatInrCurrency(intraday.vwap, 2)}`);
    levelNotes.push(
      `${orbMinutes}m ORB ${formatInrCurrency(orbMinutes === 30 ? intraday.orb30Low : intraday.orb15Low, 2)}–${formatInrCurrency(orbMinutes === 30 ? intraday.orb30High : intraday.orb15High, 2)}`,
    );
    if (intraday.atr15m > 0) {
      levelNotes.push(`15m ATR ${formatInrCurrency(intraday.atr15m, 2)} (${intraday.atr15mPct.toFixed(2)}%)`);
    }
  } else {
    levelNotes.push(
      `${quote.yahooSymbol} · NSE Daily ATR ${formatInrCurrency(quote.atr14, 2)} (${quote.atrPctOfPrice.toFixed(2)}%)`,
    );
  }
  levelNotes.push(quote.beta != null ? `β ${quote.beta.toFixed(2)}` : "β unknown");

  const prevPlan = params.existing?.positionPlan;
  const plan = calculatePositionPlan(
    prevPlan?.totalCapital ?? 100_000,
    prevPlan?.maxRiskPct ?? 1.0,
    quote.currentPrice,
    prevPlan?.plannedStopLoss && params.existing ? prevPlan.plannedStopLoss : estSl,
    params.existing && prevPlan?.keyLevelsNote ? prevPlan.keyLevelsNote : levelNotes.join(" · "),
    {
      productMode: prevPlan?.productMode ?? "MIS",
      plannedTarget: prevPlan?.plannedTarget ?? estTarget,
      tickSize,
      side: prevPlan?.side ?? "LONG",
    },
  );

  const book: Omit<CandidateFilters["liquidity"], "passed"> = {
    avgDailyVolume: quote.avgDailyVolume,
    bidPrice: realBid ?? quote.currentPrice,
    askPrice: realAsk ?? Number((quote.currentPrice + spreadStep).toFixed(2)),
    spread: spreadStep,
    bookObserved: quote.spread !== null,
    bidDepthQty: typeof quote.bidDepthQty === "number" ? quote.bidDepthQty : null,
    volumePaceRatio: quote.intradayMetrics?.volumePaceRatio ?? null,
  };

  const headlineSummary = quote.newsHeadlines[0]?.title;
  const catalystDesc =
    params.catalystDescription?.trim() ||
    (headlineSummary
      ? `${headlineSummary}${quote.newsHeadlines[0]?.publishedAt ? ` (${quote.newsHeadlines[0].publishedAt})` : ""}`
      : `${quote.sector} (${
          sectorMatch?.changePct != null
            ? `${sectorMatch.changePct >= 0 ? "+" : ""}${sectorMatch.changePct.toFixed(2)}%`
            : "NSE"
        }) · Quote ${formatInrCurrency(quote.currentPrice, 2)} · No fresh ticker headline`);

  // Measured-or-unknown: when 5m metrics or news evidence are absent the
  // gates must fail closed, never fall back to daily-percent guesses.
  const isFreshNews = quote.isFreshNews;

  const vwapStatus: VwapStatus = intraday ? intraday.vwapStatus : "Choppy Around VWAP";
  const orbBreakoutWithVolume = intraday ? intraday.orbBreakoutWithVolume : false;

  return {
    id: params.existing?.id ?? `cand_${Date.now()}_${quote.symbol}`,
    symbol: quote.symbol,
    name: `${quote.name} (${formatInrCurrency(quote.currentPrice, 2)})`,
    sector: quote.sector,
    source: params.source ?? params.existing?.source ?? "Sector Peer",
    currentPrice: quote.currentPrice,
    gapPct: quote.gapPct,
    dayChangePct: effectiveChange,
    niftyChangePct: quote.niftyChangePct,
    near52WeekExtreme: quote.near52WeekExtreme,
    chasingConfirmed: params.existing?.chasingConfirmed ?? Math.abs(effectiveChange) < 10,
    status: params.existing?.status ?? "RAW",
    filters: {
      liquidity: {
        ...book,
        passed: liquidityGate(book, quote.currentPrice, plan.calculatedQuantity).passed,
      },
      volatility: {
        atr14: intraday && intraday.atr15m > 0 ? intraday.atr15m : quote.atr14,
        atrTimeframe:
          intraday && intraday.atr15m > 0
            ? "15m"
            : (params.existing?.filters.volatility.atrTimeframe ?? "Daily"),
        atrPctOfPrice: intraday && intraday.atr15m > 0 ? intraday.atr15mPct : quote.atrPctOfPrice,
        beta: quote.beta,
        passed: true,
      },
      restrictions: params.existing?.filters.restrictions ?? {
        isCircuitProne: coreR ? mainBoardSeries : null,
        isT2T: coreR ? (coreR.isT2T === "yes" ? true : coreR.isT2T === "no" ? false : null) : null,
        isLowFreeFloat: coreR?.freeFloatPct == null ? null : coreR.freeFloatPct < 10,
        corporateActionVerified: nearbyExDate,
        passed: false,
      },
      catalyst: {
        type: classifyHeadlineCatalyst(quote.newsHeadlines, params.catalystType ?? params.existing?.filters.catalyst.type),
        description: catalystDesc,
        isFreshNews,
        passed: isFreshNews,
      },
      technicalSetup: {
        vwapStatus,
        orbTimeframe: orbMinutes === 30 ? "30m" : "15m",
        orbBreakoutWithVolume,
        relativeStrengthVsNifty:
          relSpread >= 0.65
            ? "Strong Outperformer"
            : relSpread <= -0.65
              ? "Strong Underperformer"
              : "In-Line / Weak",
        passed: vwapStatus !== "Choppy Around VWAP" && orbBreakoutWithVolume && Math.abs(relSpread) >= 0.65,
      },
    },
    positionPlan: plan,
    intradaySnapshot: {
      ...(quote.sessionDate ? { sessionDate: quote.sessionDate } : {}),
      ...(intraday
        ? {
            vwap: intraday.vwap,
            vwapUpper1: intraday.vwapUpper1,
            vwapLower1: intraday.vwapLower1,
            orb15High: intraday.orb15High,
            orb15Low: intraday.orb15Low,
            orb30High: intraday.orb30High,
            orb30Low: intraday.orb30Low,
            orbDirection: intraday.orbDirection,
            orComplete: intraday.orComplete === true,
            breakoutVolumeMultiple: intraday.breakoutVolumeMultiple,
            volumePaceRatio: intraday.volumePaceRatio ?? null,
            volumePaceMethod: intraday.volumePaceMethod ?? null,
            atr15m: intraday.atr15m,
            atr15mPct: intraday.atr15mPct,
          }
        : {}),
      dailyAtr14: quote.atr14,
      olsBeta: quote.olsBeta,
      tickSize,
      restrictionSource: coreR?.source ?? "unavailable",
      newsEvidenceCount: quote.isFreshNews ? quote.newsHeadlines.length : 0,
      newsHeadlines: quote.newsHeadlines,
      refreshedAt: new Date().toISOString(),
    },
  };
}

export async function createIndianCandidateInWorkspace(params: {
  symbol: string;
  sector?: string;
  source?: CandidateSource;
  catalystType?: CatalystType;
  catalystDescription?: string;
  orbMinutes?: 15 | 30;
}): Promise<{ workspace: IntradayWorkspacePayload; candidate: StockCandidate; alreadyExists: boolean }> {
  const cleanSym = params.symbol.trim().toUpperCase().replace(/\.(NS|BO)$/i, "");
  const existing = serverIntradayState.candidates.find(
    (c) => c.symbol.trim().toUpperCase().replace(/\.(NS|BO)$/i, "") === cleanSym,
  );
  if (existing) {
    return {
      workspace: getServerIntradayWorkspace(),
      candidate: existing,
      alreadyExists: true,
    };
  }

  const draft = await buildLiveCandidateDraft({
    symbol: cleanSym,
    sector: params.sector,
    source: params.source,
    catalystType: params.catalystType,
    catalystDescription: params.catalystDescription,
    orbMinutes: params.orbMinutes,
  });

  const hydrated = setServerIntradayState({
    ...serverIntradayState,
    activeDemo: "custom",
    tradingDay: {
      ...serverIntradayState.tradingDay,
      routineProgress: {
        ...serverIntradayState.tradingDay.routineProgress,
        postOpenScanDone: true,
      },
    },
    candidates: [draft, ...serverIntradayState.candidates],
  });

  const added = hydrated.state.candidates.find((c) => c.id === draft.id) ?? draft;
  return { workspace: hydrated, candidate: added, alreadyExists: false };
}

export async function refreshIndianCandidateInWorkspace(
  candidateId: string,
): Promise<{ workspace: IntradayWorkspacePayload; candidate: StockCandidate } | null> {
  const existing = serverIntradayState.candidates.find((c) => c.id === candidateId);
  if (!existing) return null;

  const refreshed = await buildLiveCandidateDraft({
    symbol: existing.symbol,
    sector: existing.sector,
    source: existing.source,
    existing,
  });

  const hydrated = setServerIntradayState({
    ...serverIntradayState,
    activeDemo: serverIntradayState.activeDemo === "active_banking" ? "custom" : serverIntradayState.activeDemo,
    candidates: serverIntradayState.candidates.map((c) => (c.id === candidateId ? refreshed : c)),
  });

  const updated = hydrated.state.candidates.find((c) => c.id === candidateId) ?? refreshed;
  return { workspace: hydrated, candidate: updated };
}

/**
 * Bulk refresh (spec 0006 Task 10 / AC-11): refresh the given candidates
 * (default all) through the measured assembly, one at a time. A failing
 * candidate keeps its stored state and reports an entry in `errors`; the
 * rest still refresh. Returns the hydrated workspace plus per-candidate
 * error notes keyed by candidate id.
 */
export async function refreshIndianCandidatesInWorkspace(
  candidateIds?: string[],
): Promise<{ workspace: IntradayWorkspacePayload; errors: Record<string, string> }> {
  const targets =
    candidateIds && candidateIds.length > 0
      ? candidateIds
      : serverIntradayState.candidates.map((c) => c.id);
  const errors: Record<string, string> = {};
  for (const id of targets) {
    try {
      const result = await refreshIndianCandidateInWorkspace(id);
      if (!result) errors[id] = `Candidate '${id}' not found in workspace.`;
    } catch (err) {
      errors[id] = err instanceof Error ? err.message : String(err);
    }
  }
  return { workspace: getServerIntradayWorkspace(), errors };
}

// ---------------------------------------------------------------------------
// Guarded order proposals (spec 0006 Task 9). A proposal mints a single-use
// token plus an idempotency key; confirm submits the bracket to core exactly
// once and only a core receipt marks the candidate ACTIVE_TRADE.
// ---------------------------------------------------------------------------

export interface OrderProposalSummary {
  candidateId: string;
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  entry: number;
  stopLoss: number;
  target: number;
  product: string;
}

export type OrderProposalResult =
  | { ok: true; token: string; expiresAt: string; summary: OrderProposalSummary }
  | { ok: false; status: number; detail: string };

export type OrderConfirmResult =
  | { ok: true; orderId: string; status: string; workspace: IntradayWorkspacePayload }
  | { ok: false; status: number; detail: string; state: "uncertain" | "rejected" };

export type OrderCancelResult =
  | { ok: true; workspace: IntradayWorkspacePayload }
  | { ok: false; status: number; detail: string; state: "uncertain" | "rejected" };

const ORDER_PROPOSAL_TTL_MS = 5 * 60 * 1000;

export function resetOrderProposalsForTests(): void {
  resetSharedOrderProposals();
}

export function buildBracketDto(
  candidate: StockCandidate,
): { ok: true; dto: CoreBracketDto; summary: OrderProposalSummary } | { ok: false; status: number; detail: string } {
  const plan = candidate.positionPlan;
  const entry = plan?.plannedEntry ?? 0;
  const stop = plan?.plannedStopLoss ?? 0;
  const target = plan?.plannedTarget ?? null;
  if (target == null || !(target > 0)) {
    return { ok: false, status: 422, detail: "Target price is required before proposing a bracket order." };
  }
  const isShort = plan?.side === "SHORT";
  const brackets = isShort ? target < entry && entry < stop : stop < entry && entry < target;
  if (!(stop > 0 && brackets)) {
    return {
      ok: false,
      status: 422,
      detail: isShort
        ? "Stop and target must bracket the entry (target below entry below stop for a short bracket)."
        : "Stop and target must bracket the entry (stop below entry below target for a long bracket).",
    };
  }
  const quantity = plan?.calculatedQuantity ?? 0;
  if (!(quantity > 0)) {
    return { ok: false, status: 422, detail: "Position size is zero at the current risk limit; widen the capital or risk percent or tighten the stop." };
  }
  const product = plan.productMode === "CNC" ? "CNC" : "MIS";
  const dtoSide = isShort ? "SELL" : "BUY";
  const dto: CoreBracketDto = {
    instrument_id: `NSE:${candidate.symbol.toUpperCase()}`,
    side: dtoSide,
    order_type: "LIMIT",
    quantity,
    price: entry.toFixed(2),
    stop_loss_price: stop.toFixed(2),
    target_price: target.toFixed(2),
    product,
  };
  return {
    ok: true,
    dto,
    summary: {
      candidateId: candidate.id,
      symbol: candidate.symbol.toUpperCase(),
      side: dtoSide,
      quantity,
      entry,
      stopLoss: stop,
      target,
      product,
    },
  };
}

export async function proposeOrder(candidateId: string): Promise<OrderProposalResult> {
  const existing = serverIntradayState.candidates.find((c) => c.id === candidateId);
  if (!existing) {
    return { ok: false, status: 404, detail: `Candidate '${candidateId}' not found in workspace.` };
  }
  if (serverIntradayState.revengeCooldownActive) {
    return {
      ok: false,
      status: 423,
      detail: "Revenge-trading cooldown is active. Confirm the process reset in the journal before proposing a trade.",
    };
  }
  if (existing.status === "ACTIVE_TRADE") {
    return {
      ok: false,
      status: 409,
      detail: `Candidate is already an active trade${existing.orderId ? ` (order ${existing.orderId})` : ""}.`,
    };
  }
  // Inc2a: block a replacement intent while the original outcome is
  // uncertain (candidate flag, or the shared store still holding an
  // uncertain proposal for this candidate after a restart).
  const pendingProposal = listStoredOrderProposals().find(
    (p) => p.refId === candidateId && p.state === "uncertain",
  );
  if (existing.submissionUncertain || pendingProposal) {
    return {
      ok: false,
      status: 409,
      detail: "A submission for this candidate has an uncertain outcome. Re-confirm the original proposal to reconcile against core before proposing a replacement.",
    };
  }

  const refreshed = await refreshIndianCandidateInWorkspace(candidateId);
  if (!refreshed) {
    return { ok: false, status: 404, detail: `Candidate '${candidateId}' not found in workspace.` };
  }
  const candidate = refreshed.candidate;
  const evaluated = evaluateCandidateFilters(candidate);
  if (!evaluated.summary.allPassed) {
    const reasons = [...evaluated.summary.autoRejectReasons];
    if (reasons.length === 0) {
      reasons.push(`only ${evaluated.summary.passedCount}/5 gates pass`);
    }
    return {
      ok: false,
      status: 409,
      detail: `Candidate does not pass all 5 gates (${evaluated.summary.passedCount}/5): ${reasons.join("; ")}`,
    };
  }
  if (candidate.status !== "FINAL_WATCHLIST") {
    return { ok: false, status: 409, detail: "Candidate is not on the final watchlist." };
  }

  const built = buildBracketDto(candidate);
  if (!built.ok) return built;

  const token = crypto.randomUUID();
  const expiresAtMs = Date.now() + ORDER_PROPOSAL_TTL_MS;
  registerOrderProposal({
    token,
    kind: "bracket",
    dto: built.dto,
    source: "intraday",
    refId: candidate.id,
    expiresAtMs,
  });
  return { ok: true, token, expiresAt: new Date(expiresAtMs).toISOString(), summary: built.summary };
}

/** W1C T1: reject a confirm whose live entry drifted more than this from
 * the propose-time price. The proposal was reviewed at the proposed price;
 * beyond this band the user is confirming a different trade. */
const CONFIRM_MAX_PRICE_DRIFT_PCT = 0.5;

export async function confirmOrder(token: string): Promise<OrderConfirmResult> {
  // Inc2a + W1C T1/T3: one confirm path. The shared confirmOrderProposal
  // owns submit/delete/uncertain bookkeeping under the intent key minted at
  // propose; this wrapper adds the intraday recheck before submitting and
  // the candidate ACTIVE_TRADE marking after core accepts. The
  // /api/orders/confirm route delegates intraday proposals here, so both
  // routes run exactly this path.
  const proposal = getStoredOrderProposal(token);
  if (!proposal) {
    return { ok: false, status: 403, detail: "Unknown or expired confirmation token.", state: "rejected" };
  }

  // Confirm-time recheck (T1), skipped only when reconciling an uncertain
  // intent: that order may already be live at core under the original DTO,
  // so a retry must reconcile it, not re-litigate gates/price.
  if (proposal.source === "intraday" && proposal.refId && proposal.state !== "uncertain") {
    const candidateId = proposal.refId;
    const candidate = serverIntradayState.candidates.find((c) => c.id === candidateId);
    if (!candidate) {
      deleteStoredOrderProposal(token);
      return {
        ok: false,
        status: 409,
        detail: "Candidate is no longer in the workspace; the proposal was rejected without submitting. Re-propose from the current watchlist.",
        state: "rejected",
      };
    }
    if (serverIntradayState.revengeCooldownActive) {
      deleteStoredOrderProposal(token);
      return {
        ok: false,
        status: 409,
        detail: "Revenge-trading cooldown is active; the proposal was rejected at confirm instead of submitting.",
        state: "rejected",
      };
    }
    let refreshed: { candidate: StockCandidate } | null;
    try {
      refreshed = await refreshIndianCandidateInWorkspace(candidateId);
    } catch {
      // Belt-and-suspenders: an unexpected throw is also a failed recheck.
      // The proposal is kept so the same token can re-confirm later.
      return {
        ok: false,
        status: 503,
        detail: "Could not recheck gates and price at confirm (live feed unavailable); nothing was submitted. Re-confirm with the same token when the feed is back.",
        state: "rejected",
      };
    }
    if (!refreshed) {
      deleteStoredOrderProposal(token);
      return {
        ok: false,
        status: 409,
        detail: "Candidate is no longer in the workspace; the proposal was rejected without submitting. Re-propose from the current watchlist.",
        state: "rejected",
      };
    }
    // Feed-down detection on the refresh RESULT (W1C fix round): the
    // refresh path never throws on feed failure — budgeted() resolves nulls
    // and the candidate is built from empty data (currentPrice 0, no daily
    // bars so dailyAtr14 0). That is an unmeasured recheck, not a gate
    // failure: fail closed with a retryable 503 and keep the proposal
    // token, instead of the 409+delete a gate rejection would do.
    const refreshedCandidate = refreshed.candidate;
    const dailyAtr14 = refreshedCandidate.intradaySnapshot?.dailyAtr14;
    const feedDown =
      !(refreshedCandidate.currentPrice > 0) ||
      !(typeof dailyAtr14 === "number" && dailyAtr14 > 0);
    if (feedDown) {
      return {
        ok: false,
        status: 503,
        detail: "Could not recheck gates and price at confirm (live feed unavailable: no live quote or daily data in the refresh); nothing was submitted. Re-confirm with the same token when the feed is back.",
        state: "rejected",
      };
    }
    const evaluated = evaluateCandidateFilters(refreshed.candidate);
    if (!evaluated.summary.allPassed) {
      deleteStoredOrderProposal(token);
      const reasons = [...evaluated.summary.autoRejectReasons];
      if (reasons.length === 0) {
        reasons.push(`only ${evaluated.summary.passedCount}/5 gates pass`);
      }
      return {
        ok: false,
        status: 409,
        detail: `Candidate no longer passes all 5 gates at confirm (${evaluated.summary.passedCount}/5): ${reasons.join("; ")}. The proposal was rejected without submitting; re-propose if it recovers.`,
        state: "rejected",
      };
    }
    const proposedPrice = Number((proposal.dto as CoreBracketDto).price);
    const liveEntry = refreshed.candidate.positionPlan?.plannedEntry ?? refreshed.candidate.currentPrice;
    if (Number.isFinite(proposedPrice) && proposedPrice > 0 && Number.isFinite(liveEntry)) {
      const driftPct = (Math.abs(liveEntry - proposedPrice) / proposedPrice) * 100;
      if (driftPct > CONFIRM_MAX_PRICE_DRIFT_PCT) {
        deleteStoredOrderProposal(token);
        return {
          ok: false,
          status: 409,
          detail: `Entry price drifted ${driftPct.toFixed(2)}% since proposal (proposed ₹${proposedPrice.toFixed(2)}, live ₹${liveEntry.toFixed(2)}); the proposal was rejected without submitting. Re-propose at the live price.`,
          state: "rejected",
        };
      }
    }
  }

  const result = await confirmOrderProposal(token);
  if (!result.ok) {
    if (result.state === "uncertain" && proposal.refId) {
      setServerIntradayState({
        ...serverIntradayState,
        candidates: serverIntradayState.candidates.map((c) =>
          c.id === proposal.refId ? { ...c, submissionUncertain: true } : c,
        ),
      });
    }
    return { ok: false, status: result.status, detail: result.detail, state: result.state };
  }

  const candidate = serverIntradayState.candidates.find((c) => c.id === proposal.refId);
  if (!candidate) {
    // Core already accepted under this intent key; report uncertain (not
    // rejected) so no replacement is proposed for a live order.
    return { ok: false, status: 404, detail: "Candidate is no longer in the workspace; the submitted order needs manual reconciliation.", state: "uncertain" };
  }
  const workspace = setServerIntradayState({
    ...serverIntradayState,
    candidates: serverIntradayState.candidates.map((c) =>
      c.id === proposal.refId
        ? {
            ...c,
            status: "ACTIVE_TRADE" as CandidateStatus,
            orderId: result.orderId,
            // One cancel intent per attached order, minted with the order.
            cancelIdempotencyKey: c.cancelIdempotencyKey ?? crypto.randomUUID(),
            submissionUncertain: false,
          }
        : c,
    ),
  });
  return { ok: true, orderId: result.orderId, status: result.status, workspace };
}

export async function cancelOrder(candidateId: string): Promise<OrderCancelResult> {
  const candidate = serverIntradayState.candidates.find((c) => c.id === candidateId);
  if (!candidate) {
    return { ok: false, status: 404, detail: `Candidate '${candidateId}' not found in workspace.`, state: "rejected" };
  }
  if (!candidate.orderId) {
    return { ok: false, status: 409, detail: "No core order is attached to this candidate.", state: "rejected" };
  }
  // Inc2a: one cancel intent per attached order. The key is minted once,
  // persisted on the candidate (and with it the intraday state file), and
  // reused across retries so a lost cancel response reconciles against core
  // instead of looking like a fresh cancel attempt.
  const cancelKey = candidate.cancelIdempotencyKey ?? crypto.randomUUID();
  if (cancelKey !== candidate.cancelIdempotencyKey) {
    setServerIntradayState({
      ...serverIntradayState,
      candidates: serverIntradayState.candidates.map((c) =>
        c.id === candidateId ? { ...c, cancelIdempotencyKey: cancelKey } : c,
      ),
    });
  }
  const result = await coreCancelOrder(candidate.orderId, cancelKey);
  if (!result.ok) {
    if (result.outcome === "uncertain") {
      setServerIntradayState({
        ...serverIntradayState,
        candidates: serverIntradayState.candidates.map((c) =>
          c.id === candidateId ? { ...c, submissionUncertain: true } : c,
        ),
      });
      return {
        ok: false,
        status: 202,
        detail: `${result.detail} Retry the cancel for the same order to reconcile against core under the original cancel intent.`,
        state: "uncertain",
      };
    }
    return { ok: false, status: result.status, detail: result.detail, state: "rejected" };
  }
  const workspace = setServerIntradayState({
    ...serverIntradayState,
    candidates: serverIntradayState.candidates.map((c) =>
      c.id === candidateId
        ? { ...c, status: "FINAL_WATCHLIST" as CandidateStatus, orderId: undefined, cancelIdempotencyKey: undefined, submissionUncertain: false }
        : c,
    ),
  });
  return { ok: true, workspace };
}
