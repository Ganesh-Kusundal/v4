import crypto from "node:crypto";
import type { Response } from "express";
import { GoogleGenAI } from "@google/genai";
import { SWARM_PRESETS, getProviderApiKey, llmSettingsState, recordLlmTurn, recordLlmUsage } from "./state.ts";
import { persistUsageCounters } from "./settingsPersistence.ts";
import {
  OPENROUTER_DEFAULT_MODEL,
  callOpenRouterCompletion,
  isConfiguredApiKey,
  streamOpenRouterCompletion,
  type OpenRouterChatMessage,
} from "./openrouter.ts";
import { executeAgentTool, getAgentToolSpecs, type ToolExecutionContext } from "./toolRegistry.ts";
import { entityPersistence } from "./entityPersistence.ts";
import {
  buildAutoOpenUiBlockFromTools,
  buildOpenUiPromptAddendum,
  hasOpenUiFence,
} from "../../shared/openuiSpec.ts";

export const MAX_AGENT_STEPS = 6;
export const MAX_SWARM_STEPS = 4;

export interface ToolTrailEntry {
  tool: string;
  status: "running" | "ok" | "error";
  arguments?: Record<string, string>;
  elapsed_ms?: number;
  preview?: string;
  call_id?: string;
  timestamp?: number;
}

export interface SessionRecord {
  session_id: string;
  title: string;
  manualTitle: boolean;
  status: "idle" | "running";
  created_at: string;
  updated_at: string;
  last_attempt_id?: string;
  messages: Array<{
    message_id: string;
    session_id: string;
    role: "user" | "assistant";
    content: string;
    created_at: string;
    linked_attempt_id?: string;
    metadata?: Record<string, unknown>;
    tool_trail?: ToolTrailEntry[];
  }>;
  goal: Record<string, unknown> | null;
  events: Array<{ id: number; event: string; data: Record<string, unknown> }>;
  listeners: Set<Response>;
  activeAbort: AbortController | null;
}

export interface SwarmRunRecord {
  id: string;
  preset_name: string;
  user_vars: Record<string, string>;
  status: "running" | "completed" | "failed" | "cancelled";
  created_at: string;
  tasks: Array<{ id: string; agent: string; role: string; status: string; output: string }>;
  events: Array<{ type: string; data: Record<string, unknown> }>;
  listeners: Set<Response>;
}

const sessions = new Map<string, SessionRecord>();
const swarmRuns = new Map<string, SwarmRunRecord>();
let eventSeq = 1;

// --- session persistence (spec 0007 P3) -----------------------------------
// The Map above is a cache. Chat sessions, with their goal snapshots, live
// durably in the core agent entity store (`chat_session` kind); every mutation
// writes through on a serialized chain so revisions cannot race. A core
// failure keeps the cache serving (degraded, surfaced) rather than dropping
// the user's work.

const ENTITY_KIND = "chat_session";

export function isSessionPersistenceDegraded(): boolean {
  return entityPersistence.isDegraded();
}

const MAX_SESSION_EVENTS = 200;

function serializableSession(s: SessionRecord): Record<string, unknown> {
  return {
    session_id: s.session_id,
    title: s.title,
    manualTitle: s.manualTitle,
    created_at: s.created_at,
    updated_at: s.updated_at,
    last_attempt_id: s.last_attempt_id,
    messages: s.messages,
    goal: s.goal,
    sse_events: s.events.slice(-MAX_SESSION_EVENTS),
    event_seq: eventSeq,
  };
}

function notePersistedEventSeq(data: Record<string, unknown>): void {
  const seq = typeof data.event_seq === "number" ? data.event_seq : 0;
  const events = Array.isArray(data.sse_events) ? data.sse_events : [];
  const maxId = events.reduce(
    (max, e) => Math.max(max, typeof (e as { id?: unknown }).id === "number" ? ((e as { id: number }).id) : 0),
    0,
  );
  eventSeq = Math.max(eventSeq, seq, maxId);
}

function sessionFromData(entityId: string, data: Record<string, unknown>): SessionRecord {
  const events = Array.isArray(data.sse_events)
    ? (data.sse_events as SessionRecord["events"]).filter(
        (e) => e && typeof e.id === "number" && typeof e.event === "string" && e.data && typeof e.data === "object",
      )
    : [];
  return {
    session_id: entityId,
    title: typeof data.title === "string" ? data.title : "New Session",
    manualTitle: Boolean(data.manualTitle),
    // A restarted process owns no running turn: a stored "running" is stale.
    status: "idle",
    created_at: typeof data.created_at === "string" ? data.created_at : new Date().toISOString(),
    updated_at: typeof data.updated_at === "string" ? data.updated_at : new Date().toISOString(),
    last_attempt_id: typeof data.last_attempt_id === "string" ? data.last_attempt_id : undefined,
    messages: Array.isArray(data.messages) ? (data.messages as SessionRecord["messages"]) : [],
    goal: (data.goal ?? null) as SessionRecord["goal"],
    events: events.slice(-MAX_SESSION_EVENTS),
    listeners: new Set(),
    activeAbort: null,
  };
}

function adoptCoreCopy(s: SessionRecord, data: Record<string, unknown>): void {
  notePersistedEventSeq(data);
  const fresh = sessionFromData(s.session_id, data);
  Object.assign(s, fresh, { listeners: s.listeners, activeAbort: s.activeAbort });
}

