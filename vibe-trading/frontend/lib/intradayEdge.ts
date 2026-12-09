import { formatInrCurrency } from "../../shared/format.ts";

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

export const INTRADAY_STORAGE_KEY = "vibe-trading:intraday-edge:v2";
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

export async function fetchMacroVolatility(days = 30): Promise<MacroVolatilityResponse> {
  const res = await fetch(`/api/intraday/macro-volatility?days=${encodeURIComponent(days)}`);
  if (!res.ok) throw new Error("Failed to load 30-day macro volatility history");
  return (await res.json()) as MacroVolatilityResponse;
}

export async function fetchIntradayWorkspace(): Promise<IntradayWorkspacePayload> {
  const res = await fetch("/api/intraday/state");
  if (!res.ok) throw new Error("Failed to load intraday workspace from server");
  return (await res.json()) as IntradayWorkspacePayload;
}

export async function saveIntradayWorkspace(
  state: IntradayEdgeState,
): Promise<IntradayWorkspacePayload> {
  const res = await fetch("/api/intraday/state", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(state),
  });
  if (!res.ok) throw new Error("Failed to persist intraday workspace");
  return (await res.json()) as IntradayWorkspacePayload;
}

export async function loadIntradayDemoWorkspace(
  mode: "active_banking" | "no_trade" | "fresh",
  journalEntries: JournalEntry[] = [],
  archivedDays: Array<{ date: string; symbols: string[] }> = [],
): Promise<IntradayWorkspacePayload> {
  const res = await fetch("/api/intraday/demo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, journalEntries, archivedDays }),
  });
  if (!res.ok) throw new Error("Failed to load demo scenario from server");
  return (await res.json()) as IntradayWorkspacePayload;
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
  benchmarks: {
    // Null means no session-correct baseline; render "—", never "+0.00%".
    nifty50: { symbol: string; name: string; last: number; changePct: number | null };
    sensex: { symbol: string; name: string; last: number; changePct: number | null };
  };
  items: IndianScreenerItem[];
}

export async function fetchIndianHeatmap(): Promise<IndianMarketHeatmapResponse> {
  const res = await fetch("/api/market/indian-heatmap");
  if (!res.ok) throw new Error("Failed to load Indian NSE/BSE sector heatmap");
  return (await res.json()) as IndianMarketHeatmapResponse;
}

export async function syncIntradayHeatmap(): Promise<{
  workspace: IntradayWorkspacePayload;
  heatmap: IndianMarketHeatmapResponse;
}> {
  const res = await fetch("/api/intraday/sync-heatmap", { method: "POST" });
  if (!res.ok) throw new Error("Failed to sync NSE sector heatmap");
  return (await res.json()) as {
    workspace: IntradayWorkspacePayload;
    heatmap: IndianMarketHeatmapResponse;
  };
}

export async function fetchIntradayBreadth(): Promise<IntradayMarketBreadthSnapshot> {
  const res = await fetch("/api/intraday/breadth");
  if (!res.ok) throw new Error("Failed to load Nifty 500 market breadth");
  return (await res.json()) as IntradayMarketBreadthSnapshot;
}

export async function fetchIndianScreener(): Promise<IndianScreenerResponse> {
  const res = await fetch("/api/market/indian-screener");
  if (!res.ok) throw new Error("Failed to load Indian NSE screener");
  return (await res.json()) as IndianScreenerResponse;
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
  const res = await fetch("/api/intraday/candidates/from-symbol", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error("Failed to import NSE/BSE stock into funnel");
  return (await res.json()) as {
    workspace: IntradayWorkspacePayload;
    candidate: StockCandidate;
    alreadyExists: boolean;
  };
}

export async function refreshIndianCandidate(id: string): Promise<{
  workspace: IntradayWorkspacePayload;
  candidate: StockCandidate;
}> {
  const res = await fetch(`/api/intraday/candidates/${encodeURIComponent(id)}/refresh`, {
    method: "POST",
  });
  if (!res.ok) throw new Error("Failed to refresh candidate intraday metrics");
  return (await res.json()) as {
    workspace: IntradayWorkspacePayload;
    candidate: StockCandidate;
  };
}

/** Bulk refresh (spec 0006 AC-11): empty id list refreshes every candidate. */
export async function refreshIndianCandidates(candidateIds?: string[]): Promise<{
  workspace: IntradayWorkspacePayload;
  errors: Record<string, string>;
}> {
  const res = await fetch(`/api/intraday/candidates/refresh`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ candidateIds: candidateIds ?? [] }),
  });
  if (!res.ok) throw new Error("Failed to refresh candidate intraday metrics");
  return (await res.json()) as {
    workspace: IntradayWorkspacePayload;
    errors: Record<string, string>;
  };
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

async function postIntradayOrder<T>(path: string, body: Record<string, string>): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const payload = (await res.json().catch(() => null)) as { detail?: string } | null;
  if (!res.ok) {
    throw new Error(payload?.detail ?? `Intraday order request failed (${res.status})`);
  }
  return payload as T;
}

export async function proposeIntradayOrder(candidateId: string): Promise<IntradayOrderProposal> {
  return postIntradayOrder<IntradayOrderProposal>("/api/intraday/orders/propose", { candidateId });
}

export async function confirmIntradayOrder(token: string): Promise<{
  orderId: string;
  status: string;
  workspace: IntradayWorkspacePayload;
}> {
  return postIntradayOrder("/api/intraday/orders/confirm", { token });
}

export async function cancelIntradayOrder(candidateId: string): Promise<IntradayWorkspacePayload> {
  return postIntradayOrder<IntradayWorkspacePayload>("/api/intraday/orders/cancel", { candidateId });
}

export function loadLocalIntradayState(): IntradayEdgeState | null {
  try {
    const raw = window.localStorage.getItem(INTRADAY_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as IntradayEdgeState;
    if (!parsed?.tradingDay || !Array.isArray(parsed.candidates)) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveLocalIntradayState(state: IntradayEdgeState): void {
  try {
    window.localStorage.setItem(INTRADAY_STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Ignore storage quota issues.
  }
}
