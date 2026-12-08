import crypto from "node:crypto";
import { listStoredRuns, getStoredRun } from "./backtestData.ts";
import { loadMarketSeries } from "./marketData.ts";
import { DEFAULT_OPENROUTER_FREE_MODELS, OPENROUTER_DEFAULT_BASE_URL, OPENROUTER_DEFAULT_MODEL, isConfiguredApiKey } from "./openrouter.ts";

// --- Portfolio & Connections ---

const nowIso = () => new Date().toISOString();

/**
 * Portfolio connection bookkeeping for the settings/connections UI only. The
 * snapshot the Portfolio page renders is read live from the TradeX gateway in
 * `services/portfolio.ts` — no seeded accounts, positions, combined holdings
 * or fabricated history live here anymore.
 */
export const portfolioState = {
  settings: {
    display_currency: "INR",
    sources: [] as Array<{ source_kind: "connection"; connection_id: string; label: string; enabled: boolean; order: number; include_cash: boolean }>,
  },
  connections: [] as Array<{
    portfolio_eligible: boolean;
    id: string;
    profile_id: string;
    label: string;
    account_ref: string;
    account_selection_required: boolean;
    connector: string;
    environment: "paper" | "live";
    transport: string;
    readonly: boolean;
    capabilities: string[];
    supports_reconnect: boolean;
    credential_fields: Array<{ name: string; label: string; secret: boolean; required: boolean }>;
    credential_status: Record<string, boolean>;
    credentials_configured: boolean;
    portfolio_compatibility: { level: "native" | "contract_tested" | "experimental"; contract_version: number; asset_scope: string; note: string };
  }>,
  profiles: [
    {
      portfolio_eligible: true,
      id: "tradex_gateway",
      connector: "tradex_gateway",
      label: "TradeX Gateway",
      environment: "live" as const,
      transport: "broker_sdk" as const,
      capabilities: ["portfolio_read", "market_data"],
      readonly: true,
      notes: "Real broker holdings and F&O positions read live through the local TradeX gateway.",
      local_plugin: false,
      credential_fields: [{ name: "api_key", label: "Gateway API Key", secret: true, required: false }],
      supports_reconnect: false,
      account_selection_required: false,
      portfolio_compatibility: { level: "native" as const, contract_version: 2, asset_scope: "Indian Equities & F&O", note: "Served by the gateway /v1/portfolio endpoint" },
    },
    {
      portfolio_eligible: true,
      id: "alpaca_paper",
      connector: "alpaca",
      label: "Alpaca Paper",
      environment: "paper" as const,
      transport: "broker_sdk" as const,
      capabilities: ["portfolio_read", "orders_paper"],
      readonly: false,
      notes: "Paper trading account for US equities and ETFs.",
      local_plugin: false,
      credential_fields: [
        { name: "api_key", label: "API Key", secret: true, required: true },
        { name: "api_secret", label: "API Secret", secret: true, required: true },
      ],
      supports_reconnect: true,
      account_selection_required: false,
      portfolio_compatibility: { level: "native" as const, contract_version: 2, asset_scope: "US Equities", note: "Supported" },
    },
    {
      portfolio_eligible: true,
      id: "binance_readonly",
      connector: "binance",
      label: "Binance Read-Only",
      environment: "live" as const,
      transport: "broker_sdk" as const,
      capabilities: ["portfolio_read"],
      readonly: true,
      notes: "Spot wallet valuation.",
      local_plugin: false,
      credential_fields: [{ name: "api_key", label: "API Key", secret: true, required: true }],
      supports_reconnect: true,
      account_selection_required: false,
      portfolio_compatibility: { level: "contract_tested" as const, contract_version: 2, asset_scope: "Crypto", note: "Supported" },
    },
  ],
};

// --- Paper Trading ---

export interface PaperAccountRecord {
  id: string;
  label: string;
  market: "cn_a" | "hk" | "us";
  currency: string;
  start_on: string;
  last_date: string | null;
  revision: number;
  account_state: { cash: number; positions: Array<{ symbol: string; qty: number; avg_cost: number }> };
  last_result: Record<string, unknown> | null;
  history: Array<Record<string, unknown>>;
}