/** Queue a write-through of one session. */
export function persistSessionById(sid: string): void {
  const s = sessions.get(sid);
  if (!s) return;
  entityPersistence.enqueuePut(ENTITY_KIND, sid, serializableSession(s), (_kind, _id, remote) => {
    const current = sessions.get(sid);
    if (remote && current) adoptCoreCopy(current, remote.data);
  });
}

/** Queue a delete of one session entity. */
function deleteSessionEntity(sid: string): void {
  entityPersistence.enqueueDelete(ENTITY_KIND, sid);
}

/**
 * Load every persisted session into the cache at boot. Core is the authority:
 * a stored record replaces its in-memory namesake. Returns the row count.
 */
export async function hydrateSessionsFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate(ENTITY_KIND);
  if (!rows) return 0;
  for (const row of rows) {
    notePersistedEventSeq(row.data);
    const existing = sessions.get(row.entity_id);
    const rec = sessionFromData(row.entity_id, row.data);
    if (existing) {
      Object.assign(existing, rec, {
        listeners: existing.listeners,
        activeAbort: existing.activeAbort,
      });
    } else {
      sessions.set(row.entity_id, rec);
    }
  }
  return rows.length;
}

/** Test hook: drop the cache (and seed) so hydration starts from core alone. */
export function __resetSessionCacheForTest(): void {
  sessions.clear();
  swarmRuns.clear();
  entityPersistence.resetForTest();
  eventSeq = 1;
}


function emitSse(res: Response, event: string, data: Record<string, unknown>, eventId?: number) {
  const id = String(eventId ?? eventSeq++);
  res.write(`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

function broadcastSession(session: SessionRecord, event: string, data: Record<string, unknown>) {
  const record = { id: ++eventSeq, event, data };
  session.events.push(record);
  if (session.events.length > MAX_SESSION_EVENTS) {
    session.events.splice(0, session.events.length - MAX_SESSION_EVENTS);
  }
  for (const res of session.listeners) {
    emitSse(res, event, data, record.id);
  }
}

function getGeminiClient(): GoogleGenAI {
  const apiKey = getProviderApiKey("gemini");
  if (!isConfiguredApiKey(apiKey)) {
    throw new Error("GEMINI_API_KEY is not configured. Please check Settings > LLM Settings.");
  }
  return new GoogleGenAI({
    apiKey,
    httpOptions: {
      headers: {
        "User-Agent": "aistudio-build",
      },
    },
  });
}

function getOpenRouterApiKey(): string {
  const apiKey = getProviderApiKey("openrouter");
  if (!isConfiguredApiKey(apiKey)) {
    throw new Error("OPENROUTER_API_KEY is not configured. Please add your OpenRouter API key in Settings.");
  }
  return apiKey;
}

function formatToolArgsForUi(rawArgs: string): Record<string, string> {
  try {
    const parsed = JSON.parse(rawArgs || "{}") as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      out[k] = typeof v === "string" ? v : JSON.stringify(v);
    }
    return out;
  } catch {
    return rawArgs ? { raw: rawArgs.slice(0, 160) } : {};
  }
}

export function buildAgentSystemPrompt(opts: { interactiveUi?: boolean } = {}): string {
  const todayIso = new Date().toISOString().slice(0, 10);
  const interactiveUi = opts.interactiveUi ?? process.env.DISABLE_OPENUI_PROMPT !== "true";
  const basePrompt = [
    `You are Vibe-Trading, a rigorous quantitative finance and execution research assistant. Today's date is ${todayIso} (IST / Asia/Kolkata market calendar).`,
    "",
    "You have LIVE tool access to TradeX Gateway (Dhan, Upstox, Yahoo feeds), DuckDB 500-stock Parquet Datalake analytics & Intraday Screener Backtester (`screen_universe_momentum`, `run_intraday_screener`, `backtest_intraday_screener`, `get_market_breadth`, `query_datalake_sql`, `sync_datalake_gaps`), Core Parquet Datalake history, Broker Portfolio (Dhan/Upstox holdings & positions), Live Options/Futures chains, Market News & Sentiment, Dynamic Backtest Runner, Order Proposal generator, and Uploaded User Files.",
    "",
    "MANDATORY GROUNDING RULES:",
    "1. Whenever a user asks about ANY stock/index/crypto price, trend, return, volatility, OHLCV history, fundamentals, option chain, futures, portfolio holdings, market overview, news, backtest, uploaded file (`/uploads/...`), scanning the 500-stock universe, or building/backtesting a custom intraday screener (e.g. scan till 09:45 on relative volume/gap and backtest 09:50 to 15:15), ALWAYS invoke the appropriate tool(s) FIRST before answering.",
    "2. Never say 'I do not have live market data access' when tools are available, and NEVER fabricate or give synthetic 'illustrative' prices as real market metrics.",
    "3. For Indian equities/indices (e.g., TCS, RELIANCE, HDFCBANK, NIFTY, BANKNIFTY), call `get_history`, `get_quote`, or `search_instruments` directly. For 'last 3 months' use `days: 65` (approx. 63 trading sessions) or `start_date`/`end_date` ending on today's date. For universe-wide questions across the 500-stock list, call `screen_universe_momentum`, `get_market_breadth`, `run_intraday_screener`, `backtest_intraday_screener`, or `query_datalake_sql` — and mention honestly if `has_gap` / `stale_symbols_count > 0` triggered automatic background `sync_datalake_gaps`. When `backtest_intraday_screener` returns a `run_id`, include `BacktestSummaryWidget(runId, [\"metrics\", \"equity\", \"drawdown\"])` inside an inline ```openui-lang block.",
    "4. Always cite the exact dates, prices, analytics, and data `source` returned by the tool (`gateway`, `datalake`, or `yahoo`). If a tool returns `source: \"unavailable\"`, state honestly that the upstream feed is currently unavailable and report what failed.",
    "5. Orders: NEVER execute or claim to execute a live order. If the user asks to place/stage an order, call `propose_order` to emit a guarded OrderProposal with a confirmation token for human review.",
    "6. Format your final answer concisely with clean markdown tables, exact figures, and clear caveats, and ALWAYS include an inline ```openui-lang trading widget alongside your written summary when discussing price history/changes, options, or backtests.",
  ].join("\n");
  const openUiAddendum = buildOpenUiPromptAddendum({ interactiveUi });
  return openUiAddendum ? `${basePrompt}\n\n${openUiAddendum}` : basePrompt;
}

