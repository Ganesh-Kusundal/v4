/**
 * Facade over the one generated client (W4E T1/T2). Every method here maps
 * to a path in `interfaces/contracts/schema.json`; methods whose
 * Node routes were dropped (D1) are gone, together with the orphaned calls
 * for dropped routes. Wire types are the generated `components` schemas;
 * the `*View` shapes below only rename server fields for existing screens
 * (the run-result payload is an untyped object in the schema, so its
 * consumed fields are documented here — see lint-ui.config.json).
 */
import type { components } from "../../shared/generated/api";
import {
  ApiError,
  AUTH_REQUIRED_MESSAGE,
  deleteJson,
  downloadBlob,
  getJson,
  isAuthRequiredError,
  patchJson,
  postJson,
  postSse,
  putJson,
  qs,
  METADATA_TIMEOUT_MS,
  type Schemas,
} from "./client";
import { getStreamClient } from "./stream";
import {
  epochSecondsToIsoDate,
  isoDateToEpochSeconds,
  type OptionsContractRow,
  type OptionsPayoffRequest,
  type OptionsPayoffResponse,
  type OptionsStrategyCompareRequest,
  type OptionsStrategyCompareResponse,
  type VolatilitySurfaceRequest,
  type VolatilitySurfaceResponse,
} from "./options";
import type { SurfaceDiagnosticsRequest, SurfaceDiagnosticsResponse } from "./surfaceDiagnostics";
import type { ApiPath } from "./client";
import type { BrainCycle, BrainJob, BrainJobKind, BrainMenu, BrainRun, BrainRunSummary, BrainTried } from "./brain";

export { ApiError, AUTH_REQUIRED_MESSAGE, isAuthRequiredError };

type S = Schemas;

export type InstrumentMatch = S["SearchResultItem"];
export type StockFacts = S["LakeIntradayScreenerRow"];

/* ------------------------------------------------------------------ views */

export interface SessionItem {
  session_id: string;
  title?: string;
  status?: string;
  created_at?: string;
  updated_at?: string;
  last_attempt_id?: string;
}

export interface MessageItem {
  message_id: string;
  session_id: string;
  role: string;
  content: string;
  created_at: string;
  linked_attempt_id?: string;
  metadata?: Record<string, unknown>;
  tool_trail?: ToolTrailItem[];
}

export interface LLMProviderOption {
  backend?: string;
  automatic_model_list?: boolean;
  model_options?: string[];
  name: string;
  label: string;
  api_key_env?: string | null;
  base_url_env: string;
  default_model: string;
  default_base_url: string;
  base_url_options?: string[];
  api_key_required: boolean;
  auth_type?: string;
  login_command?: string | null;
  reasoning_efforts?: string[];
}

export interface LLMSettings {
  provider: string;
  model_name: string;
  base_url: string;
  api_key_env?: string | null;
  api_key_configured: boolean;
  api_key_hint?: string | null;
  api_key_required: boolean;
  temperature: number;
  timeout_seconds: number;
  max_retries: number;
  reasoning_effort: string;
  sse_timeout_seconds: number;
  env_path: string;
  providers: LLMProviderOption[];
}

export interface UpdateLLMSettingsRequest {
  provider: string;
  model_name: string;
  base_url: string;
  api_key?: string;
  clear_api_key?: boolean;
  temperature?: number;
  timeout_seconds?: number;
  max_retries?: number;
  reasoning_effort?: string;
  sse_timeout_seconds?: number;
  env_path?: string;
  api_key_env?: string | null;
  models?: Array<Record<string, unknown>>;
}

export interface ListLLMModelsRequest {
  provider: string;
  base_url?: string;
  api_key?: string;
  refresh?: boolean;
  free_only?: boolean;
}

export interface TestLLMModelRequest {
  provider: string;
  model_name: string;
  base_url?: string;
  api_key?: string;
}

export interface LLMModelTestResponse {
  status: "ok" | "error";
  provider: string;
  model: string;
  latency_ms: number;
  response_preview?: string;
  input_tokens?: number;
  output_tokens?: number;
  error?: string;
}

export interface LLMModelDetail {
  id: string;
  name: string;
  description?: string;
  context_length?: number;
  is_free: boolean;
  supports_reasoning: boolean;
  input_modalities: string[];
  output_modalities: string[];
  pricing_prompt?: string;
  pricing_completion?: string;
}

export interface LLMModelsResponse {
  provider: string;
  models: string[];
  free_models?: string[];
  source: "provider" | "default";
  warning_code?: string | null;
  effort_levels?: Record<string, string[]> | null;
  model_labels?: Record<string, string> | null;
  default_effort_levels?: Record<string, string> | null;
  model_details?: Record<string, LLMModelDetail> | null;
}

/** Generated run-list item (`ResearchRunListItem`). */
export type RunListItem = S["ResearchRunListItem"] & {
  prompt?: string;
  codes?: string[];
  start_date?: string;
  end_date?: string;
};

export interface ToolTrailItem {
  tool: string;
  status: "running" | "ok" | "error";
  arguments?: Record<string, string>;
  elapsed_ms?: number;
  preview?: string;
  call_id?: string;
  timestamp?: number;
}

/* Run result payloads are untyped objects in the schema (the W3A driver
 * payload); these view types name only the fields screens consume. */