export const paperAccounts: PaperAccountRecord[] = [
  {
    id: "paper_us_core",
    label: "US Tech Momentum Paper",
    market: "us",
    currency: "USD",
    start_on: "2026-09-01",
    last_date: "2026-11-20",
    revision: 2,
    account_state: {
      cash: 48240.0,
      positions: [
        { symbol: "NVDA", qty: 200, avg_cost: 124.5 },
        { symbol: "AAPL", qty: 120, avg_cost: 215.2 },
      ],
    },
    last_result: {
      end_state: {
        cash: 48240.0,
        positions: [
          { symbol: "NVDA", qty: 200, avg_cost: 124.5 },
          { symbol: "AAPL", qty: 120, avg_cost: 215.2 },
        ],
      },
      fills: [
        { trade_date: "2026-11-18", symbol: "NVDA", side: "buy", qty: 50, price: 131.2, fee: 3.28 },
      ],
      rejected_orders: [],
      nav_series: [
        { date: "2026-09-01", nav: 100000, cash: 100000 },
        { date: "2026-10-01", nav: 102450, cash: 54800 },
        { date: "2026-11-01", nav: 104910, cash: 54800 },
        { date: "2026-11-20", nav: 107680, cash: 48240 },
      ],
      warnings: [],
      data_provenance: { source: "vibe_market_feed", bars_as_of: "2026-11-20" },
    },
    history: [],
  },
];
paperAccounts[0].history = [paperAccounts[0].last_result!];

export async function advancePaperAccount(
  id: string,
  body: { expected_revision: number; to_date: string; orders?: Array<{ symbol: string; side: "buy" | "sell"; qty: number; limit?: number }> },
) {
  const acct = paperAccounts.find((a) => a.id === id);
  if (!acct) return null;
  let cash = acct.account_state.cash;
  const posMap = new Map(acct.account_state.positions.map((p) => [p.symbol.toUpperCase(), { ...p }]));
  const fills: Array<{ trade_date: string; symbol: string; side: string; qty: number; price: number; fee: number }> = [];
  const rejected: Array<{ trade_date: string; symbol: string; reason_code: string }> = [];

  for (const order of body.orders ?? []) {
    const sym = order.symbol.trim().toUpperCase();
    const { bars } = await loadMarketSeries(sym, 20);
    const price = order.limit ?? bars[bars.length - 1]?.close ?? 100;
    const fee = Number((price * order.qty * 0.0005).toFixed(2));
    if (order.side === "buy") {
      const cost = price * order.qty + fee;
      if (cost > cash) {
        rejected.push({ trade_date: body.to_date, symbol: sym, reason_code: "insufficient_cash" });
        continue;
      }
      cash = Number((cash - cost).toFixed(2));
      const existing = posMap.get(sym);
      if (existing) {
        const newQty = existing.qty + order.qty;
        existing.avg_cost = Number(((existing.avg_cost * existing.qty + price * order.qty) / newQty).toFixed(4));
        existing.qty = newQty;
      } else {
        posMap.set(sym, { symbol: sym, qty: order.qty, avg_cost: Number(price.toFixed(4)) });
      }
      fills.push({ trade_date: body.to_date, symbol: sym, side: "buy", qty: order.qty, price: Number(price.toFixed(2)), fee });
    } else {
      const existing = posMap.get(sym);
      if (!existing || existing.qty < order.qty) {
        rejected.push({ trade_date: body.to_date, symbol: sym, reason_code: "insufficient_shares" });
        continue;
      }
      cash = Number((cash + price * order.qty - fee).toFixed(2));
      existing.qty -= order.qty;
      if (existing.qty === 0) posMap.delete(sym);
      fills.push({ trade_date: body.to_date, symbol: sym, side: "sell", qty: order.qty, price: Number(price.toFixed(2)), fee });
    }
  }

  let equityVal = cash;
  for (const pos of posMap.values()) {
    const { bars } = await loadMarketSeries(pos.symbol, 10);
    const lastPrice = bars[bars.length - 1]?.close ?? pos.avg_cost;
    equityVal += pos.qty * lastPrice;
  }

  const prevNav = ((acct.last_result?.nav_series as Array<{ date: string; nav: number; cash: number }>) ?? []).slice();
  prevNav.push({ date: body.to_date, nav: Number(equityVal.toFixed(2)), cash });

  const endState = { cash, positions: Array.from(posMap.values()) };
  const result = {
    end_state: endState,
    fills,
    rejected_orders: rejected,
    nav_series: prevNav,
    warnings: [],
    data_provenance: { source: "vibe_market_feed", bars_as_of: body.to_date },
  };
  acct.account_state = endState;
  acct.last_date = body.to_date;
  acct.revision += 1;
  acct.last_result = result;
  acct.history.push(result);
  return { account: acct, result, committed: true };
}