// Seed one welcome session so the sidebar is immediately populated
const seedSessionId = "sess_welcome";
sessions.set(seedSessionId, {
  session_id: seedSessionId,
  title: "US Tech Momentum Backtest",
  manualTitle: true,
  status: "idle",
  created_at: "2026-11-24T08:14:00.000Z",
  updated_at: "2026-11-24T08:15:30.000Z",
  messages: [
    {
      message_id: "msg_seed_1",
      session_id: seedSessionId,
      role: "user",
      content: "Backtest dual-MA momentum rotation across NVDA, AAPL, MSFT, and QQQ over the past year.",
      created_at: "2026-11-24T08:14:00.000Z",
    },
    {
      message_id: "msg_seed_2",
      session_id: seedSessionId,
      role: "assistant",
      content:
        "I ran a 252-day dual moving average (`SMA_10` / `SMA_30`) momentum rotation backtest across **NVDA, AAPL, MSFT, and QQQ** with 5 bps transaction fees.\n\n- **Strategy**: Equal-weight allocation whenever fast SMA crosses above slow SMA (+0.2% hysteresis buffer).\n- **Artifacts**: Full equity curve, candlestick trade markers, Monte Carlo fan paths, walk-forward validation, Brinson attribution, and TradingView Pine Script are ready in the run report (`run_20261124_us_tech_momentum`).\n\nAsk me to inspect live NSE/BSE prices, options chains, broker holdings, news sentiment, or run a backtest.",
      created_at: "2026-11-24T08:15:30.000Z",
      metadata: { run_id: "run_20261124_us_tech_momentum", provider: "openrouter", model: OPENROUTER_DEFAULT_MODEL },
      tool_trail: [
        { tool: "get_history", status: "ok", arguments: { symbol: "NVDA", days: "252" }, elapsed_ms: 420, preview: "Loaded 252 aligned daily OHLCV bars" },
        { tool: "run_backtest", status: "ok", arguments: { codes: "[\"NVDA\",\"AAPL\",\"MSFT\",\"QQQ\"]" }, elapsed_ms: 680, preview: "Completed backtest run_20261124_us_tech_momentum" },
      ],
    },
  ],
  goal: null,
  events: [],
  listeners: new Set(),
  activeAbort: null,
});

export function listSessions() {
  return Array.from(sessions.values())
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
    .map((s) => ({
      session_id: s.session_id,
      title: s.title,
      status: s.status,
      created_at: s.created_at,
      updated_at: s.updated_at,
      last_attempt_id: s.last_attempt_id,
    }));
}

export function createSession(title = "") {
  const sid = `sess_${crypto.randomBytes(6).toString("hex")}`;
  const now = new Date().toISOString();
  const rec: SessionRecord = {
    session_id: sid,
    title: title || "New Session",
    manualTitle: Boolean(title),
    status: "idle",
    created_at: now,
    updated_at: now,
    messages: [],
    goal: null,
    events: [],
    listeners: new Set(),
    activeAbort: null,
  };
  sessions.set(sid, rec);
  persistSessionById(sid);
  return {
    session_id: rec.session_id,
    title: rec.title,
    status: rec.status,
    created_at: rec.created_at,
    updated_at: rec.updated_at,
  };
}

export function getSession(sid: string): SessionRecord | undefined {
  return sessions.get(sid);
}

export function deleteSession(sid: string) {
  const s = sessions.get(sid);
  s?.activeAbort?.abort();
  sessions.delete(sid);
  deleteSessionEntity(sid);
}

export function renameSession(sid: string, title: string) {
  const s = sessions.get(sid);
  if (!s) return false;
  s.title = title;
  s.manualTitle = true;
  s.updated_at = new Date().toISOString();
  persistSessionById(sid);
  return true;
}

