import { formatInrCurrency } from "../../shared/format.ts";
import { getJson, postJson, ApiError } from "./client";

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
  category:
    | "Quarterly Earnings"
    | "RBI / Policy"
    | "Inflation / Macro"
    | "Global Cues"
    | "Sector News";
  headline: string;
  impactedSector: string;
  loggedAt: string;
}

export interface SectorPerformance {
  sector: string;
  indexSymbol?: string;
  indexLevel?: number;
  /** Null when the gateway gave no session-correct baseline; 0 is a flat session. */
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
  /** Spec 0006 AC-9: round-trip fees at stop / at target (null = no target). */
  feesAtStop?: number;
  feesAtTarget?: number | null;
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

export interface IntradayMarketBreadthSnapshot {
  as_of: string;
  universeCount: number;
  evaluatedSymbols: number;
  advances: number;
  declines: number;
  adRatio: number | null;
  pctAboveSma20: number | null;
  source: "datalake" | "unavailable";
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

export interface MacroVolatilityInstrumentSummary {
  symbol: string;
  label: string;
  unit: string;
  last_price: number;
  change_30d_pct: number;
  current_vol_pct: number;
  avg_vol_pct: number;
  min_vol_pct: number;
  max_vol_pct: number;
  source: string;
}

export interface MacroVolatilityPoint {
  date: string;
  crudeVolPct: number;
  dxyVolPct: number;
  crudePrice: number;
  dxyPrice: number;
}

export interface MacroStabilityAssessment {
  regime: "Calm" | "Moderate" | "Elevated";
  tone: "success" | "warning" | "danger";
  summary: string;
}

export interface MacroVolatilityResponse {
  as_of: string;
  window_days: number;
  vol_window: number;
  stability: MacroStabilityAssessment;
  crude: MacroVolatilityInstrumentSummary;
  dxy: MacroVolatilityInstrumentSummary;
  points: MacroVolatilityPoint[];
}

export const MAX_WATCHLIST_CAP = 5;

export function getTodayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function formatInr(amount: number | null | undefined, decimals = 0): string {
  return formatInrCurrency(amount, decimals);
}

export function formatSignedInr(amount: number | null | undefined): string {
  if (amount == null || !Number.isFinite(amount)) return "—";
  return `${amount > 0 ? "+" : ""}${formatInrCurrency(amount, 0)}`;
}

export function formatIndianNumber(value: number): string {
  if (!Number.isFinite(value)) return "0";
  return value.toLocaleString("en-IN");
}

/* Desk workspace projection (W4E T2): GET /desk/state is server-owned and
 * read-only in the core schema — there is no PUT-state route. Local edits
 * are in-memory drafts (view state) until a desk command (evaluate /
 * propose / confirm / cancel) sends them. */

interface DeskCandidateWire {
  record?: Record<string, unknown>;
  gate_result?: Record<string, unknown> | null;
  plan?: Record<string, unknown> | null;
}

function wireNum(raw: unknown): number {
  const n = Number(raw);
  return Number.isFinite(n) ? n : 0;
}

function wireStr(raw: unknown): string {
  return typeof raw === "string" ? raw : "";
}

function deskCandidateToView(wire: DeskCandidateWire): StockCandidate {
  const record = wire.record ?? {};
  const cand = (record.candidate && typeof record.candidate === "object" ? record.candidate : {}) as Record<string, unknown>;
  const market = (record.market && typeof record.market === "object" ? record.market : {}) as Record<string, unknown>;
  const plan = (wire.plan && typeof wire.plan === "object" ? wire.plan : {}) as Record<string, unknown>;
  const gate = (wire.gate_result && typeof wire.gate_result === "object" ? wire.gate_result : {}) as Record<string, unknown>;
  const filters: CandidateFilters = {
    liquidity: {
      avgDailyVolume: wireNum(market.avg_daily_volume),
      bidPrice: wireNum(market.bid_price),
      askPrice: wireNum(market.ask_price),
      spread: wireNum(gate.spread),
      bookObserved: market.book_observed === true,
      bidDepthQty: market.bid_depth_qty === null || market.bid_depth_qty === undefined ? null : wireNum(market.bid_depth_qty),
      volumePaceRatio: null,
      passed: gate.liquidity_passed === true,
    },
    volatility: {
      atr14: wireNum(market.atr14),
      atrTimeframe: wireStr(market.atr_timeframe) === "15m" ? "15m" : "Daily",
      atrPctOfPrice: wireNum(gate.atr_pct_of_price),
      beta: market.beta === null || market.beta === undefined ? null : wireNum(market.beta),
      passed: gate.volatility_passed === true,
    },
    restrictions: {
      isCircuitProne: (cand.is_circuit_prone as boolean | null) ?? null,
      isT2T: (cand.is_t2t as boolean | null) ?? null,
      isLowFreeFloat: (cand.is_low_free_float as boolean | null) ?? null,
      corporateActionVerified: (cand.corporate_action_verified as boolean | null) ?? null,
      passed: gate.restrictions_passed === true,
    },
    catalyst: {
      type: (wireStr(cand.catalyst_type) || "None") as CatalystType,
      description: "",
      isFreshNews: cand.is_fresh_news === true,
      passed: gate.catalyst_passed === true,
    },
    technicalSetup: {
      vwapStatus: (wireStr(cand.vwap_status) || "Choppy Around VWAP") as VwapStatus,
      orbTimeframe: "15m",
      orbBreakoutWithVolume: cand.orb_breakout_with_volume === true,
      relativeStrengthVsNifty: (wireStr(cand.relative_strength_vs_nifty) || "In-Line / Weak") as RelativeStrengthStatus,
      passed: gate.technical_passed === true,
    },
  };
  const positionPlan: PositionPlan = {
    totalCapital: wireNum(plan.total_capital ?? cand.total_capital),
    maxRiskPct: wireNum(plan.max_risk_pct ?? cand.max_risk_pct),
    maxRiskAmount: wireNum(plan.max_risk_amount),
    plannedEntry: wireNum(plan.planned_entry ?? cand.planned_entry),
    plannedStopLoss: wireNum(plan.planned_stop_loss ?? cand.planned_stop_loss),
    plannedTarget: plan.planned_target === null || plan.planned_target === undefined ? undefined : wireNum(plan.planned_target),
    side: wireStr(plan.side ?? cand.side) === "SHORT" ? "SHORT" : "LONG",
    productMode: wireStr(plan.product_mode ?? cand.product_mode) === "CNC" ? "CNC" : "MIS",
    tickSize: wireNum(plan.tick_size ?? cand.tick_size) || undefined,
    riskPerShare: wireNum(plan.risk_per_share),
    calculatedQuantity: wireNum(plan.calculated_quantity ?? cand.planned_quantity),
    capitalDeployed: wireNum(plan.capital_deployed),
    capitalAllocationPct: wireNum(plan.capital_allocation_pct),
    marginRequired: plan.margin_required === undefined ? undefined : wireNum(plan.margin_required),
    estimatedCharges: plan.estimated_charges === undefined ? undefined : wireNum(plan.estimated_charges),
    breakevenPrice: plan.breakeven_price === undefined ? undefined : wireNum(plan.breakeven_price),
    netRewardRatio: plan.net_reward_ratio === undefined || plan.net_reward_ratio === null ? null : wireNum(plan.net_reward_ratio),
    keyLevelsNote: wireStr(plan.key_levels_note ?? cand.key_levels_note),
  };
  return {
    id: wireStr(record.id),
    symbol: wireStr(record.symbol),
    name: wireStr(record.symbol),
    sector: wireStr(record.sector),
    source: "Sector Peer",
    currentPrice: wireNum(record.current_price),
    gapPct: 0,
    dayChangePct: wireNum(record.day_change_pct),
    niftyChangePct: 0,
    near52WeekExtreme: false,
    chasingConfirmed: cand.chasing_confirmed === true,
    filters,
    status: (wireStr(record.status) || "RAW") as CandidateStatus,
    positionPlan,
    orderId: typeof record.order_id === "string" ? record.order_id : undefined,
  };
}

export async function fetchIntradayWorkspace(): Promise<IntradayWorkspacePayload> {
  const wire = await getJson<Record<string, unknown>>("/api/desk/state");
  const candidatesWire = (Array.isArray(wire.candidates) ? wire.candidates : []) as DeskCandidateWire[];
  const sectorsWire = (Array.isArray(wire.sectors) ? wire.sectors : []) as Array<Record<string, unknown>>;
  const candidates = candidatesWire.map(deskCandidateToView);
  const passingCount = typeof wire.passing_count === "number" ? wire.passing_count : 0;
  const watchlistCount = typeof wire.watchlist_count === "number" ? wire.watchlist_count : 0;
  const isNoTradeDay = wire.is_no_trade_day === true;
  const state: IntradayEdgeState = {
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
      isNoTradeDay,
      manualNoTradeOverride: false,
    },
    newsEvents: [],
    sectors: sectorsWire.map((s) => ({
      sector: wireStr(s.sector),
      indexSymbol: wireStr(s.index_symbol ?? s.indexSymbol),
      indexLevel: typeof s.index_level === "number" ? s.index_level : undefined,
      changePct: typeof s.change_pct === "number" ? s.change_pct : typeof s.changePct === "number" ? s.changePct : null,
      status: (wireStr(s.status) || "Mixed") as SectorPerformance["status"],
      source: wireStr(s.source) || undefined,
      liquidPeers: Array.isArray(s.liquid_peers) ? (s.liquid_peers as string[]) : [],
    })),
    candidates,
    journalEntries: [],
    archivedDays: [],
    revengeCooldownActive: false,
    lastLossSymbol: null,
  };
  return {
    state,
    computed: {
      isNoTradeDay,
      passingCount,
      watchlistCount,
      evaluations: {},
      guardrails: [],
      journalAnalytics: {
        totalLogged: 0,
        tradeCount: 0,
        noTradeDays: 0,
        overallWinRatePct: 0,
        totalNetPnl: 0,
        avgWin: 0,
        avgLoss: 0,
        payoffRatio: null,
        expectancyPerTrade: 0,
        equityCurve: [],
        processComparison: {
          followed: { label: "followed", trades: 0, wins: 0, winRatePct: 0, netPnl: 0 },
          skipped: { label: "skipped", trades: 0, wins: 0, winRatePct: 0, netPnl: 0 },
        },
        byCatalyst: [],
        bySentiment: [],
      },
    },
  };
}

/** No core PUT-state route exists: the draft stays in-memory (view state)
 * and the server desk projection remains the source of truth on refetch. */
export async function saveIntradayWorkspace(
  state: IntradayEdgeState,
): Promise<IntradayWorkspacePayload> {
  return { state, computed: (await fetchIntradayWorkspace()).computed };
}


export interface IndianMarketHeatmapResponse {
  as_of: string;
  market: "IN";
  currency: "INR";
  benchmarks: {
    nifty50: { symbol: string; name: string; last: number; changePct: number | null; source: string };
    sensex: { symbol: string; name: string; last: number; changePct: number | null; source: string };
  };
  sectors: Array<{
    sector: string;
    indexSymbol: string;
    indexLevel: number;
    changePct: number | null;
    change5dPct: number | null;
    status: "Strong" | "Mixed" | "Weak";
    currency: "INR";
    source: string;
    liquidPeers: string[];
  }>;
}

export interface IndianScreenerItem {
  symbol: string;
  yahooSymbol: string;
  name: string;
  sector: string;
  exchange: "NSE";
  currency: "INR";
  lastPrice: number;
  formattedPrice: string;
  prevClose: number;
  dayChangePct: number;
  gapPct: number;
  avgDailyVolume: number;
  latestVolume: number;
  volumeRatio: number;
  /** Spec 0006 AC-7: elapsed-window pace when measured, else null. */
  paceRatio?: number | null;
  paceMethod?: "same-minutes" | "elapsed-fraction" | null;
  atr14: number;
  atrPctOfPrice: number;
  beta: number | null;
  near52WeekExtreme: boolean;
  bucket: "Top Gainers" | "Top Losers" | "Volume Shockers" | "Gap-Up / Gap-Down" | "52W High / Low";
  source: string;
}

export interface IndianScreenerResponse {
  as_of: string;
  market: "IN";
  currency: "INR";
  universeCount?: number;
  evaluatedSymbols?: number;
  /** Last session the lake should hold; differs from as_of when the lake lags. */
  expectedDate?: string;
  hasGap?: boolean;
  benchmarks: {
    // Null means no session-correct baseline; render "—", never "+0.00%".
    nifty50: { symbol: string; name: string; last: number; changePct: number | null };
    sensex: { symbol: string; name: string; last: number; changePct: number | null };
  };
  items: IndianScreenerItem[];
}

export async function fetchIndianHeatmap(): Promise<IndianMarketHeatmapResponse> {
  const wire = await getJson<Record<string, unknown>>("/api/market/heatmap");
  const benchmarks = (wire.benchmarks && typeof wire.benchmarks === "object" ? wire.benchmarks : {}) as Record<string, Record<string, unknown>>;
  const bench = (b: Record<string, unknown> | undefined) => ({
    symbol: wireStr(b?.symbol),
    name: wireStr(b?.name),
    last: wireNum(b?.last),
    changePct: typeof b?.changePct === "number" ? b.changePct : typeof b?.change_pct === "number" ? b.change_pct : null,
    source: wireStr(b?.source),
  });
  const sectorsWire = (Array.isArray(wire.sectors) ? wire.sectors : []) as Array<Record<string, unknown>>;
  return {
    as_of: wireStr(wire.as_of),
    market: "IN",
    currency: "INR",
    benchmarks: {
      nifty50: bench(benchmarks.nifty50),
      sensex: bench(benchmarks.sensex),
    },
    sectors: sectorsWire.map((s) => ({
      sector: wireStr(s.sector),
      indexSymbol: wireStr(s.indexSymbol ?? s.index_symbol ?? s.symbol),
      indexLevel: wireNum(s.indexLevel ?? s.index_level ?? s.last),
      changePct: typeof s.changePct === "number" ? s.changePct : typeof s.change_pct === "number" ? s.change_pct : null,
      change5dPct: typeof s.change5dPct === "number" ? s.change5dPct : typeof s.change_5d_pct === "number" ? s.change_5d_pct : null,
      status: (wireStr(s.status) || "Mixed") as IndianMarketHeatmapResponse["sectors"][number]["status"],
      currency: "INR",
      source: wireStr(s.source),
      liquidPeers: Array.isArray(s.liquidPeers) ? (s.liquidPeers as string[]) : Array.isArray(s.liquid_peers) ? (s.liquid_peers as string[]) : [],
    })),
  };
}

export async function syncIntradayHeatmap(): Promise<{
  workspace: IntradayWorkspacePayload;
  heatmap: IndianMarketHeatmapResponse;
}> {
  const heatmap = await fetchIndianHeatmap();
  await postJson("/api/desk/workspace/heatmap", {
    as_of: heatmap.as_of,
    sectors: heatmap.sectors.map((s) => ({
      sector: s.sector,
      index_symbol: s.indexSymbol,
      index_level: s.indexLevel,
      change_pct: s.changePct,
      status: s.status,
      source: s.source,
      liquid_peers: s.liquidPeers,
    })),
  });
  const workspace = await fetchIntradayWorkspace();
  return { workspace, heatmap };
}

export async function fetchIntradayBreadth(): Promise<IntradayMarketBreadthSnapshot> {
  // dma 20: the panel labels this figure "% > 20-DMA".
  const wire = await postJson<Record<string, unknown>>("/api/lake/breadth", { days: 10, dma: 20 });
  // The counts live on the per-day rows, newest first; there are no top-level totals.
  const latest = (Array.isArray(wire.rows) ? wire.rows[0] : undefined) as Record<string, unknown> | undefined;
  const advances = wireNum(latest?.advances);
  const declines = wireNum(latest?.declines);
  return {
    as_of: wireStr(latest?.date ?? wire.data_max_date ?? wire.latest_breadth_date),
    universeCount: wireNum(wire.universe_count),
    evaluatedSymbols: wireNum(latest?.total_symbols),
    advances,
    declines,
    adRatio: declines > 0 ? advances / declines : null,
    pctAboveSma20: typeof latest?.pct_above_dma === "number" ? latest.pct_above_dma : null,
    source: wire.ok && latest ? "datalake" : "unavailable",
  };
}

export async function fetchIndianScreener(): Promise<IndianScreenerResponse> {
  const wire = await postJson<Record<string, unknown>>("/api/lake/intraday-screener", {});
  const rows = (Array.isArray(wire.rows) ? wire.rows : []) as Array<Record<string, unknown>>;
  const benchmarks = (wire.benchmarks && typeof wire.benchmarks === "object" ? wire.benchmarks : {}) as Record<string, Record<string, unknown>>;
  const bench = (b: Record<string, unknown> | undefined) => ({
    symbol: wireStr(b?.symbol),
    name: wireStr(b?.name),
    last: wireNum(b?.last),
    changePct: typeof b?.changePct === "number" ? (b.changePct as number) : typeof b?.change_pct === "number" ? (b.change_pct as number) : null,
  });
  return {
    as_of: wireStr(wire.data_max_date),
    market: "IN",
    currency: "INR",
    universeCount: wireNum(wire.universe_count),
    evaluatedSymbols: wireNum(wire.evaluated_symbols),
    expectedDate: wireStr(wire.expected_last_closed_date),
    hasGap: wire.has_gap === true,
    benchmarks: {
      nifty50: bench(benchmarks.nifty50),
      sensex: bench(benchmarks.sensex),
    },
    items: rows.map((r) => ({
      symbol: wireStr(r.symbol),
      yahooSymbol: wireStr(r.symbol),
      name: wireStr(r.name ?? r.symbol),
      sector: wireStr(r.sector),
      exchange: "NSE",
      currency: "INR",
      lastPrice: wireNum(r.lastPrice ?? r.last_price ?? r.last_close ?? r.close),
      formattedPrice: "",
      prevClose: wireNum(r.prevClose ?? r.prev_close),
      dayChangePct: typeof r.dayChangePct === "number" ? r.dayChangePct : typeof r.day_change_pct === "number" ? r.day_change_pct : 0,
      gapPct: 0,
      avgDailyVolume: wireNum(r.avgDailyVolume ?? r.avg_daily_volume),
      latestVolume: wireNum(r.latestVolume ?? r.volume),
      volumeRatio: wireNum(r.volumeRatio ?? r.volume_ratio),
      paceRatio: null,
      paceMethod: null,
      atr14: wireNum(r.atr14),
      atrPctOfPrice: wireNum(r.atrPctOfPrice ?? r.atr_pct_of_price ?? r.atr_pct),
      beta: r.beta === null || r.beta === undefined ? null : wireNum(r.beta),
      near52WeekExtreme: r.near52WeekExtreme === true || r.near_52_week_extreme === true,
      bucket: (wireStr(r.bucket) || "Top Gainers") as IndianScreenerItem["bucket"],
      source: wireStr(r.source) || wireStr(wire.source),
    })),
  };
}

export async function importIndianCandidateFromMarket(params: {
  symbol: string;
  sector?: string;
  source?: CandidateSource;
  catalystType?: CatalystType;
  catalystDescription?: string;
  orbMinutes?: 15 | 30;
}): Promise<{
  workspace: IntradayWorkspacePayload;
  candidate: StockCandidate;
  alreadyExists: boolean;
}> {
  // No core candidates/from-symbol route exists in the schema: the import
  // is a local draft candidate (in-memory view state) over the server
  // workspace. Desk commands against it will 404 until INT adds the route.
  void params;
  const workspace = await fetchIntradayWorkspace();
  const existing = workspace.state.candidates.find((c) => c.symbol === params.symbol);
  if (existing) return { workspace, candidate: existing, alreadyExists: true };
  const candidate: StockCandidate = {
    id: params.symbol,
    symbol: params.symbol,
    name: params.symbol,
    sector: params.sector ?? "",
    source: params.source ?? "Sector Peer",
    currentPrice: 0,
    gapPct: 0,
    dayChangePct: 0,
    niftyChangePct: 0,
    near52WeekExtreme: false,
    chasingConfirmed: false,
    filters: {
      liquidity: { avgDailyVolume: 0, bidPrice: 0, askPrice: 0, spread: 0, passed: false },
      volatility: { atr14: 0, atrTimeframe: "Daily", atrPctOfPrice: 0, beta: null, passed: false },
      restrictions: { isCircuitProne: null, isT2T: null, isLowFreeFloat: null, corporateActionVerified: null, passed: false },
      catalyst: { type: params.catalystType ?? "None", description: params.catalystDescription ?? "", isFreshNews: false, passed: false },
      technicalSetup: { vwapStatus: "Choppy Around VWAP", orbTimeframe: params.orbMinutes === 30 ? "30m" : "15m", orbBreakoutWithVolume: false, relativeStrengthVsNifty: "In-Line / Weak", passed: false },
    },
    status: "RAW",
    positionPlan: {
      totalCapital: 0,
      maxRiskPct: 0,
      maxRiskAmount: 0,
      plannedEntry: 0,
      plannedStopLoss: 0,
      riskPerShare: 0,
      calculatedQuantity: 0,
      capitalDeployed: 0,
      capitalAllocationPct: 0,
      keyLevelsNote: "",
    },
  };
  return {
    workspace: { ...workspace, state: { ...workspace.state, candidates: [...workspace.state.candidates, candidate] } },
    candidate,
    alreadyExists: false,
  };
}

export async function refreshIndianCandidate(id: string): Promise<{
  workspace: IntradayWorkspacePayload;
  candidate: StockCandidate;
}> {
  const workspace = await fetchIntradayWorkspace();
  const candidate = workspace.state.candidates.find((c) => c.id === id);
  if (!candidate) throw new ApiError(`candidate ${id} not found on desk`, 404, "not_found");
  return { workspace, candidate };
}

/** Bulk refresh: re-read the server desk projection. */
export async function refreshIndianCandidates(candidateIds?: string[]): Promise<{
  workspace: IntradayWorkspacePayload;
  errors: Record<string, string>;
}> {
  void candidateIds;
  const workspace = await fetchIntradayWorkspace();
  return { workspace, errors: {} };
}

export interface IntradayOrderProposal {
  token: string;
  expiresAt: string;
  summary: {
    candidateId: string;
    symbol: string;
    side: "BUY" | "SELL";
    quantity: number;
    entry: number;
    stopLoss: number;
    target: number;
    product: string;
  };
}

export async function proposeIntradayOrder(
  candidateId: string,
  candidate?: StockCandidate,
): Promise<IntradayOrderProposal> {
  const wire = await postJson<Record<string, unknown>>("/api/desk/propose", { candidate_id: candidateId });
  const plan = candidate?.positionPlan;
  return {
    token: wireStr(wire.proposal_id),
    expiresAt: wireStr(wire.expires_at),
    summary: {
      candidateId,
      symbol: candidate?.symbol ?? candidateId,
      side: plan?.side === "SHORT" ? "SELL" : "BUY",
      quantity: plan?.calculatedQuantity ?? 0,
      entry: plan?.plannedEntry ?? 0,
      stopLoss: plan?.plannedStopLoss ?? 0,
      target: plan?.plannedTarget ?? 0,
      product: plan?.productMode ?? "MIS",
    },
  };
}

export async function confirmIntradayOrder(token: string): Promise<{
  orderId: string;
  status: string;
  workspace: IntradayWorkspacePayload;
}> {
  const wire = await postJson<Record<string, unknown>>(
    `/api/desk/proposals/${encodeURIComponent(token)}/confirm`,
    undefined,
  );
  const workspace = await fetchIntradayWorkspace();
  return { orderId: wireStr(wire.order_id), status: wireStr(wire.status), workspace };
}

export async function cancelIntradayOrder(candidateId: string): Promise<IntradayWorkspacePayload> {
  const before = await fetchIntradayWorkspace();
  const candidate = before.state.candidates.find((c) => c.id === candidateId);
  if (!candidate?.orderId) {
    throw new ApiError(`candidate ${candidateId} has no live order to cancel`, 404, "not_found");
  }
  await postJson(`/api/desk/orders/${encodeURIComponent(candidate.orderId)}/cancel`, {
    idempotency_key: crypto.randomUUID(),
  });
  return fetchIntradayWorkspace();
}