// --- Pixel Office ---

export const pixelOfficeState = {
  mode: "manual_planning" as const,
  agents: [
    { id: "macro_lead", name: "Maya Chen", role: "Macro Strategist", color: "#3b82f6", rank: "Lead" as const, load: 1 },
    { id: "quant_researcher", name: "Devon Park", role: "Quant Researcher", color: "#10b981", rank: "Senior" as const, load: 1 },
    { id: "risk_officer", name: "Elena Rostova", role: "Risk & Execution", color: "#f59e0b", rank: "Senior" as const, load: 1 },
    { id: "alpha_scout", name: "Kai Sato", role: "Alpha Scout", color: "#8b5cf6", rank: "Operator" as const, load: 0 },
  ],
  tasks: [
    {
      id: "task_1",
      title: "Audit Q4 semiconductor momentum turnover",
      description: "Compare 10/30 vs 15/45 SMA filters across NVDA, AVGO, TSM under 10 bps slippage.",
      priority: "high" as "low" | "normal" | "high",
      assigned_to: "quant_researcher" as string | null,
      status: "assigned" as "queued" | "assigned" | "completed",
      result: "",
    },
    {
      id: "task_2",
      title: "Cross-asset correlation regime stress check",
      description: "Monitor SPY/TLT/GLD correlation fusion density ahead of macro rate print.",
      priority: "normal" as const,
      assigned_to: "macro_lead" as string | null,
      status: "assigned" as "queued" | "assigned" | "completed",
      result: "",
    },
    {
      id: "task_3",
      title: "Verify options skew convexity on AAPL chain",
      description: "Run butterfly convexity diagnostic across 30D and 60D slices.",
      priority: "normal" as const,
      assigned_to: "risk_officer" as string | null,
      status: "completed" as "queued" | "assigned" | "completed",
      result: "Zero static arbitrage violations across 13 strikes; put wing skew steepened +1.4 vol pts.",
    },
  ],
};

// --- Research Artifacts ---

function shaHex(s: string) {
  return crypto.createHash("sha256").update(s).digest("hex");
}