export async function autoTitleSession(sid: string): Promise<string> {
  const s = sessions.get(sid);
  if (!s) return "";
  if (s.manualTitle && s.title && s.title !== "New Session") return s.title;
  const firstUser = s.messages.find((m) => m.role === "user")?.content ?? "";
  if (!firstUser) return s.title;
  try {
    let rawTitle = "";
    const titlePrompt = `Generate a concise 3-6 word title (no quotes, no markdown) for this financial trading chat prompt:\n\n${firstUser.slice(0, 400)}`;
    if (llmSettingsState.provider === "openrouter") {
      const resp = await callOpenRouterCompletion({
        baseUrl: llmSettingsState.base_url,
        apiKey: getOpenRouterApiKey(),
        model: llmSettingsState.model_name || OPENROUTER_DEFAULT_MODEL,
        messages: [{ role: "user", content: titlePrompt }],
        temperature: 0.2,
        maxTokens: 32,
        signal: AbortSignal.timeout(15_000),
      });
      rawTitle = resp.text;
    } else {
      const ai = getGeminiClient();
      const resp = await ai.models.generateContent({
        model: llmSettingsState.model_name,
        contents: titlePrompt,
      });
      rawTitle = resp.text ?? "";
    }
    const clean = rawTitle.replace(/["'`\n]/g, "").trim().slice(0, 60);
    if (clean) {
      s.title = clean;
      s.updated_at = new Date().toISOString();
    }
  } catch {
    s.title = firstUser.slice(0, 42).trim() + (firstUser.length > 42 ? "…" : "");
  }
  persistSessionById(sid);
  return s.title;
}

function ensureSession(sid: string): SessionRecord {
  let session = sessions.get(sid);
  if (!session) {
    const now = new Date().toISOString();
    session = {
      session_id: sid,
      title: "New Session",
      manualTitle: false,
      status: "idle",
      created_at: now,
      updated_at: now,
      messages: [],
      goal: null,
      events: [],
      listeners: new Set(),
      activeAbort: null,
    };
    sessions.set(sid, session);
    persistSessionById(sid);
  }
  return session;
}

export function attachSessionSse(sid: string, res: Response, afterId?: number) {
  const session = ensureSession(sid);
  res.setTimeout?.(0);
  res.setHeader("Content-Type", "text/event-stream");
  res.setHeader("Cache-Control", "no-cache");
  res.setHeader("Connection", "keep-alive");
  res.setHeader("X-Accel-Buffering", "no");
  res.flushHeaders?.();
  if (afterId !== undefined && Number.isFinite(afterId) && afterId > 0) {
    const missed = session.events.filter((e) => e.id > afterId);
    if (missed.length > 0 && session.events[0] && session.events[0].id > afterId + 1) {
      emitSse(res, "stream_reset", { reason: "replay_gap" });
    }
    for (const ev of missed) {
      emitSse(res, ev.event, ev.data, ev.id);
    }
  }
  emitSse(res, "heartbeat", { ts: Date.now() });

  session.listeners.add(res);
  const hb = setInterval(() => {
    emitSse(res, "heartbeat", { ts: Date.now() });
  }, 15_000);

  res.on("close", () => {
    clearInterval(hb);
    session.listeners.delete(res);
  });
}

export function sendSessionMessage(sid: string, content: string) {
  const session = ensureSession(sid);

  const messageId = `msg_${crypto.randomBytes(6).toString("hex")}`;
  const attemptId = `att_${crypto.randomBytes(6).toString("hex")}`;
  const now = new Date().toISOString();

  session.messages.push({
    message_id: messageId,
    session_id: sid,
    role: "user",
    content,
    created_at: now,
    linked_attempt_id: attemptId,
  });
  session.last_attempt_id = attemptId;
  session.status = "running";
  session.updated_at = now;
  recordLlmTurn();
  persistUsageCounters();
  persistSessionById(sid);

  void runAgentTurn(session, attemptId, content);

  return { message_id: messageId, attempt_id: attemptId };
}

export function cancelSessionRun(sid: string) {
  const session = sessions.get(sid);
  if (!session) return;
  if (session.activeAbort) {
    session.activeAbort.abort();
    session.activeAbort = null;
  }
  session.status = "idle";
  persistUsageCounters();
  persistSessionById(sid);
  broadcastSession(session, "attempt.cancelled", { attempt_id: session.last_attempt_id ?? "" });
}

export async function runOpenRouterOrchestrator(opts: {
  baseUrl?: string;
  apiKey: string;
  model: string;
  temperature?: number;
  reasoningEffort?: string;
  messages: OpenRouterChatMessage[];
  maxSteps?: number;
  allowProposal?: boolean;
  signal?: AbortSignal;
  ctx?: ToolExecutionContext;
  onEvent?: (event: string, data: Record<string, unknown>) => void;
}): Promise<{
  fullText: string;
  resolvedModel: string;
  totalInputTokens: number;
  totalOutputTokens: number;
  toolTrail: ToolTrailEntry[];
}> {
  const maxSteps = Math.max(1, opts.maxSteps ?? MAX_AGENT_STEPS);
  const tools = getAgentToolSpecs({ includeProposal: opts.allowProposal ?? true });
  const conversation: OpenRouterChatMessage[] = [...opts.messages];
  const toolTrail: ToolTrailEntry[] = [];
  let resolvedModel = opts.model;
  let fullText = "";
  let totalInputTokens = 0;
  let totalOutputTokens = 0;
  let hadPendingTools = false;

  for (let step = 1; step <= maxSteps; step++) {
    if (opts.signal?.aborted) break;

    if (step > 1 && hadPendingTools) {
      opts.onEvent?.("stream_reset", {});
      opts.onEvent?.("llm_waiting", { iter: step });
    }

    const res = await streamOpenRouterCompletion({
      baseUrl: opts.baseUrl,
      apiKey: opts.apiKey,
      model: resolvedModel,
      messages: conversation,
      tools,
      toolChoice: "auto",
      temperature: opts.temperature,
      reasoningEffort: opts.reasoningEffort,
      signal: opts.signal,
      onReasoningDelta: (tail) => {
        if (!opts.signal?.aborted) opts.onEvent?.("reasoning_delta", { tail });
      },
      onTextDelta: (delta) => {
        if (!opts.signal?.aborted) opts.onEvent?.("text_delta", { delta });
      },
    });

    if (opts.signal?.aborted) break;
    if (res.resolvedModel && resolvedModel === OPENROUTER_DEFAULT_MODEL) {
      resolvedModel = res.resolvedModel;
    }

    totalInputTokens += res.inputTokens;
    totalOutputTokens += res.outputTokens;
    if (res.inputTokens > 0 || res.outputTokens > 0) {
      recordLlmUsage(res.inputTokens, res.outputTokens);
      opts.onEvent?.("llm_usage", {
        iter: step,
        input_tokens: res.inputTokens,
        output_tokens: res.outputTokens,
        total_tokens: res.inputTokens + res.outputTokens,
      });
    }

    if (res.toolCalls.length === 0) {
      fullText = res.fullText;
      hadPendingTools = false;
      break;
    }

    hadPendingTools = true;
    conversation.push({
      role: "assistant",
      content: res.fullText || null,
      tool_calls: res.toolCalls,
    });

    for (const tc of res.toolCalls) {
      if (opts.signal?.aborted) break;
      const callId = tc.id || `call_${crypto.randomBytes(4).toString("hex")}`;
      const uiArgs = formatToolArgsForUi(tc.function.arguments);
      const t0 = Date.now();

      opts.onEvent?.("tool_call", {
        call_id: callId,
        tool: tc.function.name,
        arguments: uiArgs,
      });

      const execRes = await executeAgentTool(
        tc.function.name,
        tc.function.arguments,
        opts.ctx ?? {},
        { allowProposal: opts.allowProposal ?? true },
      );

      if (opts.signal?.aborted) break;
      const elapsedMs = Date.now() - t0;
      const status = execRes.ok ? "ok" : "error";

      opts.onEvent?.("tool_result", {
        call_id: callId,
        tool: tc.function.name,
        status,
        elapsed_ms: elapsedMs,
        preview: execRes.preview,
      });

      if (tc.function.name === "propose_order" && execRes.ok) {
        const proposal = execRes.data as Record<string, unknown> | null;
        if (proposal && typeof proposal.confirmation_token === "string") {
          opts.onEvent?.("order.proposal", { ...proposal });
        }
      }

      toolTrail.push({
        tool: tc.function.name,
        status,
        arguments: uiArgs,
        elapsed_ms: elapsedMs,
        preview: execRes.preview,
        call_id: callId,
        timestamp: Date.now(),
      });

      conversation.push({
        role: "tool",
        tool_call_id: callId,
        name: tc.function.name,
        content: JSON.stringify(execRes.data),
      });
    }
  }

  // If maxSteps exhausted with unresolved tool calls, ask for a final synthesis without tools
  if (!opts.signal?.aborted && hadPendingTools && !fullText) {
    opts.onEvent?.("stream_reset", {});
    opts.onEvent?.("llm_waiting", { iter: maxSteps + 1 });
    const finalRes = await streamOpenRouterCompletion({
      baseUrl: opts.baseUrl,
      apiKey: opts.apiKey,
      model: resolvedModel,
      messages: [
        ...conversation,
        {
          role: "user",
          content: "Tool budget reached. Provide your complete final quantitative answer using the verified tool outputs above.",
        },
      ],
      tools,
      toolChoice: "none",
      temperature: opts.temperature,
      reasoningEffort: opts.reasoningEffort,
      signal: opts.signal,
      onReasoningDelta: (tail) => {
        if (!opts.signal?.aborted) opts.onEvent?.("reasoning_delta", { tail });
      },
      onTextDelta: (delta) => {
        if (!opts.signal?.aborted) opts.onEvent?.("text_delta", { delta });
      },
    });
    totalInputTokens += finalRes.inputTokens;
    totalOutputTokens += finalRes.outputTokens;
    if (finalRes.inputTokens > 0 || finalRes.outputTokens > 0) {
      recordLlmUsage(finalRes.inputTokens, finalRes.outputTokens);
      opts.onEvent?.("llm_usage", {
        iter: maxSteps + 1,
        input_tokens: finalRes.inputTokens,
        output_tokens: finalRes.outputTokens,
        total_tokens: finalRes.inputTokens + finalRes.outputTokens,
      });
    }
    fullText = finalRes.fullText;
  }

  return { fullText, resolvedModel, totalInputTokens, totalOutputTokens, toolTrail };
}

async function runAgentTurn(session: SessionRecord, attemptId: string, userPrompt: string) {
  const abort = new AbortController();
  session.activeAbort = abort;
  const startedAtSec = Date.now() / 1000;
  const startMs = Date.now();
  let toolTrail: ToolTrailEntry[] = [];
  let runDir = "";

  // Small delay so EventSource connects if session was just created
  await new Promise((r) => setTimeout(r, 80));
  if (abort.signal.aborted) return;

  broadcastSession(session, "attempt.started", {
    attempt_id: attemptId,
    started_at: startedAtSec,
    provider: llmSettingsState.provider,
    model: llmSettingsState.model_name,
  });
  broadcastSession(session, "llm_waiting", { attempt_id: attemptId });

  try {
    const systemInstruction = buildAgentSystemPrompt();
    const activeProvider = llmSettingsState.provider || "openrouter";
    let model = llmSettingsState.model_name || OPENROUTER_DEFAULT_MODEL;
    if (activeProvider !== "openrouter" && !llmSettingsState.model_name.trim()) {
      throw new Error(
        "No Gemini model configured. Set GEMINI_MODEL or pick a real model in Settings > LLM Settings.",
      );
    }

    let fullText = "";

    if (activeProvider === "openrouter") {
      const apiKey = getOpenRouterApiKey();
      const chatMessages: OpenRouterChatMessage[] = [
        { role: "system", content: systemInstruction },
        ...session.messages.slice(-8, -1).map((m) => ({
          role: m.role as "user" | "assistant",
          content: m.content,
        })),
        { role: "user", content: userPrompt },
      ];

      const result = await runOpenRouterOrchestrator({
        baseUrl: llmSettingsState.base_url,
        apiKey,
        model,
        temperature: llmSettingsState.temperature,
        reasoningEffort: llmSettingsState.reasoning_effort,
        messages: chatMessages,
        maxSteps: MAX_AGENT_STEPS,
        allowProposal: true,
        signal: abort.signal,
        ctx: {
          sessionId: session.session_id,
          attemptId,
          onBacktestRun: (runId) => {
            runDir = `runs/${runId}`;
          },
        },
        onEvent: (event, data) => {
          broadcastSession(session, event, { attempt_id: attemptId, ...data });
        },
      });
      if (abort.signal.aborted) return;
      fullText = result.fullText;
      model = result.resolvedModel;
      toolTrail = result.toolTrail;
    } else {
      const ai = getGeminiClient();
      const historyTranscript = session.messages
        .slice(-8, -1)
        .map((m) => `${m.role === "user" ? "User" : "Assistant"}: ${m.content}`)
        .join("\n\n");

      const contents = [
        historyTranscript ? `Previous conversation:\n${historyTranscript}\n\n` : "",
        `Current user request:\n${userPrompt}`,
      ].join("");

      const stream = await ai.models.generateContentStream({
        model,
        contents,
        config: { systemInstruction },
      });

      let inputTokens = 0;
      let outputTokens = 0;
      for await (const chunk of stream) {
        if (abort.signal.aborted) return;
        const delta = chunk.text ?? "";
        if (delta) {
          fullText += delta;
          broadcastSession(session, "text_delta", {
            attempt_id: attemptId,
            delta,
          });
        }
        if (chunk.usageMetadata) {
          inputTokens = chunk.usageMetadata.promptTokenCount ?? inputTokens;
          outputTokens = chunk.usageMetadata.candidatesTokenCount ?? outputTokens;
          recordLlmUsage(inputTokens, outputTokens);
        }
      }
      if (inputTokens > 0 || outputTokens > 0) {
        broadcastSession(session, "llm_usage", {
          attempt_id: attemptId,
          iter: 1,
          input_tokens: inputTokens,
          output_tokens: outputTokens,
          total_tokens: inputTokens + outputTokens,
        });
      }
    }

    const resolvedRunId = runDir ? runDir.split("/").pop() : undefined;
    if (process.env.DISABLE_OPENUI_PROMPT !== "true" && !hasOpenUiFence(fullText)) {
      const autoBlock = buildAutoOpenUiBlockFromTools(toolTrail, resolvedRunId);
      if (autoBlock) {
        const suffix = fullText.trim() ? `\n\n${autoBlock}` : autoBlock;
        fullText += suffix;
        broadcastSession(session, "text_delta", {
          attempt_id: attemptId,
          delta: suffix,
        });
      }
    }

    const elapsedMs = Date.now() - startMs;
    const endedAtSec = Date.now() / 1000;
    const assistantMsgId = `msg_${crypto.randomBytes(6).toString("hex")}`;
    session.messages.push({
      message_id: assistantMsgId,
      session_id: session.session_id,
      role: "assistant",
      content: fullText,
      created_at: new Date().toISOString(),
      linked_attempt_id: attemptId,
      metadata: {
        provider: llmSettingsState.provider,
        model,
        run_id: resolvedRunId,
      },
      tool_trail: toolTrail.length > 0 ? toolTrail : undefined,
    });
    session.status = "idle";
    session.activeAbort = null;
    session.updated_at = new Date().toISOString();
    persistUsageCounters();
    persistSessionById(session.session_id);

    broadcastSession(session, "attempt.completed", {
      attempt_id: attemptId,
      started_at: startedAtSec,
      ended_at: endedAtSec,
      elapsed_ms: elapsedMs,
      summary: fullText,
      run_dir: runDir || undefined,
      provider: llmSettingsState.provider,
      model,
      reasoning_effort: llmSettingsState.reasoning_effort,
    });
    broadcastSession(session, "done", { attempt_id: attemptId });
  } catch (err) {
    if (abort.signal.aborted) return;
    session.status = "idle";
    session.activeAbort = null;
    persistUsageCounters();
    const message = err instanceof Error ? err.message : String(err);
    broadcastSession(session, "attempt.failed", {
      attempt_id: attemptId,
      error: message,
      message,
    });
  }
}

// --- Swarm Runs ---

export function listSwarmRuns() {
  return Array.from(swarmRuns.values())
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
    .map((r) => ({
      id: r.id,
      preset_name: r.preset_name,
      status: r.status,
      created_at: r.created_at,
      task_count: r.tasks.length,
      completed_count: r.tasks.filter((t) => t.status === "completed").length,
    }));
}

export function getSwarmRun(id: string) {
  const r = swarmRuns.get(id);
  if (!r) return null;
  return {
    id: r.id,
    preset_name: r.preset_name,
    user_vars: r.user_vars,
    status: r.status,
    created_at: r.created_at,
    tasks: r.tasks,
  };
}

export function createSwarmRun(presetName: string, userVars: Record<string, string>) {
  const preset = SWARM_PRESETS.find((p) => p.name === presetName) ?? SWARM_PRESETS[0];
  const id = `swarm_${crypto.randomBytes(5).toString("hex")}`;
  const rec: SwarmRunRecord = {
    id,
    preset_name: preset.name,
    user_vars: userVars,
    status: "running",
    created_at: new Date().toISOString(),
    tasks: [
      { id: "t1", agent: "Quant Analyst", role: "Data & Factor Signals", status: "pending", output: "" },
      { id: "t2", agent: "Portfolio Strategist", role: "Positioning & Thesis", status: "pending", output: "" },
      { id: "t3", agent: "Risk Officer", role: "Stress Testing & Guardrails", status: "pending", output: "" },
    ],
    events: [],
    listeners: new Set(),
  };
  swarmRuns.set(id, rec);
  persistSwarmRun(rec);
  void executeSwarmRun(rec, preset.title);
  return { id: rec.id, status: rec.status };
}

function broadcastSwarm(run: SwarmRunRecord, event: string, data: Record<string, unknown>) {
  run.events.push({ type: event, data });
  for (const res of run.listeners) emitSse(res, event, data);
}

// --- swarm persistence (spec 0007 P3) -------------------------------------
const SWARM_ENTITY_KIND = "swarm_run";

function serializableSwarmRun(run: SwarmRunRecord): Record<string, unknown> {
  return {
    id: run.id,
    preset_name: run.preset_name,
    user_vars: run.user_vars,
    status: run.status,
    created_at: run.created_at,
    tasks: run.tasks,
    events: run.events,
  };
}

function swarmFromData(entityId: string, data: Record<string, unknown>): SwarmRunRecord {
  const rawStatus = typeof data.status === "string" ? data.status : "failed";
  return {
    id: entityId,
    preset_name: typeof data.preset_name === "string" ? data.preset_name : "",
    user_vars: (data.user_vars && typeof data.user_vars === "object" ? data.user_vars : {}) as Record<
      string,
      string
    >,
    // A restarted process owns no running execution: stored "running" died
    // with the old process and is resumable as failed.
    status: (rawStatus === "running" ? "failed" : rawStatus) as SwarmRunRecord["status"],
    created_at: typeof data.created_at === "string" ? data.created_at : new Date().toISOString(),
    tasks: Array.isArray(data.tasks) ? (data.tasks as SwarmRunRecord["tasks"]) : [],
    events: Array.isArray(data.events) ? (data.events as SwarmRunRecord["events"]) : [],
    listeners: new Set(),
  };
}

function adoptSwarmCopy(run: SwarmRunRecord, data: Record<string, unknown>): void {
  const fresh = swarmFromData(run.id, data);
  Object.assign(run, fresh, { listeners: run.listeners });
}

export function persistSwarmRun(run: SwarmRunRecord): void {
  entityPersistence.enqueuePut(SWARM_ENTITY_KIND, run.id, serializableSwarmRun(run), (_kind, id, remote) => {
    const current = swarmRuns.get(id);
    if (remote && current) adoptSwarmCopy(current, remote.data);
  });
}

/** Load persisted swarm runs into the cache. Returns the row count. */
export async function hydrateSwarmRunsFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate(SWARM_ENTITY_KIND);
  if (!rows) return 0;
  for (const row of rows) {
    const existing = swarmRuns.get(row.entity_id);
    const rec = swarmFromData(row.entity_id, row.data);
    if (existing) {
      Object.assign(existing, rec, { listeners: existing.listeners });
    } else {
      swarmRuns.set(row.entity_id, rec);
    }
    if (rec.status === "failed" && row.data.status === "running") {
      persistSwarmRun(rec);
    }
  }
  return rows.length;
}

/**
 * Resume a finished/interrupted run in place: completed tasks keep their
 * output, everything else resets to pending and re-executes.
 */
export function resumeSwarmRun(id: string) {
  const run = swarmRuns.get(id);
  if (!run || run.status === "running") return null;
  for (const task of run.tasks) {
    if (task.status !== "completed") {
      task.status = "pending";
      task.output = "";
    }
  }
  run.status = "running";
  persistSwarmRun(run);
  const preset = SWARM_PRESETS.find((p) => p.name === run.preset_name);
  void executeSwarmRun(run, preset?.title ?? run.preset_name);
  return { id: run.id, status: run.status };
}

async function runOpenRouterSwarmTask(opts: {
  baseUrl?: string;
  apiKey: string;
  model: string;
  temperature?: number;
  prompt: string;
  isCancelled: () => boolean;
}): Promise<string> {
  const readOnlyTools = getAgentToolSpecs({ includeProposal: false });
  const conversation: OpenRouterChatMessage[] = [
    {
      role: "system",
      content:
        "You are a specialist quant researcher inside a multi-agent Swarm. Use your read-only market/portfolio/fundamentals/backtest tools to ground every number you cite. Never fabricate live data.",
    },
    { role: "user", content: opts.prompt },
  ];

  let activeModel = opts.model;
  for (let step = 1; step <= MAX_SWARM_STEPS; step++) {
    if (opts.isCancelled()) return "";
    const resp = await callOpenRouterCompletion({
      baseUrl: opts.baseUrl,
      apiKey: opts.apiKey,
      model: activeModel,
      messages: conversation,
      tools: readOnlyTools,
      toolChoice: "auto",
      temperature: opts.temperature,
    });
    if (resp.resolvedModel && activeModel === OPENROUTER_DEFAULT_MODEL) {
      activeModel = resp.resolvedModel;
    }
    if (resp.toolCalls.length === 0) {
      return resp.text.trim();
    }
    conversation.push({
      role: "assistant",
      content: resp.text || null,
      tool_calls: resp.toolCalls,
    });
    for (const tc of resp.toolCalls) {
      const execRes = await executeAgentTool(
        tc.function.name,
        tc.function.arguments,
        {},
        { allowProposal: false },
      );
      conversation.push({
        role: "tool",
        tool_call_id: tc.id,
        name: tc.function.name,
        content: JSON.stringify(execRes.data),
      });
    }
  }

  const finalResp = await callOpenRouterCompletion({
    baseUrl: opts.baseUrl,
    apiKey: opts.apiKey,
    model: activeModel,
    messages: [
      ...conversation,
      { role: "user", content: "Summarize your section in ~150 words using the tool data above." },
    ],
    tools: readOnlyTools,
    toolChoice: "none",
    temperature: opts.temperature,
  });
  return finalResp.text.trim();
}

async function executeSwarmRun(run: SwarmRunRecord, title: string) {
  const emit = (type: string, payload: Record<string, unknown>) =>
    broadcastSwarm(run, "swarm.event", { run_id: run.id, type, ...payload });

  try {
    const useOpenRouter = llmSettingsState.provider === "openrouter";
    const openRouterKey = useOpenRouter ? getOpenRouterApiKey() : "";
    const ai = useOpenRouter ? null : getGeminiClient();
    const varsStr = JSON.stringify(run.user_vars);
    let priorNotes = "";

    for (const task of run.tasks) {
      if (run.status === "cancelled") return;
      if (task.status === "completed") {
        priorNotes += `\n### ${task.agent}\n${task.output}\n`;
        continue;
      }
      task.status = "running";
      task.output = "";
      emit("task_started", { task_id: task.id, agent: task.agent, role: task.role });
      persistSwarmRun(run);

      const swarmPrompt = `Swarm Workflow: ${title}\nInputs: ${varsStr}\nYour role: ${task.agent} (${task.role}).\n${priorNotes ? `Previous team notes:\n${priorNotes}\n` : ""}Query relevant tools for live data and write a crisp, high-signal 150-word quantitative brief for your section.`;
      if (useOpenRouter) {
        task.output = await runOpenRouterSwarmTask({
          baseUrl: llmSettingsState.base_url,
          apiKey: openRouterKey,
          model: llmSettingsState.model_name || OPENROUTER_DEFAULT_MODEL,
          temperature: llmSettingsState.temperature,
          prompt: swarmPrompt,
          isCancelled: () => run.status === "cancelled",
        });
      } else {
        const resp = await ai!.models.generateContent({
          model: llmSettingsState.model_name,
          contents: swarmPrompt,
        });
        task.output = (resp.text ?? "").trim();
      }
      task.status = "completed";
      priorNotes += `\n### ${task.agent}\n${task.output}\n`;
      emit("task_completed", { task_id: task.id, agent: task.agent, output: task.output });
      persistSwarmRun(run);
    }

    run.status = "completed";
    emit("run_completed", { status: "completed", tasks: run.tasks });
    broadcastSwarm(run, "done", { status: "completed" });
    persistSwarmRun(run);
  } catch (err) {
    run.status = "failed";
    const message = err instanceof Error ? err.message : String(err);
    emit("run_failed", { status: "failed", error: message });
    broadcastSwarm(run, "done", { status: "failed", error: message });
    persistSwarmRun(run);
  } finally {
    for (const res of run.listeners) res.end();
    run.listeners.clear();
  }
}

export function attachSwarmSse(id: string, res: Response) {
  const run = swarmRuns.get(id);
  res.setTimeout?.(0);
  res.setHeader("Content-Type", "text/event-stream");
  res.setHeader("Cache-Control", "no-cache");
  res.setHeader("Connection", "keep-alive");
  res.setHeader("X-Accel-Buffering", "no");
  if (!run) {
    emitSse(res, "done", { status: "not_found" });
    res.end();
    return;
  }
  for (const ev of run.events) emitSse(res, ev.type, ev.data);
  if (run.status !== "running") {
    res.end();
    return;
  }
  run.listeners.add(res);
  res.on("close", () => run.listeners.delete(res));
}

export function cancelSwarmRun(id: string) {
  const run = swarmRuns.get(id);
  if (run && run.status === "running") {
    run.status = "cancelled";
    broadcastSwarm(run, "done", { status: "cancelled" });
    persistSwarmRun(run);
    for (const res of run.listeners) res.end();
    run.listeners.clear();
  }
}
