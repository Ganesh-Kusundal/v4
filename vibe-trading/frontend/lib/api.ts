/**
 * Facade over the one generated client (W4E T1/T2). Every method here maps
 * to a path in `interfaces/contracts/schema.json` (108 paths); methods whose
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
import type {
  OptionsPayoffRequest,
  OptionsPayoffResponse,
  OptionsStrategyCompareRequest,
  OptionsStrategyCompareResponse,
  VolatilitySurfaceRequest,
  VolatilitySurfaceResponse,
} from "./options";
import type { SurfaceDiagnosticsRequest, SurfaceDiagnosticsResponse } from "./surfaceDiagnostics";

export { ApiError, AUTH_REQUIRED_MESSAGE, isAuthRequiredError };

type S = Schemas;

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

export interface BacktestMetrics {
  final_value: number;
  total_return: number;
  annual_return: number;
  max_drawdown: number;
  sharpe: number;
  win_rate: number;
  trade_count: number;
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
  peak: string | null;
  trough: string | null;
  recovery: string | null;
  depth: number;
  duration_bars: number;
}

export type RiskDrawdownEpisodes = {
  basis: "constant_weight_model";
  duration_unit: "bars";
  recovery_rtol: number;
  limit: number;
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

export type BacktestStrategyId =
  | "sma_crossover"
  | "rsi_mean_reversion"
  | "breakout_channel"
  | "bollinger_reversion";

export interface BacktestSimulationParams {
  symbol: string;
  strategy: BacktestStrategyId;
  lookback_days: number;
  start_date?: string | null;
  end_date?: string | null;
  initial_capital: number;
  fast_period: number;
  slow_period: number;
  rsi_oversold: number;
  rsi_overbought: number;
  bollinger_std: number;
  position_size_pct: number;
  stop_loss_pct: number;
  take_profit_pct: number;
  commission_bps: number;
  slippage_bps: number;
  risk_free_rate_pct: number;
}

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

export interface BacktestTradeRecord {
  trade_no: number;
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  shares: number;
  pnl_usd: number;
  return_pct: number;
  holding_days: number;
  exit_reason: "signal" | "stop_loss" | "take_profit" | "end_of_window";
}

export interface BacktestSimulationResponse {
  params: BacktestSimulationParams;
  source: string;
  start_date: string;
  end_date: string;
  trading_days: number;
  metrics: Record<string, number | null>;
  equity_curve: BacktestCurvePoint[];
  monthly_returns: BacktestMonthlyReturn[];
  trades: BacktestTradeRecord[];
  run_id?: string;
  mode?: string;
  fill_model?: string;
}

/* ---------------------------------------------------------------- helpers */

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
  const rawCurve = Array.isArray(result?.equity_curve) ? (result?.equity_curve as Array<Record<string, unknown>>) : [];
  const equity_curve: EquityPoint[] = rawCurve.map((point) => ({
    time: (() => { const v = point.time ?? point.timestamp ?? point.date; return typeof v === "string" ? v : String(v ?? ""); })(),
    equity: (point.equity ?? point.value) as string | number,
    drawdown: (point.drawdown ?? "") as string | number,
  }));
  const trades = Array.isArray(result?.trades) ? (result?.trades as Array<Record<string, unknown>>) : [];
  return {
    status: wire.status,
    run_id: wire.run_id,
    mode: wire.mode,
    fill_model: wire.fill_model,
    spec_hash: wire.spec_hash,
    created_at: wire.created_at,
    finished_at: wire.finished_at,
    error: wire.error as RunData["error"],
    report_worthy: wire.report_worthy,
    result,
    metrics,
    equity_curve,
    trade_markers: trades.map((t) => ({
      time: str(t.time),
      code: str(t.code),
      side: (str(t.side, "BUY") === "SELL" ? "SELL" : "BUY") as TradeMarker["side"],
      price: Number(t.price ?? 0),
      qty: t.qty === undefined ? undefined : Number(t.qty),
      reason: str(t.reason),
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

/** Build the staff-facing `PlanSpec` body for a backtest-lab submission. */
export function backtestLabPlan(body: Partial<BacktestSimulationParams>): S["ResearchPlanRequest"] {
  const strategyMap: Record<string, string> = {
    sma_crossover: "sma_cross",
    rsi_mean_reversion: "mean_reversion",
    breakout_channel: "bracket_breakout",
    bollinger_reversion: "mean_reversion",
  };
  const parseDay = (iso?: string | null) => {
    if (!iso) return undefined;
    const ms = Date.parse(iso);
    return Number.isFinite(ms) ? Math.floor(ms / 1000) : undefined;
  };
  return {
    universe: [body.symbol ? `${body.symbol}` : "RELIANCE"],
    strategy: { id: strategyMap[body.strategy ?? "sma_crossover"] ?? "sma_cross" },
    interval: "D",
    window_days: body.lookback_days ?? 252,
    from: parseDay(body.start_date),
    to: parseDay(body.end_date),
    initial_capital: body.initial_capital ?? 100_000,
    fill_model: "simulated",
    sizing: {
      fast_period: body.fast_period,
      slow_period: body.slow_period,
      rsi_oversold: body.rsi_oversold,
      rsi_overbought: body.rsi_overbought,
      bollinger_std: body.bollinger_std,
      position_size_pct: body.position_size_pct,
      stop_loss_pct: body.stop_loss_pct,
      take_profit_pct: body.take_profit_pct,
      commission_bps: body.commission_bps,
      slippage_bps: body.slippage_bps,
      risk_free_rate_pct: body.risk_free_rate_pct,
      lookback_days: body.lookback_days,
    },
  };
}

/* ------------------------------------------------------------------- api */

export const api = {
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
    const wire = await getJson<S["QuoteResponse"]>(
      `/quotes/${encodeURIComponent(exchange)}:${encodeURIComponent(sym)}`,
      { signal },
    ).catch(() => null);
    const view: YahooQuoteSummary = {
      symbol,
      name: sym,
      market,
      unit: "INR",
      last: wire?.last_price ?? 0,
      change_1d_pct: null,
      change_period_pct: 0,
      ann_vol_pct: 0,
      as_of: wire?.timestamp ?? "",
      source: "core",
      sparkline: [],
    };
    return view;
  },

  getGlobalMarketNews: async (
    params: { region?: NewsRegion; topic?: NewsTopic; refresh?: boolean } = {},
    signal?: AbortSignal,
  ): Promise<GlobalMarketNewsResponse> => {
    void params;
    const wire = await getJson<Record<string, unknown>>(`/v1/news`, { signal });
    const rows = (Array.isArray(wire.articles) ? wire.articles : Array.isArray(wire.news) ? wire.news : Array.isArray(wire.items) ? wire.items : []) as Array<Record<string, unknown>>;
    const headlines: GlobalMarketNewsItem[] = rows.map((row, i) => ({
      id: str(row.id ?? row.article_link ?? row.heading, `news-${i}`),
      title: str(row.title ?? row.heading),
      publisher: str(row.publisher ?? row.source),
      url: str(row.url ?? row.article_link),
      published_at: (row.published_at as string | null) ?? (row.published as string | null) ?? null,
      related_tickers: Array.isArray(row.related_tickers) ? (row.related_tickers as string[]) : [],
      sentiment: (["bullish", "bearish"].includes(str(row.sentiment)) ? str(row.sentiment) : "neutral") as SentimentLabel,
      sentiment_score: Number(row.sentiment_score ?? 0),
      topic: ((["equities", "macro", "crypto", "commodities"].includes(str(row.topic)) ? str(row.topic) : "macro") as Exclude<NewsTopic, "all">),
      region: "global",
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
      india_count: 0,
      global_count: headlines.length,
      headlines,
    };
  },

  /** 202 + run id (W4A T5): submit a research run; read it back with getRun. */
  submitRun: (body: S["ResearchPlanRequest"], signal?: AbortSignal) =>
    postJson<S["ResearchRunSubmitResponse"]>("/api/runs", body, { signal }),

  getRunStatus: (runId: string, signal?: AbortSignal) =>
    getJson<{ run_id: string; status: string }>(`/runs/${encodeURIComponent(runId)}/status`, { signal }),

  /** BacktestingLab compatibility: submit (202) then poll the run to a
   * terminal state and return its server result. No value is derived here;
   * fields absent on the core payload stay absent/empty. */
  runBacktestSimulation: async (
    body: Partial<BacktestSimulationParams>,
    signal?: AbortSignal,
  ): Promise<BacktestSimulationResponse> => {
    const submitted = await api.submitRun(backtestLabPlan(body), signal);
    let wire = await getJson<S["ResearchRunResponse"]>(`/api/runs/${encodeURIComponent(submitted.run_id)}`, { signal });
    for (let attempt = 0; attempt < 60 && (wire.status === "running" || wire.status === "pending"); attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (signal?.aborted) throw new ApiError("aborted", 0, "aborted");
      wire = await getJson<S["ResearchRunResponse"]>(`/api/runs/${encodeURIComponent(submitted.run_id)}`, { signal });
    }
    const data = toRunData(wire);
    const result = (wire.result ?? {}) as Record<string, unknown>;
    return {
      params: body as BacktestSimulationParams,
      source: "datalake",
      start_date: str(body.start_date),
      end_date: str(body.end_date),
      trading_days: 0,
      metrics: (result.metrics as Record<string, number | null>) ?? {},
      equity_curve: [],
      monthly_returns: [],
      trades: [],
      run_id: submitted.run_id,
      mode: submitted.mode,
      fill_model: submitted.fill_model,
    };
    void data;
  },

  /* research artifacts (W4A T8) */
  searchResearchArtifacts: async (params: { query?: string; subject?: string; universe?: string; hypothesis_id?: string; goal_id?: string; session_id?: string; run_id?: string; limit?: number } = {}) => {
    const wire = await getJson<S["ResearchArtifactListResponse"]>(`/api/research-artifacts${qs({ ...params })}`);
    return { count: wire.count, artifacts: wire.artifacts as unknown as ResearchArtifactRevision[] };
  },
  compareResearchArtifactRevisions: async (artifactId: string, fromRevisionId: string, toRevisionId: string) => {
    const wire = await getJson<{ comparison: S["ArtifactComparisonResponse"] }>(`/api/research-artifacts/${encodeURIComponent(artifactId)}/compare${qs({ from_revision_id: fromRevisionId, to_revision_id: toRevisionId })}`);
    return { comparison: wire.comparison as unknown as ResearchArtifactComparison };
  },
  getResearchArtifact: async (artifactId: string) => {
    const wire = await getJson<S["ResearchArtifactOneResponse"]>(`/api/research-artifacts/${encodeURIComponent(artifactId)}`);
    return {
      artifact: wire.artifact as unknown as ResearchArtifactRevision,
      revisions: wire.revisions as unknown as ResearchArtifactRevision[],
    };
  },
  exportResearchArtifact: (artifactId: string, format: "json" | "markdown" = "json") =>
    getJson<S["ArtifactExportResponse"]>(`/api/research-artifacts/${encodeURIComponent(artifactId)}/export${qs({ format })}`),
  exportResearchArtifactComparison: (artifactId: string, fromRevisionId: string, toRevisionId: string, format: "json" | "markdown" = "json") =>
    getJson<S["ArtifactExportResponse"]>(`/api/research-artifacts/${encodeURIComponent(artifactId)}/export${qs({ format, from_revision_id: fromRevisionId, to_revision_id: toRevisionId })}`),
  saveResearchArtifact: async (body: SaveResearchArtifactRequest): Promise<ResearchArtifactSaveResult> => {
    const wire = await postJson<S["ResearchArtifactCreateResponse"]>("/api/research-artifacts", body);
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
    const [positionsWire, holdingsWire, accountWire] = await Promise.all([
      getJson<S["PositionResponse"][]>("/positions").catch(() => [] as S["PositionResponse"][]),
      getJson<S["HoldingRow"][]>("/holdings").catch(() => [] as S["HoldingRow"][]),
      getJson<S["AccountResponse"]>("/account").catch(() => ({} as S["AccountResponse"])),
    ]);
    const positions: PortfolioPosition[] = [
      ...positionsWire.map((p) => {
        const [exchange, symbol] = p.instrument.includes(":") ? p.instrument.split(":", 2) : ["NSE", p.instrument];
        const mark = numOrNull(p.mark_price);
        return {
          instrument: p.instrument,
          position_kind: (p.is_short ? "position" : "holding") as PortfolioPosition["position_kind"],
          broker: "core",
          symbol,
          name: symbol,
          market: exchange,
          currency: "INR",
          quantity: Number(p.quantity),
          cost_price: numOrNull(p.avg_price),
          market_price: mark,
          market_value: null,
          unrealized_pnl: numOrNull(p.unrealized_pnl),
          pnl_pct: null,
          market_value_usd: null,
          market_value_cny: null,
          priced: mark !== null,
          updated_at: p.marked_at ?? "",
        };
      }),
      ...holdingsWire.map((h) => {
        const [exchange, symbol] = h.instrument_id.includes(":") ? h.instrument_id.split(":", 2) : ["NSE", h.instrument_id];
        return {
          instrument: h.instrument_id,
          position_kind: "holding" as const,
          broker: "core",
          symbol,
          name: symbol,
          market: exchange,
          currency: "INR",
          quantity: h.quantity,
          cost_price: null,
          market_price: null,
          market_value: null,
          unrealized_pnl: null,
          pnl_pct: null,
          market_value_usd: null,
          market_value_cny: null,
          priced: false,
          updated_at: "",
        };
      }),
    ];
    const equity = numOrNull(accountWire.equity);
    const snapshot: PortfolioSnapshot = {
      snapshot_id: "core",
      created_at: "",
      complete: true,
      display_currency: "INR",
      totals: { usd: null, cny: null, inr: equity, display: equity },
      accounts: [
        {
          broker: "core",
          status: "ok",
          total_inr: equity,
          broker_account: {
            balance: numOrNull(accountWire.balance),
            equity,
            margin: numOrNull(accountWire.margin),
          },
          currency: "INR",
        },
      ],
      positions,
      warnings: [],
    };
    return { status: "ok", snapshot };
  },
  refreshPortfolio: async () => api.getPortfolio(),
  downloadPortfolioCsv: () => downloadBlob("/portfolio/export.csv"),

  /* runs */
  listRuns: async (limit?: number): Promise<RunListItem[]> => {
    const wire = await getJson<S["ResearchRunListItem"][]>(`/api/runs${qs({ limit })}`);
    return wire;
  },
  getRun: async (id: string, _params: RunDetailParams = {}): Promise<RunData> =>
    toRunData(await getJson<S["ResearchRunResponse"]>(`/api/runs/${encodeURIComponent(id)}`)),
  getRunPreview: async (id: string): Promise<RunPreview> => {
    const wire = await getJson<S["ResearchRunPreviewResponse"]>(`/api/runs/${encodeURIComponent(id)}/preview`);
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
          id: Number.isFinite(idNum) ? idNum : event.id,
          data: event.data,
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
    const wire = await getJson<S["ProviderModelsOut"]>(`/api/agent/settings/llm/models${qs({ provider: settings?.provider })}`);
    return {
      provider: wire.provider,
      models: (wire.models ?? []).map((m) => m.id),
      source: "default",
      model_details: Object.fromEntries(
        (wire.models ?? []).map((m) => [
          m.id,
          {
            id: m.id,
            name: m.name,
            context_length: m.context,
            is_free: false,
            supports_reasoning: false,
            input_modalities: [],
            output_modalities: [],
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
    postJson<OptionsPayoffResponse>("/options/payoff", body, { signal }),
  compareOptionsStrategies: (body: OptionsStrategyCompareRequest, signal?: AbortSignal) =>
    postJson<OptionsStrategyCompareResponse>("/options/strategy-compare", body, { signal }),
  computeVolatilitySurface: (body: VolatilitySurfaceRequest, signal?: AbortSignal) =>
    postJson<VolatilitySurfaceResponse>("/options/volatility-surface", body, { signal }),
  diagnoseVolatilitySurface: (body: SurfaceDiagnosticsRequest, signal?: AbortSignal) =>
    postJson<SurfaceDiagnosticsResponse>("/options/volatility-surface/diagnostics", body, { signal }),

  getOptionsChain: async (ticker: string, expiration?: number, _nearSpotCount?: number, signal?: AbortSignal) => {
    void _nearSpotCount;
    const wire = await getJson<S["OptionChainResponse"]>(
      `/option-chain/${encodeURIComponent(ticker)}${qs({ expiry: expiration })}`,
      { signal },
    );
    // Core chain rows are broker-shaped; copy server fields into the table
    // view without deriving any value.
    const rows = (wire.strikes ?? []) as Array<Record<string, unknown>>;
    const toRow = (raw: Record<string, unknown>, side: "call" | "put") => ({
      contract_symbol: str(raw.contract_symbol ?? raw.symbol ?? raw.trading_symbol),
      strike: Number(raw.strike ?? 0),
      last_price: numOrNull(raw.last_price ?? raw.last),
      bid: numOrNull(raw.bid),
      ask: numOrNull(raw.ask),
      volume: numOrNull(raw.volume),
      open_interest: numOrNull(raw.open_interest ?? raw.oi),
      implied_volatility: numOrNull(raw.implied_volatility ?? raw.iv),
      in_the_money: raw.in_the_money === true,
      expiration: Number(raw.expiration ?? expiration ?? 0),
      _side: side,
    });
    const calls: Array<ReturnType<typeof toRow>> = [];
    const puts: Array<ReturnType<typeof toRow>> = [];
    for (const row of rows) {
      const callRaw = row.call && typeof row.call === "object" ? (row.call as Record<string, unknown>) : null;
      const putRaw = row.put && typeof row.put === "object" ? (row.put as Record<string, unknown>) : null;
      if (callRaw) calls.push(toRow({ strike: row.strike, ...callRaw }, "call"));
      if (putRaw) puts.push(toRow({ strike: row.strike, ...putRaw }, "put"));
      if (!callRaw && !putRaw) {
        const side = str(row.option_type ?? row.type).toLowerCase();
        const mapped = toRow(row, side === "put" ? "put" : "call");
        if (side === "put") puts.push(mapped);
        else calls.push(mapped);
      }
    }
    const strip = ({ _side, ...rest }: ReturnType<typeof toRow>) => rest;
    return {
      ok: true,
      error: undefined as string | undefined,
      market: "IN",
      source: wire.live ? "live" : "core",
      data: {
        ticker,
        underlying_price: null,
        atm_strike: null,
        expiration: expiration ?? 0,
        expirations: (wire.expiries ?? []).map((e) => Number((e as Record<string, unknown>)?.expiration ?? e ?? 0)),
        calls_count: calls.length,
        puts_count: puts.length,
        calls: calls.map(strip),
        puts: puts.map(strip),
      },
    };
  },

  /* runtime health (core) */
  getLiveStatus: async (signal?: AbortSignal): Promise<LiveStatus> => {
    const wire = await getJson<Record<string, unknown>>("/v1/health", { signal });
    return {
      status: str(wire.status, "unknown"),
      ready: wire.ready === true,
      brokers: Array.isArray(wire.brokers) ? (wire.brokers as LiveBrokerHealth[]) : [],
      feed: (wire.feed as Record<string, unknown> | undefined) ?? {},
    };
  },

  /* safety (W1E T10) */
  getSafety: (signal?: AbortSignal) => getJson<SafetyStatus>("/safety", { signal }),
  safetyKillSwitch: (action: "trip" | "reset", reason = "", signal?: AbortSignal) =>
    postJson<SafetyStatus>("/safety/kill-switch", { action, reason }, { signal }),
  safetyLiveOrders: (action: "arm" | "disarm", signal?: AbortSignal) =>
    postJson<SafetyStatus>("/safety/live-orders", { action }, { signal }),

  /* desk confirm (chat proposal -> core desk proposal confirm) */
  confirmOrderProposal: async (proposal: ChatOrderProposal | string) => {
    const proposalId = typeof proposal === "string" ? proposal : proposal.proposal_id;
    const wire = await postJson<S["DeskConfirmResponse"]>(`/desk/proposals/${encodeURIComponent(proposalId)}/confirm`, undefined);
    return { order_id: wire.order_id, status: wire.status, proposal_id: proposalId, source: "desk" };
  },

  /* chart history (core route; used by sidecar + candle widget) */
  getChartHistory: (exchangeSymbol: string, params: { interval?: string; from?: number; to?: number } = {}, signal?: AbortSignal) =>
    getJson<S["HistoryResponse"]>(`/api/charts/history/${encodeURIComponent(exchangeSymbol)}${qs({ interval: params.interval, from: params.from, to: params.to })}`, { signal }),

  getQuote: (exchangeSymbol: string, signal?: AbortSignal) =>
    getJson<S["QuoteResponse"]>(`/quotes/${encodeURIComponent(exchangeSymbol)}`, { signal }),
};

export type Api = typeof api;