export interface PriceBar {
  time: string;
  timestamp?: string;
  code?: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface TradeMarker {
  time: string;
  timestamp?: string;
  code?: string;
  side: "BUY" | "SELL";
  price: number;
  qty?: number;
  reason?: string;
  text?: string;
  /** Protective levels the order carried; null when it had none. */
  stop?: number | null;
  target?: number | null;
  /** A research run's fill the engine refused; it never opened or closed anything. */
  rejected?: boolean;
}

/** One closed position, straight from the server. Net-of-fees P&L (`net_pnl` / `costs`) sits alongside `gross_pnl`; times are epoch seconds. */
export interface RoundTrip {
  instrument: string;
  entry_time: number;
  exit_time: number;
  side: "LONG" | "SHORT";
  qty: number;
  entry_price: number;
  exit_price: number;
  gross_pnl: number;
  costs?: number;
  net_pnl?: number;
  return_pct: number;
  holding_minutes: number;
  exit_reason: string | null;
}

/** A strategy a research run accepts (`GET /api/analytics/strategies` `backtestable`). */
export interface BacktestStrategy {
  id: string;
  params: { name: string; type: string; default: number }[];
}

/** One `GET /api/analytics/indicators` entry; `overlay` ones draw on the price pane. */
export interface IndicatorCatalogueEntry {
  id: string;
  name: string;
  category: string;
  placement: "overlay" | "pane";
  params: { name: string; type: string; default: number | boolean | string }[];
  plots: { key: string; kind: "line" | "histogram" | "column"; title: string }[];
  levels: { value: number }[];
}

export interface IndicatorPoint {
  time: string;
  value: number;
}

export interface EquityPoint {
  time: string;
  equity: string | number;
  drawdown: string | number;
}

export interface CalendarPeriod {
  period: string;
  pnl: number;
}

export interface CalendarSummary {
  best_year: CalendarPeriod | null;
  best_month: CalendarPeriod | null;
  worst_month: CalendarPeriod | null;
}

export interface BacktestMetrics {
  final_value: number;
  total_return: number;
  annual_return: number;
  max_drawdown: number;
  sharpe: number;
  win_rate: number;
  trade_count: number;
  // At runtime the server sends null for a metric it cannot define (no trades, no loss, intraday
  // CAGR) and ISO date strings/null for period_start/period_end. The index stays `number` because
  // Compare/runCards/StrategyResearchDashboard type their metrics as Record<string, number>; read
  // report fields through BacktestSummaryMetrics / formatMetricVal, which accept string and null.
  [key: string]: number;
}

export interface RunPreview {
  run_id?: string;
  mode?: string;
  fill_model?: string;
  metrics: BacktestMetrics | null;
  equity_curve: EquityPoint[];
  report_worthy: boolean;
}

export interface MonteCarloEquityPaths {
  steps: number[];
  initial_capital: number;
  actual: number[];
  band_p5: number[];
  band_p25: number[];
  band_p50: number[];
  band_p75: number[];
  band_p95: number[];
  samples: number[][];
}

export interface ValidationData {
  monte_carlo?:
    | {
        actual_sharpe: number;
        actual_max_dd: number;
        p_value_sharpe: number;
        p_value_max_dd: number;
        simulated_sharpe_mean: number;
        simulated_sharpe_std: number;
        simulated_sharpe_p5: number;
        simulated_sharpe_p95: number;
        n_simulations: number;
        n_trades: number;
        sharpe_samples?: number[];
        equity_paths?: MonteCarloEquityPaths;
      }
    | { error: string };
  bootstrap?: {
    observed_sharpe: number;
    ci_lower: number;
    ci_upper: number;
    median_sharpe: number;
    prob_positive: number;
    confidence: number;
    n_bootstrap: number;
    sharpe_samples?: number[];
    error?: string;
  };
  walk_forward?: {
    n_windows: number;
    windows: Array<{
      window: number;
      start: string;
      end: string;
      return: number;
      sharpe: number;
      max_dd: number;
      trades: number;
      win_rate: number;
    }>;
    profitable_windows: number;
    consistency_rate: number;
    return_mean: number;
    return_std: number;
    sharpe_mean: number;
    sharpe_std: number;
    error?: string;
  };
}

export interface RiskDrawdownPeriod {
  // Strings from the portfolio X-ray; epoch seconds from a backtest's equity curve.
  peak: string | number | null;
  trough: string | number | null;
  recovery: string | number | null;
  depth: number;
  duration_bars: number;
}

export type RiskDrawdownEpisodes = {
  basis: "constant_weight_model" | "equity_curve";
  duration_unit: "bars";
  recovery_rtol: number;
  limit?: number;
} & (
  | { available: true; reason: null; total: number; items: RiskDrawdownPeriod[]; current: RiskDrawdownPeriod | null }
  | { available: false; reason: "missing_return_observations" | "empty_path" | "non_finite_wealth" | "non_positive_wealth"; total: null; items: []; current: null }
);

export interface RiskXRayPayload {
  inputs?: {
    symbols?: string[];
    weights?: Record<string, number>;
    aligned_days?: number;
    return_observations?: number;
    first_date?: string;
    last_date?: string;
  };
  concentration?: { hhi?: number; effective_n?: number; top_weight?: number };
  volatility?: { annualized_vol?: number };
  drawdown?: { max_drawdown?: number; episodes?: RiskDrawdownEpisodes };
  tail_risk?: Record<string, unknown>;
  diversification?: Record<string, unknown>;
  correlation?: Record<string, unknown>;
  skipped?: string[];
  warnings?: string[];
}

export interface RebalanceNotesPayload {
  rebalances?: Array<{
    date: string;
    turnover: number;
    entries?: Array<{ code: string; to: number }>;
    exits?: Array<{ code: string; from: number }>;
    top_moves?: Array<{ code: string; from: number; to: number; delta: number }>;
  }>;
  summary?: {
    target_change_count: number;
    rebalance_count?: number;
    turnover_total: number;
    turnover_mean: number;
    turnover_max: number;
    largest_rebalance_date?: string | null;
    rebalance_executed_bars?: number;
    rebalance_executed_fills?: number;
    rebalance_realized_turnover?: number;
  };
}

export interface RunCardArtifact {
  path: string;
  size_bytes: number;
  sha256: string;
}

export interface RunCardToolTrace {
  tool: "backtest" | "load_data" | "generate_signals";
  started_at: string;
  ended_at: string;
  status: "ok" | "error" | "cancelled";
  args_hash: string;
  result_hash: string;
}

export interface RunCardCitation {
  metric: string;
  artifact_id: string;
  column: string;
  row: number;
  sha256: string;
}

export interface RunCard {
  schema_version?: string;
  generated_at?: string;
  run_dir?: string;
  backtest?: Record<string, unknown>;
  reproducibility?: Record<string, unknown>;
  data_sources?: string[];
  metrics?: Record<string, unknown>;
  structured_metrics?: Record<string, unknown>;
  validation?: unknown;
  warnings?: string[];
  artifacts?: RunCardArtifact[];
  tool_traces?: RunCardToolTrace[];
  citations?: RunCardCitation[];
  [key: string]: unknown;
}

export interface ArtifactInfo {
  name: string;
  path: string;
  type: string;
  size: number;
  exists: boolean;
}

export interface LlmUsageCall {
  iter: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cache_read_tokens?: number;
  cache_creation_tokens?: number;
}

export interface LlmUsage {
  provider: string;
  model: string;
  totals: {
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    calls: number;
    cache_read_tokens?: number;
    cache_creation_tokens?: number;
  };
  per_iteration: LlmUsageCall[];
  updated_at: string;
}

/** View over `ResearchRunResponse`: driver-result fields lifted verbatim. */
export interface RunData {
  status: string;
  run_id: string;
  mode?: string;
  fill_model?: string;
  prompt?: string;
  elapsed_seconds?: number;
  run_directory?: string;
  run_stage?: string;
  run_context?: Record<string, unknown>;
  spec_hash?: string;
  created_at?: string;
  finished_at?: string | null;
  error?: { code?: string; message?: string } | null;
  report_worthy?: boolean;
  metrics?: BacktestMetrics;
  result?: Record<string, unknown> | null;
  artifacts?: ArtifactInfo[];
  run_card?: RunCard;
  llm_usage?: LlmUsage | null;
  risk_xray?: RiskXRayPayload;
  rebalance_notes?: RebalanceNotesPayload;
  validation?: ValidationData;
  has_factor_artifacts?: boolean;
  chart_symbols?: string[];
  price_series?: Record<string, PriceBar[]>;
  indicator_series?: Record<string, Record<string, IndicatorPoint[]>>;
  trade_markers?: TradeMarker[];
  equity_curve?: EquityPoint[];
  benchmark_curve?: EquityPoint[];
  round_trips?: RoundTrip[];
  /** Equity-curve drawdown episodes (times are epoch seconds); not part of `risk_xray`. */
  drawdown_episodes?: RiskDrawdownEpisodes;
  /** IST calendar-boundary best year, best month, and worst month P&L summary. */
  calendar_summary?: CalendarSummary;
  /** Backtest result's `source` (e.g. "datalake"), in-window bar count and square-off flag. */
  source?: string;
  bars_used?: number;
  square_off_applied?: boolean;
  trade_log?: Array<Record<string, string>>;
  artifacts_equity_csv?: Array<Record<string, string>>;
  artifacts_metrics_csv?: Array<Record<string, string>>;
  artifacts_trades_csv?: Array<Record<string, string>>;
  artifacts_positions_csv?: Array<Record<string, string>>;
  artifacts_target_positions_csv?: Array<Record<string, string>>;
  run_logs?: Array<{ source?: string; line_number?: number; message?: string }>;
}

export interface RunDetailParams {
  chart_payload?: "summary";
  chart_symbol?: string;
}

export interface CorrelationResponse {
  labels: string[];
  matrix: (number | null)[][];
}

export interface CorrelationRegimeResponse {
  labels: string[];
  dates: string[];
  density: (number | null)[];
  smoothed: (number | null)[];
  fused: number[];
  episodes: Array<{ start: string; end: string | null }>;
  params: {
    days: number;
    corr_window: number;
    edge_threshold: number;
    smooth_window: number;
    enter_threshold: number;
    exit_threshold: number;
  };
}

export interface CorrelationAnalysisResponse {
  correlation: CorrelationResponse | null;
  regime: CorrelationRegimeResponse | null;
  errors: { correlation?: string; regime?: string };
  coverage: Record<string, unknown> & {
    requested: string[];
    missing: string[];
    observations: number;
    first_date: string | null;
    last_date: string | null;
    diagnostics: Record<
      string,
      {
        symbol: string;
        market: string;
        source: string | null;
        attempts: Array<{ source: string; reason: "source_unavailable" | "fetch_failed" | "no_data" }>;
      }
    >;
  };
}

/* --------------------------------------------------------------- portfolio */

export interface PortfolioPosition {
  instrument?: string | null;
  position_kind?: "holding" | "position";
  broker: string;
  symbol: string;
  name: string;
  asset_type?: string;
  market: string;
  currency: string;
  quantity: number;
  cost_price?: number | null;
  market_price?: number | null;
  market_value?: number | null;
  unrealized_pnl?: number | null;
  pnl_pct?: number | null;
  market_value_usd: number | null;
  market_value_cny: number | null;
  priced: boolean;
  updated_at: string;
}

export interface PortfolioAccount {
  broker: string;
  status: "ok" | "error";
  last_success_at?: string | null;
  total_inr?: number | null;
  broker_account?: { balance: number | null; equity: number | null; margin: number | null } | null;
  currency?: string | null;
  error?: string;
}

export interface PortfolioSnapshot {
  snapshot_id: string;
  /** Session mode ("paper", "live", …); null when the backend did not say. */
  mode?: string | null;
  created_at: string;
  complete: boolean;
  display_currency?: string;
  totals: { usd: number | null; cny: number | null; inr: number | null; display?: number | null };
  accounts: PortfolioAccount[];
  positions: PortfolioPosition[];
  warnings: string[];
}

export interface PortfolioConnectorCompatibility {
  level: "native" | "contract_tested" | "experimental";
  contract_version: number;
  asset_scope: string;
  note: string;
}

/* ---------------------------------------------------------- market overview */

export type MarketOverviewRange = "1M" | "3M" | "6M" | "1Y";
export type MarketScope = "IN" | "GLOBAL";

export interface YahooQuoteSummary {
  symbol: string;
  name: string;
  market: string;
  unit: string;
  last: number;
  change_1d_pct: number | null;
  change_period_pct: number;
  ann_vol_pct: number;
  as_of: string;
  source: string;
  sparkline: Array<{ time: string; close: number }>;
}

export interface MarketIndexSummary {
  symbol: string;
  name: string;
  category: string;
  unit?: string;
  color: string;
  last: number;
  prev_close: number;
  change_1d_pct: number;
  change_period_pct: number;
  high: number;
  low: number;
  ann_vol_pct: number;
  source: string;
  sparkline: Array<{ time: string; close: number }>;
}

export interface SectorPerformanceItem {
  symbol: string;
  name: string;
  last: number;
  return_period_pct: number;
  return_5d_pct: number;
  ann_vol_pct: number;
  source?: string;
}

export interface MarketOverviewResponse {
  as_of: string;
  range: MarketOverviewRange;
  market?: MarketScope;
  currency?: "INR" | "USD";
  indices: MarketIndexSummary[];
  performance_series: {
    dates: string[];
    series: Record<string, { return_pct: number[]; rebased_100: number[]; close: number[] }>;
  };
  sectors: SectorPerformanceItem[];
  volatility_series: {
    dates: string[];
    primary_label?: string;
    secondary_label?: string;
    nifty_vol_20d: Array<number | null>;
    banknifty_vol_20d: Array<number | null>;
    median_vol: number | null;
  };
  breadth: {
    advancers: number;
    decliners: number;
    total: number;
    avg_vol_pct: number | null;
    vix_level: number | null;
    regime: "Risk-On" | "Balanced" | "Defensive" | null;
    top_performer: { symbol: string; name: string; return_pct: number };
    laggard: { symbol: string; name: string; return_pct: number };
  };
  [key: string]: unknown;
}

export type SentimentLabel = "bullish" | "neutral" | "bearish";
export type AggregateSentimentLabel =
  | "Bullish"
  | "Constructive"
  | "Neutral"
  | "Cautious"
  | "Bearish";
export type NewsTopic = "all" | "equities" | "macro" | "crypto" | "commodities";
export type NewsRegion = "all" | "india" | "global";

export interface MarketNewsItem {
  id: string;
  title: string;
  publisher: string;
  url: string;
  published_at: string | null;
  related_tickers: string[];
  sentiment: SentimentLabel;
  sentiment_score: number;
  topic: Exclude<NewsTopic, "all">;
}

export interface GlobalMarketNewsItem extends MarketNewsItem {
  region: "india" | "global";
}

export interface MarketSentimentResponse {
  as_of: string;
  provider: string;
  topic: NewsTopic;
  filter_symbol: string | null;
  summary: {
    score: number;
    label: AggregateSentimentLabel;
    bullish_count: number;
    neutral_count: number;
    bearish_count: number;
    bullish_pct: number;
    neutral_pct: number;
    bearish_pct: number;
  };
  headlines: MarketNewsItem[];
  note?: string;
}

export interface GlobalMarketNewsResponse {
  as_of: string;
  region: NewsRegion;
  topic: NewsTopic;
  providers: string[];
  summary: MarketSentimentResponse["summary"];
  india_count: number;
  global_count: number;
  headlines: GlobalMarketNewsItem[];
}

/* ------------------------------------------------------------- research */

export interface ResearchArtifactRevision {
  revision_id: string;
  artifact_id: string;
  revision_number: number;
  previous_revision_id: string | null;
  subject: string;
  universe: string;
  content: string;
  content_hash: string;
  provenance_hash: string;
  identity_hash: string;
  data_as_of: string;
  created_at: string;
  evidence: Array<Record<string, unknown>>;
  evidence_missing: boolean;
  verification_status: string;
  completeness: string;
  hypothesis_id: string | null;
  goal_id: string | null;
  session_id: string | null;
  run_id: string | null;
  schema_version?: string;
  [key: string]: unknown;
}
export interface ResearchArtifactComparison {
  artifact_id: string;
  from: {
    revision_id: string;
    revision_number: number;
    created_at: string;
    content_hash: string;
  };
  to: {
    revision_id: string;
    revision_number: number;
    created_at: string;
    content_hash: string;
  };
  content: {
    changed: boolean;
    from_hash: string;
    to_hash: string;
    from_line_count: number;
    to_line_count: number;
    from_newline_style: string;
    to_newline_style: string;
    diff: string[];
    truncated: boolean;
  };
  evidence: {
    added: Array<Record<string, unknown>>;
    removed: Array<Record<string, unknown>>;
    unchanged_count: number;
    order_changed: boolean;
    changed: boolean;
  };
  metadata: Record<string, { from: unknown; to: unknown }>;
}
export type ResearchArtifactExport = S["ArtifactExportResponse"];
export type SaveResearchArtifactRequest = S["ResearchArtifactCreate"];

export interface ResearchArtifactSaveResult {
  revision: ResearchArtifactRevision;
  created: boolean;
}

/* ------------------------------------------------------------------ desk */

export interface ChatOrderProposal {
  proposal_id: string;
  confirmation_token: string;
  expires_at: string;
  instrument: string;
  side: "BUY" | "SELL";
  quantity: number;
  order_type: "MARKET" | "LIMIT" | "SL" | "SL-M";
  product: "MIS" | "CNC" | "NRML";
  price: number | null;
  trigger_price: number | null;
  status: string;
  note: string;
}

/* ----------------------------------------------------------------- safety */

export type SafetyStatus = {
  kill_switch_active: boolean | null;
  kill_switch_reason: string | null;
  live_orders_armed: boolean | null;
  orders_allowed: boolean | null;
  orders_allowed_reason: string | null;
  action?: string;
  cancel_failures?: unknown;
};

/* ----------------------------------------------------------- runtime health */

export interface LiveBrokerHealth {
  name: string;
  available: boolean;
  error: string | null;
  health?: Record<string, unknown>;
  budget?: Record<string, unknown>;
  capabilities?: unknown;
}

export interface LiveStatus {
  status: string;
  ready: boolean;
  brokers: LiveBrokerHealth[];
  feed?: Record<string, unknown>;
}

/* --------------------------------------------------------------- backtest */

export interface BacktestCurvePoint {
  date: string;
  close: number;
  strategy_equity: number;
  benchmark_equity: number;
  strategy_return_pct: number;
  benchmark_return_pct: number;
  strategy_drawdown_pct: number;
  benchmark_drawdown_pct: number;
  rolling_sharpe: number | null;
  position: number;
}

export interface BacktestMonthlyReturn {
  month: string;
  strategy_return_pct: number;
  benchmark_return_pct: number;
}

/* ---------------------------------------------------------------- helpers */

/** One chart bar: `time` in UTC seconds, as the chart components read it. */
export interface ChartBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

function numOrNull(raw: unknown): number | null {
  if (raw === null || raw === undefined || raw === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

function str(raw: unknown, fallback = ""): string {
  return typeof raw === "string" ? raw : fallback;
}

function llmSettingsView(out: S["LlmSettingsOut"]): LLMSettings {
  const keys = out.keys ?? {};
  const firstKey = Object.values(keys)[0];
  return {
    provider: out.provider,
    model_name: out.model ?? "",
    base_url: "",
    api_key_env: null,
    api_key_configured: firstKey?.configured ?? false,
    api_key_hint: firstKey?.hint ?? null,
    api_key_required: false,
    temperature: 0,
    timeout_seconds: 0,
    max_retries: 0,
    reasoning_effort: "",
    sse_timeout_seconds: 0,
    env_path: "",
    providers: (out.providers ?? []).map((name) => ({
      name,
      label: name,
      base_url_env: "BASE_URL",
      default_model: "",
      default_base_url: "",
      api_key_required: false,
    })),
  };
}

function toRunData(wire: S["ResearchRunResponse"]): RunData {
  const result = (wire.result ?? null) as Record<string, unknown> | null;
  const metrics = (result?.metrics as BacktestMetrics | undefined) ?? undefined;
  const toCurve = (raw: unknown): EquityPoint[] =>
    (Array.isArray(raw) ? (raw as Array<Record<string, unknown>>) : []).map((point) => ({
      time: (() => { const v = point.time ?? point.timestamp ?? point.date; return typeof v === "string" ? v : String(v ?? ""); })(),
      equity: (point.equity ?? point.value) as string | number,
      drawdown: (point.drawdown ?? "") as string | number,
    }));
  const equity_curve = toCurve(result?.equity_curve);
  const trades = Array.isArray(result?.trades) ? (result?.trades as Array<Record<string, unknown>>) : [];
  return {
    status: wire.status,
    run_id: wire.run_id,
    mode: wire.mode,
    fill_model: wire.fill_model ?? (result?.fill_model as string | undefined),
    spec_hash: wire.spec_hash,
    created_at: wire.created_at,
    finished_at: wire.finished_at,
    error: wire.error as RunData["error"],
    report_worthy: wire.report_worthy,
    result,
    metrics,
    equity_curve,
    benchmark_curve: Array.isArray(result?.benchmark_curve) ? toCurve(result?.benchmark_curve) : undefined,
    drawdown_episodes: result?.drawdown_episodes as RiskDrawdownEpisodes | undefined,
    calendar_summary: result?.calendar_summary as CalendarSummary | undefined,
    round_trips: Array.isArray(result?.round_trips) ? (result?.round_trips as RoundTrip[]) : undefined,
    source: result?.source as string | undefined,
    bars_used: result?.bars_used as number | undefined,
    square_off_applied: result?.square_off_applied as boolean | undefined,
    trade_markers: trades.map((t) => ({
      // The run result stamps fills in epoch seconds (a number); str() would turn that into "".
      time: t.time == null ? "" : String(t.time),
      code: str(t.code),
      side: (str(t.side, "BUY") === "SELL" ? "SELL" : "BUY") as TradeMarker["side"],
      price: Number(t.price ?? 0),
      qty: t.qty === undefined ? undefined : Number(t.qty),
      reason: str(t.reason),
      stop: t.stop === undefined ? undefined : (t.stop as number | null),
      target: t.target === undefined ? undefined : (t.target as number | null),
      rejected: t.rejected === undefined ? undefined : t.rejected === true,
    })),
    artifacts_positions_csv: Array.isArray(result?.positions)
      ? (result?.positions as Array<Record<string, string>>)
      : undefined,
    llm_usage:
      result && "llm_usage" in result
        ? (result.llm_usage as LlmUsage | null)
        : ((wire as unknown as Record<string, unknown>).llm_usage as LlmUsage | null | undefined),
    validation: result?.validation as ValidationData | undefined,
    risk_xray: result?.risk_xray as RiskXRayPayload | undefined,
    rebalance_notes: result?.rebalance_notes as RebalanceNotesPayload | undefined,
    run_card: result?.run_card as RunCard | undefined,
    price_series: result?.price_series as Record<string, PriceBar[]> | undefined,
    indicator_series: result?.indicator_series as Record<string, Record<string, IndicatorPoint[]>> | undefined,
    artifacts_equity_csv: result?.artifacts_equity_csv as Array<Record<string, string>> | undefined,
    artifacts_trades_csv: result?.artifacts_trades_csv as Array<Record<string, string>> | undefined,
    artifacts_metrics_csv: result?.artifacts_metrics_csv as Array<Record<string, string>> | undefined,
    artifacts_target_positions_csv: result?.artifacts_target_positions_csv as Array<Record<string, string>> | undefined,
    trade_log: result?.trade_log as Array<Record<string, string>> | undefined,
    run_logs: result?.run_logs as RunData["run_logs"],
  };
}

/* ------------------------------------------------------------------- api */

export const api = {
  /* workspace documents: null when nothing was saved under the id */
  getSavedWorkspace: (layoutId: string, signal?: AbortSignal) =>
    getJson<{ data: unknown; revision: number } | null>(`/api/charts/workspace/${encodeURIComponent(layoutId)}`, {
      signal,
    }).catch((error: unknown) => {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }),
  putSavedWorkspace: (layoutId: string, body: { data: unknown; revision: number | null; force: boolean }) =>
    putJson<S["WorkspacePutResponse"]>(
      `/api/charts/workspace/${encodeURIComponent(layoutId)}`,
      { data: body.data, revision: body.revision, force: body.force },
      // The last save often goes out as the page closes. Browsers refuse a keepalive body over 64 KB.
      { keepalive: new TextEncoder().encode(JSON.stringify(body)).length < 60_000 },
    ),
  searchInstruments: (q: string, signal?: AbortSignal) =>
    getJson<InstrumentMatch[]>(`/api/market/instruments${qs({ q })}`, { signal }),

  getUniverse: (name: string, signal?: AbortSignal) =>
    getJson<InstrumentMatch[]>(`/api/market/universe/${encodeURIComponent(name)}`, { signal }),

  getStockFacts: async (
    body: { symbols?: string[]; order_by?: "rank" | "pace"; limit?: number },
    signal?: AbortSignal,
  ): Promise<StockFacts[]> => {
    try {
      const response = await postJson<S["LakeIntradayScreenerResponse"]>(
        "/api/lake/intraday-screener",
        { symbols: body.symbols, order_by: body.order_by ?? "rank", limit: body.limit },
        { signal },
      );
      return response.rows;
    } catch (error) {
      // With named stocks, a 404 means the lake holds none of them. Without, it is a real failure.
      if (body.symbols && error instanceof ApiError && error.status === 404) return [];
      throw error;
    }
  },

  getMarketOverview: (
    range: MarketOverviewRange = "3M",
    market: MarketScope = "IN",
    signal?: AbortSignal,
  ) =>
    getJson<MarketOverviewResponse>(
      `/api/market/overview${qs({ range, market })}`,
      { signal },
    ),

  getYahooQuote: async (symbol: string, market: MarketScope = "GLOBAL", signal?: AbortSignal) => {
    const [exchange, sym] = symbol.includes(":") ? symbol.split(":", 2) : [market === "IN" ? "NSE" : "NASDAQ", symbol];
    const wire = await getJson<S["MarketQuote"]>(
      `/api/market/quotes/${encodeURIComponent(exchange)}:${encodeURIComponent(sym)}`,
      { signal },
    ).catch(() => null);
    const view: YahooQuoteSummary = {
      symbol,
      name: sym,
      market,
      unit: "INR",
      last: wire?.ltp ?? 0,
      change_1d_pct: null,
      change_period_pct: 0,
      ann_vol_pct: 0,
      as_of: wire?.ts ? new Date(wire.ts).toISOString() : "",
      source: "core",
      sparkline: [],
    };
    return view;
  },

  getGlobalMarketNews: async (
    params: { region?: NewsRegion; topic?: NewsTopic; refresh?: boolean } = {},
    signal?: AbortSignal,
  ): Promise<GlobalMarketNewsResponse> => {
    // The route needs instruments; index ids give market-wide headlines and
    // the Yahoo source answers on any session, paper included.
    const india = ["YH:^NSEI", "YH:^BSESN"];
    const global = ["YH:^GSPC", "YH:^IXIC"];
    const ids = params.region === "india" ? india : params.region === "global" ? global : [...india, ...global];
    const wire = await getJson<Record<string, unknown>>(`/api/market/news${qs({ instruments: ids.join(","), page_size: "20" })}`, { signal });
    const rows = (Array.isArray(wire.articles) ? wire.articles : Array.isArray(wire.news) ? wire.news : Array.isArray(wire.items) ? wire.items : []) as Array<Record<string, unknown>>;
    const headlines: GlobalMarketNewsItem[] = rows.map((row, i) => ({
      id: str(row.id ?? row.article_link ?? row.heading, `news-${i}`),
      title: str(row.title ?? row.heading),
      publisher: str(row.publisher ?? row.source),
      url: str(row.url ?? row.article_link),
      published_at:
        (row.published_at as string | null) ??
        (row.published as string | null) ??
        (typeof row.published_time === "number" ? new Date(row.published_time).toISOString() : null),
      related_tickers: Array.isArray(row.related_tickers) ? (row.related_tickers as string[]) : [],
      sentiment: (["bullish", "bearish"].includes(str(row.sentiment)) ? str(row.sentiment) : "neutral") as SentimentLabel,
      sentiment_score: Number(row.sentiment_score ?? 0),
      topic: ((["equities", "macro", "crypto", "commodities"].includes(str(row.topic)) ? str(row.topic) : "macro") as Exclude<NewsTopic, "all">),
      region: (Array.isArray(row.instruments) ? (row.instruments as string[]) : []).some((id) => india.includes(id))
        ? "india"
        : "global",
    }));
    return {
      as_of: str(wire.as_of),
      region: params.region ?? "all",
      topic: params.topic ?? "all",
      providers: Array.isArray(wire.providers) ? (wire.providers as string[]) : [],
      summary: {
        score: 0,
        label: "Neutral",
        bullish_count: 0,
        neutral_count: 0,
        bearish_count: 0,
        bullish_pct: 0,
        neutral_pct: 0,
        bearish_pct: 0,
      },
      india_count: headlines.filter((h) => h.region === "india").length,
      global_count: headlines.filter((h) => h.region === "global").length,
      headlines,
    };
  },

  /** 202 + run id (W4A T5): submit a research run; read it back with getRun. */
  submitRun: (body: S["ResearchPlanRequest"], signal?: AbortSignal) =>
    postJson<S["ResearchRunSubmitResponse"]>("/api/research/runs", body, { signal }),

  /* research artifacts (W4A T8) */
  searchResearchArtifacts: async (params: { query?: string; subject?: string; universe?: string; hypothesis_id?: string; goal_id?: string; session_id?: string; run_id?: string; limit?: number } = {}) => {
    const wire = await getJson<S["ResearchArtifactListResponse"]>(`/api/research/artifacts${qs({ ...params })}`);
    return { count: wire.count, artifacts: wire.artifacts as unknown as ResearchArtifactRevision[] };
  },
  compareResearchArtifactRevisions: async (artifactId: string, fromRevisionId: string, toRevisionId: string) => {
    const wire = await getJson<{ comparison: S["ArtifactComparisonResponse"] }>(`/api/research/artifacts/${encodeURIComponent(artifactId)}/compare${qs({ from_revision_id: fromRevisionId, to_revision_id: toRevisionId })}`);
    return { comparison: wire.comparison as unknown as ResearchArtifactComparison };
  },
  getResearchArtifact: async (artifactId: string) => {
    const wire = await getJson<S["ResearchArtifactOneResponse"]>(`/api/research/artifacts/${encodeURIComponent(artifactId)}`);
    return {
      artifact: wire.artifact as unknown as ResearchArtifactRevision,
      revisions: wire.revisions as unknown as ResearchArtifactRevision[],
    };
  },
  exportResearchArtifact: (artifactId: string, format: "json" | "markdown" = "json") =>
    getJson<S["ArtifactExportResponse"]>(`/api/research/artifacts/${encodeURIComponent(artifactId)}/export${qs({ format })}`),
  exportResearchArtifactComparison: (artifactId: string, fromRevisionId: string, toRevisionId: string, format: "json" | "markdown" = "json") =>
    getJson<S["ArtifactExportResponse"]>(`/api/research/artifacts/${encodeURIComponent(artifactId)}/export${qs({ format, from_revision_id: fromRevisionId, to_revision_id: toRevisionId })}`),
  saveResearchArtifact: async (body: SaveResearchArtifactRequest): Promise<ResearchArtifactSaveResult> => {
    const wire = await postJson<S["ResearchArtifactCreateResponse"]>("/api/research/artifacts", body);
    return { revision: wire.revision as unknown as ResearchArtifactRevision, created: wire.created };
  },

  /* correlation (core lake route) */
  getCorrelationAnalysis: (codes: string, days: number, method: "pearson" | "spearman", includeRegime: boolean, signal?: AbortSignal) =>
    postJson<CorrelationAnalysisResponse>(
      "/api/lake/correlation",
      { codes: codes.split(",").map((c) => c.trim()).filter(Boolean), days, method, include_regime: includeRegime },
      { signal },
    ),

  /* portfolio: server positions/holdings/account only (no totals math) */
  getPortfolio: async (): Promise<{ status: string; snapshot: PortfolioSnapshot | null }> => {
    const wire = await getJson<S["PortfolioResponse"]>("/api/portfolio");
    const accountWire = wire.account;
    const positions: PortfolioPosition[] = wire.positions.map((p) => {
      const [exchange, symbol] = p.instrument.includes(":") ? p.instrument.split(":", 2) : ["NSE", p.instrument];
      const mark = p.mark_price ?? null;
      return {
        instrument: p.instrument,
        position_kind: (p.quantity < 0 ? "position" : "holding") as PortfolioPosition["position_kind"],
        broker: "core",
        symbol,
        name: symbol,
        market: exchange,
        currency: "INR",
        quantity: p.quantity,
        cost_price: p.avg_price,
        market_price: mark,
        market_value: p.market_value ?? null,
        unrealized_pnl: p.unrealized_pnl,
        pnl_pct: null,
        market_value_usd: null,
        market_value_cny: null,
        priced: mark !== null,
        updated_at: p.ts ? new Date(p.ts).toISOString() : "",
      };
    });
    const equity = accountWire?.equity ?? null;
    const snapshot: PortfolioSnapshot = {
      snapshot_id: "core",
      mode: wire.mode ?? null,
      created_at: new Date().toISOString(),
      complete: true,
      display_currency: "INR",
      totals: { usd: null, cny: null, inr: equity, display: equity },
      accounts: [
        {
          broker: "core",
          status: "ok",
          total_inr: equity,
          broker_account: {
            balance: accountWire?.balance ?? null,
            equity,
            margin: accountWire?.margin ?? null,
          },
          currency: "INR",
        },
      ],
      positions,
      warnings: [],
    };
    return { status: "ok", snapshot };
  },
  downloadPortfolioCsv: () => downloadBlob("/api/portfolio/export.csv"),

  /* runs */
  listRuns: async (limit?: number): Promise<RunListItem[]> => {
    const wire = await getJson<S["ResearchRunListItem"][]>(`/api/research/runs${qs({ limit })}`);
    return wire;
  },
  getRun: async (id: string, _params: RunDetailParams = {}): Promise<RunData> =>
    toRunData(await getJson<S["ResearchRunResponse"]>(`/api/research/runs/${encodeURIComponent(id)}`)),
  getRunPreview: async (id: string): Promise<RunPreview> => {
    const wire = await getJson<S["ResearchRunPreviewResponse"]>(`/api/research/runs/${encodeURIComponent(id)}/preview`);
    return {
      run_id: wire.run_id,
      mode: wire.mode,
      fill_model: wire.fill_model,
      metrics: (wire.metrics as BacktestMetrics | null) ?? null,
      equity_curve: (wire.equity_curve ?? []).map((point) => ({
        time: str((point as Record<string, unknown>).time ?? (point as Record<string, unknown>).timestamp),
        equity: ((point as Record<string, unknown>).equity ?? (point as Record<string, unknown>).value ?? "") as string | number,
        drawdown: ((point as Record<string, unknown>).drawdown ?? "") as string | number,
      })),
      report_worthy: wire.report_worthy,
    };
  },

  /* sessions + messages (core agent routes) */
  listSessions: async (): Promise<SessionItem[]> => {
    const wire = await getJson<S["SessionOut"][]>("/api/agent/sessions", { timeoutMs: METADATA_TIMEOUT_MS });
    return wire.map((s) => ({
      session_id: s.id,
      title: s.title,
      created_at: s.created_at,
      updated_at: s.updated_at,
    }));
  },
  createSession: async (title?: string): Promise<SessionItem> => {
    const wire = await postJson<S["SessionCreatedOut"]>("/api/agent/sessions", { title: title || "" });
    return { session_id: wire.session_id, title: title || "" };
  },
  deleteSession: (sid: string) => deleteJson<{ status: string }>(`/api/agent/sessions/${encodeURIComponent(sid)}`),
  renameSession: (sid: string, title: string) =>
    patchJson<{ status: string }>(`/api/agent/sessions/${encodeURIComponent(sid)}`, { title }),
  sendMessage: async (sid: string, content: string): Promise<{ message_id: string; attempt_id: string }> => {
    const client = getStreamClient();
    // shortcut: the core has no turn id, so one is stamped per POST for the page's
    // per-attempt bookkeeping (stop, timeout, usage); replace when events carry one.
    const attemptId = `turn-${Date.now()}`;
    await postSse(`/api/agent/sessions/${encodeURIComponent(sid)}/messages`, { text: content }, (event) => {
      const idNum = Number(event.id);
      client.publishLocal({
        v: 1,
        stream: `agent:${sid}`,
        seq: Number.isFinite(idNum) ? idNum : 0,
        type: `agent.${event.event}`,
        payload: {
          type: `agent.${event.event}`,
          session_id: sid,
          // Keep-alive frames (llm_waiting, tool_heartbeat) carry no id: left
          // undefined so the id dedupe does not swallow every one after the first.
          id: event.id === "" ? undefined : Number.isFinite(idNum) ? idNum : event.id,
          data: { ...event.data, attempt_id: attemptId },
        },
      });
    });
    return { message_id: "", attempt_id: "" };
  },
  cancelSession: (sid: string) => postJson<{ status: string }>(`/api/agent/sessions/${encodeURIComponent(sid)}/cancel`, undefined),
  getSessionMessages: async (sid: string): Promise<MessageItem[]> => {
    const wire = await getJson<S["MessageOut"][]>(`/api/agent/sessions/${encodeURIComponent(sid)}/messages`);
    return wire.map((m) => ({
      message_id: String(m.id),
      session_id: sid,
      role: m.role,
      content: m.content,
      created_at: m.created_at,
    }));
  },
  /** Bare SSE replay URL for the reducer adapter (no ticket, no key). */
  sseUrl: (sid: string, options?: { replay?: "active" }) => {
    void options;
    return `/api/agent/sessions/${encodeURIComponent(sid)}/events`;
  },

  /* LLM settings (core agent routes) */
  getLLMSettings: async () => llmSettingsView(await getJson<S["LlmSettingsOut"]>("/api/agent/settings/llm")),
  updateLLMSettings: async (settings: UpdateLLMSettingsRequest) =>
    llmSettingsView(
      await putJson<S["LlmSettingsOut"]>("/api/agent/settings/llm", {
        provider: settings.provider,
        model: settings.model_name || null,
        api_key: settings.clear_api_key ? "" : settings.api_key || null,
      }),
    ),
  listLLMModels: async (settings?: ListLLMModelsRequest): Promise<LLMModelsResponse> => {
    const wire = await getJson<S["ProviderModelsOut"]>(`/api/agent/settings/llm/models${qs({ provider: settings?.provider, refresh: settings?.refresh ? "1" : undefined })}`);
    return {
      provider: wire.provider,
      free_models: (wire.models ?? []).filter((m) => m.free).map((m) => m.id),
      models: (wire.models ?? []).map((m) => m.id),
      source: "provider",
      model_details: Object.fromEntries(
        (wire.models ?? []).map((m) => [
          m.id,
          {
            id: m.id,
            name: m.name,
            context_length: m.context,
            is_free: m.free ?? false,
            supports_reasoning: m.reasoning ?? false,
            input_modalities: m.input_modalities ?? [],
            output_modalities: [],
            pricing_prompt: m.pricing_prompt ?? undefined,
            pricing_completion: m.pricing_completion ?? undefined,
          } satisfies LLMModelDetail,
        ]),
      ),
    };
  },
  testLLMModel: async (_settings?: TestLLMModelRequest): Promise<LLMModelTestResponse> => {
    const wire = await postJson<S["LlmTestOut"]>("/api/agent/settings/llm/test", {});
    return {
      status: wire.ok ? "ok" : "error",
      provider: "",
      model: "",
      latency_ms: 0,
      error: wire.error ?? undefined,
    };
  },

  /* options (core routes) */
  analyzeOptionsPayoff: (body: OptionsPayoffRequest, signal?: AbortSignal) =>
    postJson<OptionsPayoffResponse>("/api/options/payoff", body, { signal }),
  compareOptionsStrategies: (body: OptionsStrategyCompareRequest, signal?: AbortSignal) =>
    postJson<OptionsStrategyCompareResponse>("/api/options/strategy-compare", body, { signal }),
  computeVolatilitySurface: (body: VolatilitySurfaceRequest, signal?: AbortSignal) =>
    postJson<VolatilitySurfaceResponse>("/api/options/volatility-surface", body, { signal }),
  diagnoseVolatilitySurface: (body: SurfaceDiagnosticsRequest, signal?: AbortSignal) =>
    postJson<SurfaceDiagnosticsResponse>("/api/options/volatility-surface/diagnostics", body, { signal }),

  getOptionsChain: async (ticker: string, expiration?: number, _nearSpotCount?: number, signal?: AbortSignal) => {
    void _nearSpotCount;
    const expiryIso = expiration === undefined ? undefined : epochSecondsToIsoDate(expiration);
    const wire = await getJson<S["OptionChainResponse"]>(
      `/api/market/option-chain/${encodeURIComponent(ticker)}${qs({ expiry: expiryIso ?? undefined })}`,
      { signal },
    );
    // Core chain payload: expiries[] -> pairs[] with call/put instrument ids and
    // optional call_leg / put_leg / call_live / put_live dicts. Copy server
    // values into the table view; nothing is derived here.
    type LegWire = Record<string, unknown>;
    type ExpiryWire = {
      expiry?: string;
      reference_price?: unknown;
      atm_strike?: unknown;
      pairs?: Array<Record<string, unknown>>;
    };
    const expiryEntries = (wire.expiries ?? []) as ExpiryWire[];
    const selected =
      expiryEntries.find((entry) => entry.expiry === expiryIso) ?? expiryEntries[0];
    const toEpoch = (iso: string | undefined) => isoDateToEpochSeconds(iso ?? "") ?? 0;
    const selectedEpoch = toEpoch(selected?.expiry ?? expiryIso ?? undefined);
    const asObject = (raw: unknown): LegWire =>
      raw && typeof raw === "object" ? (raw as LegWire) : {};
    const toRow = (
      pair: Record<string, unknown>,
      side: "call" | "put",
    ): OptionsContractRow => {
      const base = asObject(pair[`${side}_leg`]);
      const live = asObject(pair[`${side}_live`]);
      const merged = { ...base, ...live };
      const greeks = asObject(
        live.greeks && typeof live.greeks === "object" ? live.greeks : base.greeks,
      );
      const instrumentId = pair[side];
      return {
        contract_symbol: str(merged.instrument_id ?? instrumentId),
        strike: Number(pair.strike ?? 0),
        last_price: numOrNull(merged.ltp ?? merged.last_price),
        bid: numOrNull(merged.bid),
        ask: numOrNull(merged.ask),
        volume: numOrNull(merged.volume),
        open_interest: numOrNull(merged.oi ?? merged.open_interest),
        implied_volatility: numOrNull(merged.iv ?? merged.implied_volatility),
        delta: numOrNull(greeks.delta ?? merged.delta),
        in_the_money: merged.in_the_money === true,
        expiration: selectedEpoch,
      };
    };
    const calls: OptionsContractRow[] = [];
    const puts: OptionsContractRow[] = [];
    for (const pair of selected?.pairs ?? []) {
      calls.push(toRow(pair, "call"));
      puts.push(toRow(pair, "put"));
    }
    return {
      ok: true,
      error: undefined as string | undefined,
      market: "IN",
      source: wire.live ? "live" : "core",
      data: {
        ticker,
        underlying_price: numOrNull(selected?.reference_price),
        atm_strike: numOrNull(selected?.atm_strike),
        expiration: selectedEpoch,
        expirations: expiryEntries
          .map((entry) => toEpoch(entry.expiry))
          .filter((epoch) => epoch > 0),
        calls_count: calls.length,
        puts_count: puts.length,
        calls,
        puts,
      },
    };
  },

  /* runtime health (core) */
  getLiveStatus: async (signal?: AbortSignal): Promise<LiveStatus> => {
    const wire = await getJson<S["SystemStatus"]>("/api/system/status", { signal });
    return {
      status: str(wire.status, "unknown"),
      ready: wire.ready === true,
      brokers: Array.isArray(wire.brokers) ? (wire.brokers as LiveBrokerHealth[]) : [],
      feed: (wire.feed as Record<string, unknown> | undefined) ?? {},
    };
  },

  /* safety (W1E T10) */
  getSafety: (signal?: AbortSignal) => getJson<SafetyStatus>("/api/safety", { signal }),
  safetyKillSwitch: (action: "trip" | "reset", reason = "", signal?: AbortSignal) =>
    postJson<SafetyStatus>("/api/safety/kill-switch", { action, reason }, { signal }),
  safetyLiveOrders: (action: "arm" | "disarm", signal?: AbortSignal) =>
    postJson<SafetyStatus>("/api/safety/live-orders", { action }, { signal }),

  /* intraday desk + lake reads. Raw wire rows: lib/intradayEdge.ts maps them
     to its view types and is the only caller. */
  getDeskState: () => getJson<Record<string, unknown>>("/api/desk/state"),
  putDeskState: (body: S["DeskStatePutRequest"]) => putJson<Record<string, unknown>>("/api/desk/state", body),
  importDeskCandidates: (body: S["DeskImportRequest"]) =>
    postJson<Record<string, unknown>>("/api/desk/candidates/import", body),
  refreshDeskCandidates: (body: S["DeskRefreshRequest"]) =>
    postJson<Record<string, unknown>>("/api/desk/candidates/refresh", body),
  saveDeskHeatmap: (body: S["HeatmapSyncRequest"]) => postJson<unknown>("/api/desk/workspace/heatmap", body),
  proposeDeskOrder: (candidateId: string) =>
    postJson<Record<string, unknown>>("/api/desk/propose", { candidate_id: candidateId }),
  confirmDeskProposal: (proposalId: string) =>
    postJson<Record<string, unknown>>(`/api/desk/proposals/${encodeURIComponent(proposalId)}/confirm`, undefined),
  cancelDeskOrder: (orderId: string) =>
    postJson<unknown>(`/api/desk/orders/${encodeURIComponent(orderId)}/cancel`, {
      idempotency_key: crypto.randomUUID(),
    }),
  getSectorHeatmap: () => getJson<Record<string, unknown>>("/api/market/heatmap"),
  getLakeBreadth: (body: S["LakeBreadthRequest"]) =>
    postJson<Record<string, unknown>>("/api/lake/breadth", body),
  runIntradayScreener: (params: { limit?: number; min_price?: number; min_avg_volume?: number } = { limit: 500 }) =>
    postJson<Record<string, unknown>>("/api/lake/intraday-screener", params),
  getBatchQuotes: (instruments: string[], maxAgeSeconds = 4) =>
    postJson<{
      quotes: Record<string, Record<string, unknown>>;
      errors: Record<string, { code?: string; message?: string }>;
      count: number;
      ts: number;
    }>("/api/market/quotes/batch", {
      instruments,
      max_age_seconds: maxAgeSeconds,
    }),

  /* desk confirm (chat proposal -> core desk proposal confirm) */
  confirmOrderProposal: async (proposal: ChatOrderProposal | string) => {
    const proposalId = typeof proposal === "string" ? proposal : proposal.proposal_id;
    const wire = await postJson<S["DeskConfirmResponse"]>(`/api/desk/proposals/${encodeURIComponent(proposalId)}/confirm`, undefined);
    return { order_id: wire.order_id, status: wire.status, proposal_id: proposalId, source: "desk" };
  },

  /* chart history (used by sidecar + candle widget). The one place that
     turns the wire bar ({t ms, o, h, l, c, v}) into the chart's bar. */
  getChartHistory: async (
    exchangeSymbol: string,
    params: { interval?: string; from?: number; to?: number } = {},
    signal?: AbortSignal,
  ): Promise<{ source: string; bars: ChartBar[] }> => {
    const [exchange, symbol] = exchangeSymbol.split(":", 2);
    // The chart speaks UTC seconds, the wire epoch milliseconds.
    const wire = await getJson<S["MarketHistory"]>(
      `/api/market/history/${encodeURIComponent(exchange)}:${encodeURIComponent(symbol ?? "")}${qs({
        timeframe: params.interval,
        from: params.from === undefined ? undefined : params.from * 1000,
        to: params.to === undefined ? undefined : params.to * 1000,
      })}`,
      { signal },
    );
    return {
      source: wire.source,
      bars: (wire.bars as Array<Record<string, number>>).map((bar) => ({
        time: bar.t / 1000, // lint-ok: unit conversion at the wire boundary
        open: bar.o,
        high: bar.h,
        low: bar.l,
        close: bar.c,
        volume: bar.v,
      })),
    };
  },

  /* Backtesting Lab: the strategies a research run accepts, each with its params and server defaults. */
  getBacktestStrategies: async (): Promise<BacktestStrategy[]> => {
    const wire = await getJson<S["StrategiesResponse"]>("/api/analytics/strategies");
    return wire.backtestable as unknown as BacktestStrategy[];
  },

  /* The backend indicator registry (ids, placement, plots). */
  getIndicatorCatalogue: async (): Promise<IndicatorCatalogueEntry[]> => {
    const wire = await getJson<S["IndicatorCatalogueResponse"]>("/api/analytics/indicators");
    return wire.indicators as unknown as IndicatorCatalogueEntry[];
  },

  /* One registered indicator over a datalake window, as chart series keyed `${id}.${plot}`
     (a key the chart cannot mistake for its built-in overlays); null warm-up points are dropped. */
  computeIndicator: async (body: S["IndicatorComputeRequest"], signal?: AbortSignal): Promise<Record<string, IndicatorPoint[]>> => {
    const wire = await postJson<S["IndicatorComputeResponse"]>("/api/analytics/indicators/compute", body, { signal });
    const out: Record<string, IndicatorPoint[]> = {};
    for (const point of wire.points) {
      for (const [plot, value] of Object.entries(point)) {
        if (plot === "time" || typeof value !== "number") continue;
        (out[`${wire.id}.${plot}`] ??= []).push({ time: String(point.time), value });
      }
    }
    return out;
  },

  /* Brain Lab: the strategy brain's ledger, read-only.
     shortcut: the brain routes are not in shared/generated/api.ts yet, so ApiPath cannot name them;
     drop the casts after `npm run gen:api`. */
  getBrainRuns: () => getJson<{ runs: BrainRunSummary[] }>("/api/brain/runs" as ApiPath),
  getBrainRun: (runId: string) => getJson<BrainRun>(`/api/brain/runs/${encodeURIComponent(runId)}` as ApiPath),
  getBrainCycles: (runId: string) =>
    getJson<{ cycles: BrainCycle[] }>(`/api/brain/runs/${encodeURIComponent(runId)}/cycles` as ApiPath),
  getBrainTried: (runId: string) => getJson<BrainTried>(`/api/brain/runs/${encodeURIComponent(runId)}/tried` as ApiPath),
  getBrainMenu: () => getJson<BrainMenu>("/api/brain/menu" as ApiPath),
  /* Brain jobs: the page writes a job row (202 + id) and polls it; `tradex-brain worker` does the work. */
  postBrainJob: (kind: BrainJobKind, runId: string | null, payload: Record<string, unknown> = {}) =>
    postJson<{ job_id: string }>("/api/brain/jobs" as ApiPath, { kind, run_id: runId, payload }),
  getBrainJob: (jobId: string) => getJson<BrainJob>(`/api/brain/jobs/${encodeURIComponent(jobId)}` as ApiPath),
  getBrainRunJobs: (runId: string) =>
    getJson<{ jobs: BrainJob[] }>(`/api/brain/runs/${encodeURIComponent(runId)}/jobs` as ApiPath),
  discardBrainProposal: (proposalId: string) =>
    postJson<{ proposal_id: string; status: string }>(`/api/brain/proposals/${encodeURIComponent(proposalId)}/discard` as ApiPath),
};

export type Api = typeof api;