export const researchArtifacts: Array<{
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
}> = [
  {
    revision_id: "rev_tech_mom_001",
    artifact_id: "art_us_tech_momentum",
    revision_number: 1,
    previous_revision_id: null,
    subject: "US Mega-Cap Tech Dual-MA Momentum Thesis",
    universe: "NVDA, AAPL, MSFT, QQQ",
    content: "# Thesis\n\nTrend persistence across US large-cap AI infrastructure leaders remains statistically significant at the 10/30 daily SMA horizon.\n\n## Key Findings\n- Positive out-of-sample walk-forward Sharpe across 3 of 4 rolling quarters.\n- Drawdowns cluster during correlation fusion regimes; adding a 20D realized-vol cap reduces tail loss.\n",
    content_hash: shaHex("us_tech_mom_v1"),
    provenance_hash: shaHex("prov_v1"),
    identity_hash: shaHex("id_v1"),
    data_as_of: "2026-11-20",
    created_at: "2026-11-22T09:15:00.000Z",
    evidence: [{ source: "backtest", run_id: "run_20261124_us_tech_momentum", note: "1Y dual-MA backtest metrics" }],
    evidence_missing: false,
    verification_status: "verified",
    completeness: "complete",
    hypothesis_id: "hyp_mom_01",
    goal_id: null,
    session_id: null,
    run_id: "run_20261124_us_tech_momentum",
  },
  {
    revision_id: "rev_crypto_trend_001",
    artifact_id: "art_crypto_trend",
    revision_number: 1,
    previous_revision_id: null,
    subject: "Crypto Trend-Following Volatility Filter",
    universe: "BTC-USD, ETH-USD",
    content: "# Crypto Trend Filter\n\nA 14/40 dual moving average filter captures directional upside in BTC-USD and ETH-USD while sidestepping extended drawdown regimes.\n\n## Next Steps\n- Test fee sensitivity at 2x and 4x exchange taker fees in Research Lab.\n",
    content_hash: shaHex("crypto_trend_v1"),
    provenance_hash: shaHex("prov_c1"),
    identity_hash: shaHex("id_c1"),
    data_as_of: "2026-11-21",
    created_at: "2026-11-21T17:00:00.000Z",
    evidence: [{ source: "backtest", run_id: "run_20261121_crypto_trend", note: "Crypto dual-MA run" }],
    evidence_missing: false,
    verification_status: "verified",
    completeness: "complete",
    hypothesis_id: "hyp_crypto_02",
    goal_id: null,
    session_id: null,
    run_id: "run_20261121_crypto_trend",
  },
];

// --- Research Lab Jobs ---

export const labJobs = new Map<string, Record<string, unknown>>();

export function getResearchLabCatalog() {
  const runs = listStoredRuns(20).map((r) => {
    const full = getStoredRun(r.run_id);
    const ctx = (full?.data.run_context ?? {}) as Record<string, string | number | boolean | null>;
    return {
      id: r.run_id,
      codes: r.codes ?? [],
      start_date: r.start_date ?? "2025-11-24",
      end_date: r.end_date ?? "2026-11-20",
      has_prices: true,
      has_trace: true,
      parameters: { fast_ma: ctx.fast_ma ?? 10, slow_ma: ctx.slow_ma ?? 30 },
    };
  });
  return {
    runs,
    cases: [
      { id: "case_grounding_backtest", scenario: "Backtest Evidence Grounding", prompt: "Verify all cited Sharpe and drawdown figures match equity.csv", checks: ["metrics_citation", "no_lookahead", "fee_disclosure"] },
      { id: "case_options_arb", scenario: "Options Surface Arbitrage Check", prompt: "Verify European call slices satisfy vertical spread and butterfly convexity", checks: ["vertical_bounds", "butterfly_convexity"] },
    ],
  };
}

