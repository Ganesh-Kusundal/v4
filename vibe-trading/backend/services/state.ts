import crypto from "node:crypto";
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
    endpoint?: { host: string; port: number } | null;
  }>,
  // Only profiles with a real adapter belong here. `tradex_gateway` is served
  // by the local TradeX gateway; alpaca/binance had no adapter anywhere in
  // this backend, so offering them as connection templates was a lie.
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

export const paperAccounts: PaperAccountRecord[] = [];
// No seeded demo account: accounts are created through POST /api/paper-accounts.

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
  // No seeded agents/tasks: the board starts empty; agents are added by the user.
  agents: [] as Array<{ id: string; name: string; role: string; color: string; rank: "Operator" | "Senior" | "Lead"; load: number }>,
  tasks: [] as Array<{ id: string; title: string; description: string; priority: "low" | "normal" | "high"; assigned_to: string | null; status: "queued" | "assigned" | "completed"; result: string }>,
};

// --- Research Artifacts ---

// No seeded artifacts: the store starts empty and only revisions
// created through the API (or hydrated from core) exist.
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
}> = [];

// --- Scheduled Runs ---

export const scheduledRuns: Array<Record<string, unknown>> = [];

// --- Settings: LLM, Channels ---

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
  model_name: openRouterConfiguredByDefault ? OPENROUTER_DEFAULT_MODEL : (process.env.GEMINI_MODEL?.trim() || ""),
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
      model_options: [] as string[],
      api_key_env: "GEMINI_API_KEY",
      base_url_env: "GEMINI_BASE_URL",
      default_model: process.env.GEMINI_MODEL?.trim() || "",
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
      { name: "symbol", description: "Primary ticker symbol (e.g., RELIANCE, TCS, HDFCBANK)", required: true },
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