export function createResearchLabJob(action: "cost_sensitivity" | "walk_forward" | "factor_audit" | "replay", requestBody: Record<string, unknown>) {
  const id = `lab_${crypto.randomBytes(5).toString("hex")}`;
  let result: Record<string, unknown>;
  if (action === "cost_sensitivity") {
    result = {
      kind: "cost_sensitivity",
      rows: [
        { name: "Baseline (1x fees, +0 bps)", fee_multiplier: 1, extra_slippage_bps: 0, total_return: 0.246, max_drawdown: -0.112, sharpe: 1.48 },
        { name: "Moderate (2x fees, +5 bps)", fee_multiplier: 2, extra_slippage_bps: 5, total_return: 0.218, max_drawdown: -0.119, sharpe: 1.31 },
        { name: "Stressed (3x fees, +10 bps)", fee_multiplier: 3, extra_slippage_bps: 10, total_return: 0.184, max_drawdown: -0.128, sharpe: 1.11 },
        { name: "Severe (5x fees, +20 bps)", fee_multiplier: 5, extra_slippage_bps: 20, total_return: 0.112, max_drawdown: -0.149, sharpe: 0.68 },
      ],
      break_even_brackets: [{ fee_multiplier_interval: [7.5, 9.0], extra_slippage_bps: 35 }],
    };
  } else if (action === "walk_forward") {
    result = {
      kind: "walk_forward",
      folds: [
        { fold: 1, name: "Fold 1 (Q1 OOS)", parameters: { fast_ma: 10, slow_ma: 30 }, test_start: "2026-01-02", test_end: "2026-03-31", test: { metrics: { total_return: 0.064, max_drawdown: -0.048, sharpe: 1.41 }, run_dir: "runs/wf_fold_1" } },
        { fold: 2, name: "Fold 2 (Q2 OOS)", parameters: { fast_ma: 12, slow_ma: 35 }, test_start: "2026-04-01", test_end: "2026-06-30", test: { metrics: { total_return: 0.052, max_drawdown: -0.062, sharpe: 1.18 }, run_dir: "runs/wf_fold_2" } },
        { fold: 3, name: "Fold 3 (Q3 OOS)", parameters: { fast_ma: 10, slow_ma: 28 }, test_start: "2026-07-01", test_end: "2026-09-30", test: { metrics: { total_return: -0.014, max_drawdown: -0.071, sharpe: -0.22 }, run_dir: "runs/wf_fold_3" } },
        { fold: 4, name: "Fold 4 (Q4 OOS)", parameters: { fast_ma: 14, slow_ma: 40 }, test_start: "2026-10-01", test_end: "2026-11-20", test: { metrics: { total_return: 0.079, max_drawdown: -0.039, sharpe: 1.84 }, run_dir: "runs/wf_fold_4" } },
      ],
      oos_total_return: 0.189,
      holdout: {
        fold: 5,
        name: "Final Holdout",
        parameters: { fast_ma: 12, slow_ma: 35 },
        test_start: "2026-10-15",
        test_end: "2026-11-20",
        total_return: 0.051,
        test: { metrics: { total_return: 0.051, max_drawdown: -0.031, sharpe: 1.62 }, run_dir: "runs/wf_holdout" },
      },
    };
  } else if (action === "factor_audit") {
    result = {
      kind: "factor_audit",
      count: 4,
      finding_count: 1,
      rows: [
        { id: "wq101_alpha006", minimum_bars: 10, policy: "full_window", valid: true, findings: [] },
        { id: "wq101_alpha041", minimum_bars: 5, policy: "full_window", valid: true, findings: [] },
        { id: "gtja191_alpha067", minimum_bars: 24, policy: "recursive_seed", valid: true, findings: [] },
        { id: "custom_lookahead_probe", minimum_bars: 20, policy: "partial_window", valid: false, findings: ["Warmup bars below minimum window threshold"] },
      ],
    };
  } else {
    result = {
      kind: "replay",
      evaluation_status: "passed",
      summary: { evaluation_coverage: 1.0 },
      reports: [
        {
          case_id: String(requestBody.case_id || "case_grounding_backtest"),
          verdicts: [
            { status: "pass", code: "metrics_citation", detail: "All numerical metrics verified against equity.csv artifact." },
            { status: "pass", code: "no_lookahead", detail: "Signal timestamps strictly precede execution bars." },
          ],
        },
      ],
    };
  }

  const job = {
    id,
    action,
    status: "completed",
    progress: { completed: 4, total: 4, phase: "done", label: "Completed" },
    result,
    request: requestBody,
  };
  labJobs.set(id, job);
  return job;
}

// --- Scheduled Runs ---

export const scheduledRuns: Array<Record<string, unknown>> = [
  {
    id: "sched_morning_brief",
    prompt: "Summarize pre-market momentum and volatility regimes across SPY, QQQ, NVDA, and BTC-USD.",
    title: "Daily Market Regime Brief",
    source_type: "prompt",
    playbook_slug: null,
    end_at: null,
    schedule: "0 8 * * 1-5",
    timezone: "America/New_York",
    next_run_at: Math.floor(Date.now() / 1000) + 14400,
    status: "completed",
    created_at: Math.floor(Date.now() / 1000) - 86400 * 5,
    last_run_at: Math.floor(Date.now() / 1000) - 72000,
    consecutive_failures: 0,
    last_error: null,
    failure_kind: null,
    config: {},
    delivery_channel: null,
    delivery_target: null,
    delivery_format: null,
    protect_pdf: false,
    delivery_target_ref: null,
    delivery_target_label: null,
    delivery_status: "none",
    delivery_error: null,
    delivery_updated_at: null,
    delivery_attempts: 0,
    delivery_provider_message_id: null,
    last_verdict: {
      session_id: "sess_welcome",
      recorded_at: Math.floor(Date.now() / 1000) - 72000,
      parse: "ok",
      outcome: "bullish_bias",
      items: [
        { symbol: "NVDA", state: "bullish", reason: "10D SMA above 30D SMA with healthy volume" },
        { symbol: "SPY", state: "neutral", reason: "Low realized vol, awaiting macro catalyst" },
      ],
      previous: null,
    },
  },
];

// --- History Storage & Data Scans ---

export const historyStorageState = {
  quota_bytes: 2 * 1024 * 1024 * 1024,
  retention_days: 90,
  used_bytes: 18_420_000,
  reserved_bytes: 4_194_304,
  path: "~/.vibe-trading/history",
};

export const historyJobs: Array<Record<string, unknown>> = [
  {
    id: "hist_job_us_core",
    state: "completed",
    pinned: 1,
    error: null,
    sources: ["yahoo"],
    rows: 1260,
    completed_chunks: 4,
    total_chunks: 4,
    spec: { codes: ["NVDA", "AAPL", "MSFT", "QQQ"], start_date: "2025-11-24", end_date: "2026-11-20", interval: "1d" },
  },
];

export const scanJobs: Array<Record<string, unknown>> = [];

// --- Settings: LLM, Data Sources, Channels ---

const llmApiKeyOverrides = new Map<string, string>();

export function getProviderApiKey(provider: string): string {
  if (llmApiKeyOverrides.has(provider)) {
    return llmApiKeyOverrides.get(provider) ?? "";
  }
  const envKey = provider === "openrouter" ? process.env.OPENROUTER_API_KEY : process.env.GEMINI_API_KEY;
  return isConfiguredApiKey(envKey) ? (envKey ?? "").trim() : "";
}

export function setProviderApiKey(provider: string, apiKey: string) {
  const trimmed = apiKey.trim();
  llmApiKeyOverrides.set(provider, trimmed);
  if (provider === "openrouter") process.env.OPENROUTER_API_KEY = trimmed;
  if (provider === "gemini") process.env.GEMINI_API_KEY = trimmed;
}

export function clearProviderApiKey(provider: string) {
  llmApiKeyOverrides.set(provider, "");
  if (provider === "openrouter") delete process.env.OPENROUTER_API_KEY;
  if (provider === "gemini") delete process.env.GEMINI_API_KEY;
}

/** Copy of the UI-set provider key overrides (cleared keys stay as ""). */
export function getProviderApiKeyOverrides(): Record<string, string> {
  return Object.fromEntries(llmApiKeyOverrides);
}

/** Apply persisted overrides (spec 0007 P3): "" clears, otherwise sets. */
export function applyProviderApiKeyOverrides(record: Record<string, unknown>): void {
  for (const [provider, value] of Object.entries(record)) {
    if (typeof value !== "string") continue;
    if (value === "") clearProviderApiKey(provider);
    else setProviderApiKey(provider, value);
  }
}

const openRouterConfiguredByDefault =
  isConfiguredApiKey(process.env.OPENROUTER_API_KEY) || !isConfiguredApiKey(process.env.GEMINI_API_KEY);

export const llmSettingsState = {
  provider: openRouterConfiguredByDefault ? "openrouter" : "gemini",
  model_name: openRouterConfiguredByDefault ? OPENROUTER_DEFAULT_MODEL : "gemini-4-hydrogen",
  base_url: openRouterConfiguredByDefault
    ? (process.env.OPENROUTER_BASE_URL || OPENROUTER_DEFAULT_BASE_URL)
    : "https://generativelanguage.googleapis.com",
  api_key_env: openRouterConfiguredByDefault ? "OPENROUTER_API_KEY" : "GEMINI_API_KEY",
  api_key_configured: openRouterConfiguredByDefault
    ? isConfiguredApiKey(process.env.OPENROUTER_API_KEY)
    : isConfiguredApiKey(process.env.GEMINI_API_KEY),
  api_key_hint: null as string | null,
  api_key_required: openRouterConfiguredByDefault,
  temperature: 0.2,
  timeout_seconds: 120,
  max_retries: 2,
  reasoning_effort: "medium",
  sse_timeout_seconds: 300,
  env_path: ".env",
  providers: [
    {
      name: "openrouter",
      label: "OpenRouter",
      backend: "openrouter",
      automatic_model_list: true,
      model_options: DEFAULT_OPENROUTER_FREE_MODELS.map((m) => m.id),
      api_key_env: "OPENROUTER_API_KEY",
      base_url_env: "OPENROUTER_BASE_URL",
      default_model: OPENROUTER_DEFAULT_MODEL,
      default_base_url: OPENROUTER_DEFAULT_BASE_URL,
      api_key_required: true,
      auth_type: "api_key",
      reasoning_efforts: ["low", "medium", "high"],
    },
    {
      name: "gemini",
      label: "Gemini (Server-Side)",
      backend: "google_genai",
      automatic_model_list: false,
      model_options: ["gemini-4-hydrogen", "gemini-3.1-flash-lite"],
      api_key_env: "GEMINI_API_KEY",
      base_url_env: "GEMINI_BASE_URL",
      default_model: "gemini-4-hydrogen",
      default_base_url: "https://generativelanguage.googleapis.com",
      api_key_required: false,
      auth_type: "api_key",
      reasoning_efforts: ["low", "medium", "high"],
    },
  ],
};

export const llmUsageState = {
  turns: 0,
  input_tokens: 0,
  output_tokens: 0,
  updated_at: null as string | null,
};

export function recordLlmTurn(): void {
  llmUsageState.turns += 1;
  llmUsageState.updated_at = new Date().toISOString();
}

export function recordLlmUsage(inputTokens: number, outputTokens: number): void {
  if (Number.isFinite(inputTokens) && inputTokens > 0) llmUsageState.input_tokens += inputTokens;
  if (Number.isFinite(outputTokens) && outputTokens > 0) llmUsageState.output_tokens += outputTokens;
  llmUsageState.updated_at = new Date().toISOString();
}

export function applyLlmUsageData(data: Record<string, unknown>): void {
  for (const field of ["turns", "input_tokens", "output_tokens"] as const) {
    const value = data[field];
    if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
      llmUsageState[field] = value;
    }
  }
  if (typeof data.updated_at === "string") llmUsageState.updated_at = data.updated_at;
}

export function getLlmSettingsSnapshot() {
  const active =
    llmSettingsState.providers.find((p) => p.name === llmSettingsState.provider) ??
    llmSettingsState.providers[0];
  const key = getProviderApiKey(active.name);
  const configured = isConfiguredApiKey(key);
  llmSettingsState.api_key_env = active.api_key_env;
  llmSettingsState.api_key_required = active.api_key_required;
  llmSettingsState.api_key_configured = configured;
  llmSettingsState.api_key_hint = configured
    ? `Configured (${key.slice(0, 8)}…${key.slice(-4)})`
    : null;
  return llmSettingsState;
}

export const customProviders: Array<Record<string, unknown>> = [];

export const dataSourceSettingsState = {
  gildata_features: ["fin_query", "market_quotes"],
  tushare_token_configured: false,
  tushare_token_hint: null,
  gildata_token_configured: false,
  gildata_token_hint: null,
  baostock_supported: false,
  baostock_installed: false,
  baostock_message: "Web runtime uses HTTP market feeds (Yahoo Finance / Binance) with local fallback.",
  env_path: ".env",
  source_orders: [
    { market: "us_equity", env_var: "VIBE_US_SOURCES", default_order: ["yahoo", "stooq"], effective_order: ["yahoo", "stooq"], override: null, override_invalid: false },
    { market: "crypto", env_var: "VIBE_CRYPTO_SOURCES", default_order: ["binance", "yahoo"], effective_order: ["binance", "yahoo"], override: null, override_invalid: false },
    { market: "a_share", env_var: "VIBE_CN_SOURCES", default_order: ["eastmoney", "yahoo"], effective_order: ["eastmoney", "yahoo"], override: null, override_invalid: false },
  ],
};

export const channelState = {
  running: false,
  inbound_queue: 0,
  outbound_queue: 0,
  session_count: 1,
  channels: {
    telegram: {
      name: "telegram",
      display_name: "Telegram",
      configured: false,
      enabled: false,
      available: true,
      loaded: false,
      running: false,
      delivery_target_label: "Chat ID",
      delivery_target_placeholder: "@channel_or_chat_id",
    },
    discord: {
      name: "discord",
      display_name: "Discord",
      configured: false,
      enabled: false,
      available: true,
      loaded: false,
      running: false,
      delivery_target_label: "Channel ID",
      delivery_target_placeholder: "123456789012345678",
    },
  },
};

// --- Live Runtime & Mandates ---

export interface LiveRuntimeBrokerEntry {
  auth: {
    broker: string;
    oauth_token_present: boolean;
    is_live_broker: boolean;
    profile_id?: string;
    transport?: string;
    connection_state?: string;
    configured?: boolean;
    credential_source?: string;
    sdk_installed?: boolean;
    last_checked_at?: string;
    environment_identity?: string;
    readonly?: boolean;
    capabilities?: string[];
  };
  mandate: {
    broker: string;
    mandate_id: string;
    account_ref: string;
    created_at: string;
    limits: {
      max_order_notional_usd?: number;
      max_total_exposure_usd?: number;
      max_leverage?: number;
      max_trades_per_day?: number;
      allowed_instruments?: string[];
      account_funding_usd?: number;
    };
    expires_at: string;
    expires_in_seconds: number;
    expired: boolean;
  } | null;
  runner: {
    broker: string;
    alive: boolean;
    last_tick: number | null;
    last_tick_age_seconds: number | null;
  };
  halted: boolean;
  decision_budget?: {
    settings: {
      interval_seconds: number;
      daily_at: string;
      timezone: string;
      max_daily_turns: number;
      max_daily_tokens: number;
      max_daily_cost_usd: number;
      input_usd_per_million: number;
      output_usd_per_million: number;
    };
    usage: {
      day: string;
      turns: number;
      tokens: number;
      estimated_cost_usd: number;
      unaccounted_turns: number;
    };
    projected_daily_cost_usd: number;
  };
}

/**
 * Seeded Alpaca connector runtime entry removed — broker portfolio and market
 * data are served by the local TradeX Gateway (127.0.0.1:8100).
 */
export const liveRuntimeState: {
  global_halted: boolean;
  brokers: LiveRuntimeBrokerEntry[];
} = {
  global_halted: false,
  brokers: [],
};

// --- Swarm Presets ---

export const SWARM_PRESETS = [
  {
    name: "equity_research_team",
    title: "Multi-Agent Equity Research Team",
    description: "Fundamental analyst, technical strategist, and risk officer collaborate on a full investment memo.",
    agent_count: 3,
    variables: [
      { name: "symbol", description: "Primary ticker symbol (e.g., RELIANCE.NS, TCS.NS, HDFCBANK.NS)", required: true },
      { name: "horizon", description: "Investment horizon (e.g., 3 months, 1 year)", required: false },
    ],
  },
  {
    name: "strategy_discovery_swarm",
    title: "Quant Strategy Discovery Swarm",
    description: "Hypothesis generator, backtest engineer, and risk reviewer synthesize and stress-test a trading strategy.",
    agent_count: 3,
    variables: [
      { name: "universe", description: "Comma-separated tickers (e.g., NVDA,AAPL,MSFT)", required: true },
      { name: "style", description: "Strategy style (momentum, mean_reversion, macro)", required: false },
    ],
  },
  {
    name: "macro_regime_council",
    title: "Macro Regime & Risk Council",
    description: "Rates strategist, cross-asset quant, and portfolio risk lead evaluate current market regime shifts.",
    agent_count: 3,
    variables: [
      { name: "focus", description: "Macro theme or region (e.g., US Tech vs Treasuries)", required: true },
    ],
  },
];
