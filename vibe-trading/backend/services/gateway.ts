/**
 * Thin client for the TradeX gateway (127.0.0.1:8100) — the app's primary
 * market data and broker plane. Quotes, history, fundamentals, option chains,
 * futures, expired derivatives, instrument directory and news all go through here,
 * including `YH:` proxied ids and `IDX:` index ids.
 *
 * Every helper returns the parsed payload or `null` — a null means "this id
 * has no answer right now", never a thrown error. Responses are cached per
 * helper with a short TTL because the gateway caches upstream too; callers are
 * UI and chat request paths.
 */
import { getGatewayApiKey, getGatewayUrl } from "./config.ts";
import { gatewayHealthSchema } from "../../shared/schemas.ts";

export interface GatewayQuotePayload {
  instrument: string;
  ltp: number | null;
  bid: number | null;
  ask: number | null;
  volume: number | null;
  oi: number | null;
  /** The broker's own previous session close; null when it does not publish one. */
  prev_close?: number | null;
  ohlc: { open: number; high: number; low: number; close: number } | null;
  ts: number | null;
  broker: string;
}

export interface GatewayBar {
  /**
   * Broker candles are epoch milliseconds stamped at IST session midnight; the
   * gateway's proxied (`YH:`) daily bars arrive as ISO strings with an explicit
   * offset (`2026-12-01T00:00:00+00:00`). Both shapes are accepted.
   */
  t: number | string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
}

export interface GatewayHistoryPayload {
  instrument: string;
  timeframe: string;
  source: string;
  broker: string | null;
  bars: GatewayBar[];
  coverage: {
    from: string;
    to: string;
    requested: number;
    returned: number;
    complete: boolean;
    // Additive gateway field: true when the 5000-bar cap dropped older bars.
    truncated?: boolean;
  };
}

export interface GatewayNewsItem {
  id?: string | null;
  heading?: string;
  article_link?: string;
  publisher?: string | null;
  published_time?: number | null;
  related_tickers?: string[];
  instruments?: string[];
}

export interface GatewayFundamentalsPayload {
  instrument: string;
  as_of?: string;
  source?: string;
  fields: Record<string, unknown>;
  coverage?: Record<string, unknown>;
  degraded?: boolean;
  cached?: boolean;
}

export interface GatewayChainPayload {
  underlying: string;
  expiry: string | null;
  expiries: string[];
  reference_price: number | null;
  strikes: Array<Record<string, unknown>>;
  broker?: string;
  cached?: boolean;
  live?: boolean;
}

export interface GatewayDepthPayload {
  instrument: string;
  requested_levels: number;
  delivered_levels: number;
  /** Broker book levels as [price, quantity] pairs. */
  bids: Array<[number, number]>;
  asks: Array<[number, number]>;
  ts: number | null;
  broker?: string;
  source?: string;
  degraded?: boolean;
}

export interface GatewayHealthStatus {
  reachable: boolean;
  status: string;
  ready: boolean;
  brokers?: Array<Record<string, unknown>>;
  feed?: Record<string, unknown>;
  error?: string;
}

export interface GatewayBrokersPayload {
  brokers: Array<Record<string, unknown>>;
  primaries?: Record<string, unknown>;
}

export interface GatewayInstrumentMatch {
  instrument_id?: string;
  symbol?: string;
  exchange?: string;
  name?: string;
  asset_class?: string;
  [key: string]: unknown;
}

export interface GatewayInstrumentResolution {
  instrument_id?: string;
  tick_size?: number | null;
  per_broker?: Record<string, string | null>;
  [key: string]: unknown;
}

export interface GatewayHistoryBatchRequestItem {
  instrument_id: string;
  timeframe?: string;
  from?: string;
  to?: string;
  broker?: string;
  fill_gaps?: boolean;
}

export type GatewayHistoryBatchItem =
  | GatewayHistoryPayload
  | { instrument_id?: string; error: { code?: string; message?: string } };

const TIMEOUT_MS = 4000;
/**
 * A gateway miss is cached for this long. The gateway cools a capability after
 * each broker read (503 + retry_after), and re-probing on every UI poll keeps
 * it cold, so the miss is remembered briefly — clamped, because a reported
 * retry_after can be minutes.
 */
export const NEGATIVE_MISS_TTL_MS = 15_000;

const cache = new Map<string, { at: number; ttl: number; value: unknown; meta?: GatewayCallOutcome }>();

export interface GatewayCallOutcome {
  reached: boolean;
  status?: number;
  code?: string;
  message?: string;
}

export function resetGatewayCache(): void {
  cache.clear();
}

function cooldownMs(body: unknown): number {
  const retryAfter = isRecord(body) && isRecord(body.error) ? Number(body.error.retry_after) : NaN;
  const ms = Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter * 1000 : 5_000;
  return Math.min(ms, NEGATIVE_MISS_TTL_MS);
}

/**
 * Index aliases the app accepts for an Indian benchmark, resolved before any
 * other symbol shape.
 */
export const INDIAN_INDEX_ALIASES: Record<string, string> = {
  NIFTY: "^NSEI",
  NIFTY50: "^NSEI",
  "NIFTY 50": "^NSEI",
  NSEI: "^NSEI",
  SENSEX: "^BSESN",
  BSESN: "^BSESN",
  BSE30: "^BSESN",
  BANKNIFTY: "^NSEBANK",
  NIFTYBANK: "^NSEBANK",
  "NIFTY BANK": "^NSEBANK",
  INDIAVIX: "^INDIAVIX",
  "INDIA VIX": "^INDIAVIX",
  "NIFTY IT": "^CNXIT",
  "NIFTY PHARMA": "^CNXPHARMA",
  "NIFTY AUTO": "^CNXAUTO",
  "NIFTY FMCG": "^CNXFMCG",
  "NIFTY METAL": "^CNXMETAL",
  "NIFTY ENERGY": "^CNXENERGY",
  "NIFTY REALTY": "^CNXREALTY",
};

/** Ticker roots that are definitely not Indian equities, so `.NS` must not be appended. */
export const KNOWN_NON_INDIAN_ROOTS = new Set([
  "AAPL", "MSFT", "NVDA", "GOOGL", "GOOG", "AMZN", "META", "TSLA", "SPY", "QQQ", "DIA", "IWM",
  "TLT", "GLD", "SLV", "XLK", "XLF", "XLV", "XLE", "XLY", "XLI", "XLP", "VOO", "VTI",
  "AMD", "AVGO", "NFLX", "JPM", "UNH", "XOM", "BRK-B", "ORCL", "CRM", "INTC",
]);

export function yahooSymbol(symbol: string): string {
  const s = symbol.trim().toUpperCase();
  if (INDIAN_INDEX_ALIASES[s]) return INDIAN_INDEX_ALIASES[s];
  if (s.endsWith("/USDT")) return `${s.replace("/USDT", "")}-USD`;
  if (s.endsWith(".SH")) return s.replace(".SH", ".SS");
  if (!s.startsWith("^") && !s.includes(".") && !s.includes("=") && !s.includes("-") && !s.includes("/") && !KNOWN_NON_INDIAN_ROOTS.has(s) && !/^\d{6}$/.test(s)) {
    return `${s}.NS`;
  }
  return s;
}

export const GATEWAY_INDEX_IDS: Record<string, string> = {
  "^NSEI": "IDX:NIFTY",
  "^NSEBANK": "IDX:BANKNIFTY",
  "^BSESN": "IDX:SENSEX",
  "^INDIAVIX": "IDX:INDIA VIX",
  "^CNXIT": "IDX:NIFTY IT",
  "^CNXPHARMA": "IDX:NIFTY PHARMA",
  "^CNXAUTO": "IDX:NIFTY AUTO",
  "^CNXFMCG": "IDX:NIFTY FMCG",
  "^CNXMETAL": "IDX:NIFTY METAL",
  "^CNXENERGY": "IDX:NIFTY ENERGY",
  "^CNXREALTY": "IDX:NIFTY REALTY",
};

/** Canonical gateway instrument id for an Indian equity/F&O token, or null. */
export function gatewaySymbol(raw: string): string | null {
  const s = raw.trim().toUpperCase();
  if (!s) return null;
  if (/^(NSE|BSE):[A-Z0-9.\-&]+$/i.test(s)) {
    return s.replace(/\.(NS|BO)$/i, "");
  }
  if (/^[A-Z]{2,4}:[A-Z0-9.\-|]+$/i.test(s)) return s;
  if (s.endsWith(".NS")) return `NSE:${s.slice(0, -3)}`;
  if (s.endsWith(".BO")) return `BSE:${s.slice(0, -3)}`;
  if (/^[A-Z][A-Z0-9]*$/.test(s)) return `NSE:${s}`;
  return null;
}

/** `IDX:` instrument id for an Indian index token (alias or Yahoo symbol), or null. */
export function gatewayIndexId(raw: string): string | null {
  const s = raw.trim().toUpperCase();
  if (!s) return null;
  if (s.startsWith("IDX:")) return s;
  return GATEWAY_INDEX_IDS[s] ?? GATEWAY_INDEX_IDS[yahooSymbol(s)] ?? null;
}

export function gatewayYahooSymbol(raw: string): string | null {
  const s = raw.trim().toUpperCase();
  if (!s) return null;
  if (s.startsWith("YH:")) return s;
  const y = yahooSymbol(s);
  return y ? `YH:${y}` : null;
}

export function gatewaySourceLabel(id: string): "gateway" | "yahoo" {
  return id.startsWith("YH:") ? "yahoo" : "gateway";
}

const MAX_BODY_BYTES = 8_000_000;

function errorEnvelope(json: unknown): { code?: string; message?: string } {
  const rec = isRecord(json) ? json : null;
  const error = rec && isRecord(rec.error) ? rec.error : null;
  const code = typeof error?.code === "string" && error.code ? error.code : undefined;
  const message = typeof error?.message === "string" && error.message ? error.message : undefined;
  return { code, message };
}

export const YAHOO_UNAVAILABLE_MESSAGE = "Yahoo is unavailable";

export function gatewayFailureMessage(instrumentId: string, outcome: GatewayCallOutcome): string {
  if (gatewaySourceLabel(instrumentId) === "yahoo") return YAHOO_UNAVAILABLE_MESSAGE;
  if (!outcome.reached) return "the TradeX gateway could not be reached";
  return outcome.message ?? "the gateway did not answer this read";
}

async function readParsedJson(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text || text.length > MAX_BODY_BYTES) return null;
  return JSON.parse(text) as unknown;
}

async function gwRequest<T = Record<string, unknown>>(
  method: "GET" | "POST",
  path: string,
  opts: {
    body?: unknown;
    ttlMs: number;
    timeoutMs?: number;
    ignoreCache?: boolean;
    outcome?: GatewayCallOutcome;
    cacheKey?: string;
    allowArray?: boolean;
  },
): Promise<T | null> {
  const {
    body,
    ttlMs,
    timeoutMs = TIMEOUT_MS,
    ignoreCache = false,
    outcome,
    cacheKey = method === "GET" ? path : `${method}:${path}:${JSON.stringify(body ?? {})}`,
    allowArray = false,
  } = opts;
  const note = (meta: GatewayCallOutcome) => {
    if (outcome) Object.assign(outcome, meta);
    return meta;
  };
  const hit = cache.get(cacheKey);
  if (!ignoreCache && hit && Date.now() - hit.at < hit.ttl) {
    if (hit.meta) note(hit.meta);
    return (hit.value as T | null) ?? null;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let reached = false;
  let status: number | undefined;
  try {
    const headers: Record<string, string> = {};
    const key = getGatewayApiKey();
    if (key) headers["x-api-key"] = key;
    if (method === "POST") headers["content-type"] = "application/json";
    const base = getGatewayUrl();
    const res = await fetch(`${base}${path}`, {
      method,
      signal: controller.signal,
      headers,
      body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
    });
    reached = true;
    status = res.status;
    if (!res.ok) {
      const envelope = errorEnvelope(await readParsedJson(res));
      cache.set(cacheKey, {
        at: Date.now(),
        ttl: NEGATIVE_MISS_TTL_MS,
        value: null,
        meta: note({ reached, status, ...envelope }),
      });
      return null;
    }
    const parsed = await readParsedJson(res);
    const validShape = allowArray
      ? Array.isArray(parsed) || isRecord(parsed)
      : isRecord(parsed);
    if (!validShape) {
      cache.set(cacheKey, { at: Date.now(), ttl: NEGATIVE_MISS_TTL_MS, value: null, meta: note({ reached, status }) });
      return null;
    }
    if (isRecord(parsed) && isRecord(parsed.error)) {
      cache.set(cacheKey, {
        at: Date.now(),
        ttl: cooldownMs(parsed),
        value: null,
        meta: note({ reached, status, ...errorEnvelope(parsed) }),
      });
      return null;
    }
    cache.set(cacheKey, { at: Date.now(), ttl: ttlMs, value: parsed, meta: note({ reached, status }) });
    return parsed as T;
  } catch {
    cache.set(cacheKey, { at: Date.now(), ttl: NEGATIVE_MISS_TTL_MS, value: null, meta: note({ reached, status }) });
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function gwFetch(
  path: string,
  ttlMs: number,
  timeoutMs = TIMEOUT_MS,
  ignoreCache = false,
  outcome?: GatewayCallOutcome,
): Promise<Record<string, unknown> | null> {
  return gwRequest<Record<string, unknown>>("GET", path, {
    ttlMs,
    timeoutMs,
    ignoreCache,
    outcome,
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isUnsupportedBatchEndpoint(outcome: GatewayCallOutcome): boolean {
  return outcome.reached && (outcome.status === 404 || outcome.status === 405 || outcome.status === 501);
}

/** Health check for `GET /v1/health`. Never caches errors and reports reachability. */
export async function gatewayHealth(timeoutMs = 2000): Promise<GatewayHealthStatus> {
  const outcome: GatewayCallOutcome = { reached: false };
  const json = await gwRequest<Record<string, unknown>>("GET", "/v1/health", {
    ttlMs: 0,
    timeoutMs,
    ignoreCache: true,
    outcome,
  });
  if (!json) {
    return {
      reachable: outcome.reached,
      status: outcome.reached ? "degraded" : "unreachable",
      ready: false,
      error: outcome.message,
    };
  }
  const parsed = gatewayHealthSchema.safeParse(json);
  if (!parsed.success) {
    return {
      reachable: true,
      status: "degraded",
      ready: false,
      error: "gateway health contract violation",
    };
  }
  return {
    reachable: true,
    status: typeof parsed.data.status === "string" ? parsed.data.status : parsed.data.ready ? "ok" : "degraded",
    ready: Boolean(parsed.data.ready),
    brokers: parsed.data.brokers as Array<Record<string, unknown>> | undefined,
    feed: parsed.data.feed as Record<string, unknown> | undefined,
  };
}

/** Connected broker adapters & configured primaries via `GET /v1/brokers`. */
export async function gatewayBrokers(timeoutMs = 2500): Promise<GatewayBrokersPayload | null> {
  const json = await gwFetch("/v1/brokers", 15_000, timeoutMs);
  if (!isRecord(json) || !Array.isArray(json.brokers)) return null;
  return {
    brokers: json.brokers as Array<Record<string, unknown>>,
    primaries: isRecord(json.primaries) ? json.primaries : undefined,
  };
}

/** Quote for an explicit instrument id — broker (`NSE:`), index (`IDX:`) or proxied (`YH:`). */
export async function gatewayQuoteById(
  instrumentId: string,
  outcome?: GatewayCallOutcome,
): Promise<GatewayQuotePayload | null> {
  const json = await gwFetch(`/v1/quote/${encodeURIComponent(instrumentId)}`, 30_000, TIMEOUT_MS, false, outcome);
  return isRecord(json) && typeof json.instrument === "string" && "ltp" in json
    ? (json as unknown as GatewayQuotePayload)
    : null;
}

/** Batch quotes (`POST /v1/quotes`) with automatic fallback to single calls if unsupported. */
export async function gatewayQuotesBatch(
  instrumentIds: string[],
  opts: { broker?: string; timeoutMs?: number; outcome?: GatewayCallOutcome } = {},
): Promise<{
  quotes: Record<string, GatewayQuotePayload>;
  errors: Record<string, { code?: string; message?: string }>;
}> {
  const uniqueIds = Array.from(new Set(instrumentIds.map((s) => s.trim()).filter(Boolean)));
  if (!uniqueIds.length) return { quotes: {}, errors: {} };

  const localOutcome: GatewayCallOutcome = { reached: false };
  const query = opts.broker ? `?broker=${encodeURIComponent(opts.broker)}` : "";
  const json = await gwRequest<Record<string, unknown>>("POST", `/v1/quotes${query}`, {
    body: { instruments: uniqueIds.slice(0, 500) },
    ttlMs: 15_000,
    timeoutMs: opts.timeoutMs ?? 8_000,
    outcome: localOutcome,
  });
  if (opts.outcome) Object.assign(opts.outcome, localOutcome);

  if (isRecord(json) && isRecord(json.quotes)) {
    const quotes: Record<string, GatewayQuotePayload> = {};
    for (const [key, val] of Object.entries(json.quotes)) {
      if (isRecord(val) && "ltp" in val) {
        quotes[key] = val as unknown as GatewayQuotePayload;
      }
    }
    const errors: Record<string, { code?: string; message?: string }> = {};
    if (isRecord(json.errors)) {
      for (const [key, val] of Object.entries(json.errors)) {
        if (isRecord(val)) {
          errors[key] = {
            code: typeof val.code === "string" ? val.code : undefined,
            message: typeof val.message === "string" ? val.message : undefined,
          };
        }
      }
    }
    return { quotes, errors };
  }

  if (isUnsupportedBatchEndpoint(localOutcome)) {
    const quotes: Record<string, GatewayQuotePayload> = {};
    const errors: Record<string, { code?: string; message?: string }> = {};
    await Promise.all(
      uniqueIds.map(async (id) => {
        const callOutcome: GatewayCallOutcome = { reached: false };
        const q = await gatewayQuoteById(id, callOutcome);
        if (q) quotes[id] = q;
        else errors[id] = { code: callOutcome.code, message: callOutcome.message };
      }),
    );
    return { quotes, errors };
  }

  return { quotes: {}, errors: {} };
}

/** Broker-id quote. Use `gatewayQuoteById` for an `IDX:` or `YH:` id. */
export async function gatewayQuote(symbol: string): Promise<GatewayQuotePayload | null> {
  const iid = gatewaySymbol(symbol);
  if (!iid) return null;
  return await gatewayQuoteById(iid);
}

/** History for an explicit instrument id, in the client's existing query shape. */
export async function gatewayHistoryById(
  instrumentId: string,
  timeframe = "1d",
  from?: string,
  to?: string,
  outcome?: GatewayCallOutcome,
): Promise<GatewayHistoryPayload | null> {
  const params = new URLSearchParams({ timeframe });
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const json = await gwFetch(
    `/v1/history/${encodeURIComponent(instrumentId)}?${params.toString()}`,
    300_000,
    25_000,
    false,
    outcome,
  );
  return isRecord(json) && Array.isArray(json.bars)
    ? (json as unknown as GatewayHistoryPayload)
    : null;
}

/** Batch history (`POST /v1/history/batch`) chunked in 200-request slices with single-call fallback. */
export async function gatewayHistoryBatch(
  requests: GatewayHistoryBatchRequestItem[],
  opts: { fillGaps?: boolean; timeoutMs?: number; outcome?: GatewayCallOutcome } = {},
): Promise<GatewayHistoryBatchItem[]> {
  if (!requests.length) return [];
  const CHUNK_SIZE = 200;
  const chunks: GatewayHistoryBatchRequestItem[][] = [];
  for (let i = 0; i < requests.length; i += CHUNK_SIZE) {
    chunks.push(requests.slice(i, i + CHUNK_SIZE));
  }

  const runChunk = async (sliced: GatewayHistoryBatchRequestItem[]): Promise<GatewayHistoryBatchItem[]> => {
    const localOutcome: GatewayCallOutcome = { reached: false };
    const payload = await gwRequest<unknown>("POST", "/v1/history/batch", {
      body: { requests: sliced, fill_gaps: Boolean(opts.fillGaps) },
      ttlMs: 60_000,
      timeoutMs: opts.timeoutMs ?? 25_000,
      outcome: localOutcome,
      allowArray: true,
    });
    if (opts.outcome) Object.assign(opts.outcome, localOutcome);

    if (Array.isArray(payload)) {
      return payload as GatewayHistoryBatchItem[];
    }

    if (isUnsupportedBatchEndpoint(localOutcome)) {
      return await Promise.all(
        sliced.map(async (req) => {
          const callOutcome: GatewayCallOutcome = { reached: false };
          const single = await gatewayHistoryById(
            req.instrument_id,
            req.timeframe ?? "1d",
            req.from,
            req.to,
            callOutcome,
          );
          if (single) return single;
          return {
            instrument_id: req.instrument_id,
            error: {
              code: callOutcome.code ?? "history_unavailable",
              message: callOutcome.message ?? "history unavailable",
            },
          };
        }),
      );
    }

    return [];
  };

  if (chunks.length === 1) {
    return await runChunk(chunks[0]);
  }
  const results = await Promise.all(chunks.map((c) => runChunk(c)));
  return results.flat();
}

/** Broker-id history. Use `gatewayHistoryById` for an `IDX:` or `YH:` id. */
export async function gatewayHistory(
  symbol: string,
  timeframe = "1d",
  from?: string,
  to?: string,
): Promise<GatewayHistoryPayload | null> {
  const iid = gatewaySymbol(symbol);
  if (!iid) return null;
  return await gatewayHistoryById(iid, timeframe, from, to);
}

/**
 * News for a set of instrument ids. Callers pass either broker ids (`NSE:`) or
 * proxied Yahoo ids (`YH:`) — the gateway rejects mixed families (400).
 */
export async function gatewayNews(
  symbols: string[],
  pageSize = 10,
  outcome?: GatewayCallOutcome,
): Promise<{ items: GatewayNewsItem[]; broker?: string } | null> {
  const resolved = symbols
    .map((symbol) => gatewaySymbol(symbol) ?? gatewayYahooSymbol(symbol))
    .filter((id): id is string => id !== null);
  const iids = Array.from(new Set(resolved));
  if (!iids.length) return null;
  const page = Math.min(Math.max(pageSize, 1), 50);
  const json = await gwFetch(
    `/v1/news?instruments=${encodeURIComponent(iids.join(","))}&page_size=${page}`,
    300_000,
    TIMEOUT_MS,
    false,
    outcome,
  );
  return isRecord(json) && Array.isArray(json.items)
    ? ({ items: json.items as GatewayNewsItem[], broker: json.broker as string | undefined })
    : null;
}

export interface BrokerAccount {
  balance: number | null;
  equity: number | null;
  margin: number | null;
}

export interface BrokerPositionRow {
  instrument: string | null;
  symbol: string | null;
  name?: string | null;
  quantity: number;
  avg_price?: number | null;
  ltp?: number | null;
  market_value?: number | null;
  unrealized_pnl?: number | null;
  pnl_pct?: number | null;
  priced?: boolean;
}

export interface BrokerBlock {
  broker: string;
  currency?: string | null;
  account?: BrokerAccount | null;
  holdings?: BrokerPositionRow[];
  positions?: BrokerPositionRow[];
  error?: string;
}

export interface BrokerPortfolio {
  ts: number | null;
  brokers: BrokerBlock[];
}

export async function gatewayPortfolio(
  opts: { forceRefresh?: boolean } = {},
  outcome?: GatewayCallOutcome,
): Promise<BrokerPortfolio | null> {
  const json = await gwFetch("/v1/portfolio", 0, TIMEOUT_MS, Boolean(opts.forceRefresh), outcome);
  return isRecord(json) && Array.isArray(json.brokers)
    ? (json as unknown as BrokerPortfolio)
    : null;
}

export async function gatewayFundamentals(
  symbol: string,
  timeoutMs = TIMEOUT_MS,
): Promise<GatewayFundamentalsPayload | null> {
  const iid = gatewaySymbol(symbol);
  if (!iid) return null;
  const json = await gwFetch(`/v1/fundamentals/${encodeURIComponent(iid)}`, 300_000, timeoutMs);
  return isRecord(json) && isRecord(json.fields)
    ? (json as unknown as GatewayFundamentalsPayload)
    : null;
}

/** Batch fundamentals (`POST /v1/fundamentals/batch`) with fallback to single reads. */
export async function gatewayFundamentalsBatch(
  symbols: string[],
  opts: { fields?: string; source?: string; timeoutMs?: number; outcome?: GatewayCallOutcome } = {},
): Promise<{
  items: Array<GatewayFundamentalsPayload | { instrument: string; error: Record<string, unknown> }>;
} | null> {
  const ids = Array.from(
    new Set(symbols.map((s) => gatewaySymbol(s)).filter((id): id is string => id !== null)),
  );
  if (!ids.length) return { items: [] };

  const localOutcome: GatewayCallOutcome = { reached: false };
  const json = await gwRequest<Record<string, unknown>>("POST", "/v1/fundamentals/batch", {
    body: {
      instruments: ids,
      ...(opts.fields ? { fields: opts.fields } : {}),
      ...(opts.source ? { source: opts.source } : {}),
    },
    ttlMs: 300_000,
    timeoutMs: opts.timeoutMs ?? 8_000,
    outcome: localOutcome,
  });
  if (opts.outcome) Object.assign(opts.outcome, localOutcome);

  if (isRecord(json) && Array.isArray(json.items)) {
    return {
      items: json.items as Array<
        GatewayFundamentalsPayload | { instrument: string; error: Record<string, unknown> }
      >,
    };
  }

  if (isUnsupportedBatchEndpoint(localOutcome)) {
    const items = await Promise.all(
      ids.map(async (id) => {
        const res = await gatewayFundamentals(id, opts.timeoutMs ?? TIMEOUT_MS);
        return (
          res ?? {
            instrument: id,
            error: { code: "fundamentals_unavailable", message: "fundamentals unavailable" },
          }
        );
      }),
    );
    return { items };
  }

  return null;
}

export async function gatewayOptionChain(
  underlying: string,
  expiry?: string,
): Promise<GatewayChainPayload | null> {
  const iid = gatewayIndexId(underlying) ?? gatewaySymbol(underlying);
  if (!iid) return null;
  const params = expiry ? `?expiry=${encodeURIComponent(expiry)}` : "";
  const json = await gwFetch(
    `/v1/option-chain/${encodeURIComponent(iid)}${params}`,
    120_000,
    22_000,
  );
  return isRecord(json) && Array.isArray(json.strikes)
    ? (json as unknown as GatewayChainPayload)
    : null;
}

export async function gatewayDepth(
  symbol: string,
  levels = 5,
  timeoutMs = TIMEOUT_MS,
): Promise<GatewayDepthPayload | null> {
  const iid = gatewaySymbol(symbol);
  if (!iid) return null;
  const params = new URLSearchParams({ levels: String(Math.min(Math.max(Math.trunc(Number(levels)) || 1, 1), 20)) });
  const json = await gwFetch(
    `/v1/depth/${encodeURIComponent(iid)}?${params.toString()}`,
    30_000,
    timeoutMs,
  );
  return isRecord(json) && Array.isArray(json.bids) && Array.isArray(json.asks)
    ? (json as unknown as GatewayDepthPayload)
    : null;
}

/** Search instruments across broker directories (`GET /v1/instruments/search`). */
export async function gatewayInstrumentsSearch(
  q: string,
  assetClass?: string,
  limit = 50,
  outcome?: GatewayCallOutcome,
): Promise<GatewayInstrumentMatch[] | null> {
  const query = q.trim();
  if (!query) return [];
  const params = new URLSearchParams({
    q: query,
    limit: String(Math.min(Math.max(Math.trunc(Number(limit)) || 20, 1), 200)),
  });
  if (assetClass && assetClass.trim()) params.set("asset_class", assetClass.trim());
  const payload = await gwRequest<unknown>(
    "GET",
    `/v1/instruments/search?${params.toString()}`,
    { ttlMs: 120_000, timeoutMs: 10_000, outcome, allowArray: true },
  );
  if (Array.isArray(payload)) return payload as GatewayInstrumentMatch[];
  if (isRecord(payload) && Array.isArray(payload.items)) {
    return payload.items as GatewayInstrumentMatch[];
  }
  return null;
}

/** Resolve an instrument symbol across brokers (`GET /v1/instruments/resolve`). */
export async function gatewayInstrumentsResolve(
  q: string,
  assetClass?: string,
  outcome?: GatewayCallOutcome,
): Promise<GatewayInstrumentResolution | null> {
  const query = q.trim();
  if (!query) return null;
  const canonical = gatewayIndexId(query) ?? gatewaySymbol(query) ?? query;
  const params = new URLSearchParams({ q: canonical });
  if (assetClass && assetClass.trim()) params.set("asset_class", assetClass.trim());
  return await gwFetch(`/v1/instruments/resolve?${params.toString()}`, 120_000, 10_000, false, outcome) as GatewayInstrumentResolution | null;
}

/** Futures contracts chain for an underlying (`GET /v1/futures/{underlying}`). */
export async function gatewayFutures(
  underlying: string,
  broker?: string,
  outcome?: GatewayCallOutcome,
): Promise<Record<string, unknown> | null> {
  const iid = gatewaySymbol(underlying) ?? underlying.trim().toUpperCase();
  if (!iid) return null;
  const params = broker ? `?broker=${encodeURIComponent(broker)}` : "";
  return await gwFetch(`/v1/futures/${encodeURIComponent(iid)}${params}`, 60_000, 7_000, false, outcome);
}

/** Expired option contracts (`GET /v1/expired/options/{underlying}?expiry=`). */
export async function gatewayExpiredOptions(
  underlying: string,
  expiry: string,
  broker?: string,
  outcome?: GatewayCallOutcome,
): Promise<Record<string, unknown> | null> {
  const iid = gatewaySymbol(underlying) ?? underlying.trim().toUpperCase();
  if (!iid || !expiry.trim()) return null;
  const params = new URLSearchParams({ expiry: expiry.trim() });
  if (broker) params.set("broker", broker);
  return await gwFetch(`/v1/expired/options/${encodeURIComponent(iid)}?${params.toString()}`, 300_000, 7_000, false, outcome);
}

/** Expired futures contracts (`GET /v1/expired/futures/{underlying}?expiry=`). */
export async function gatewayExpiredFutures(
  underlying: string,
  expiry: string,
  broker?: string,
  outcome?: GatewayCallOutcome,
): Promise<Record<string, unknown> | null> {
  const iid = gatewaySymbol(underlying) ?? underlying.trim().toUpperCase();
  if (!iid || !expiry.trim()) return null;
  const params = new URLSearchParams({ expiry: expiry.trim() });
  if (broker) params.set("broker", broker);
  return await gwFetch(`/v1/expired/futures/${encodeURIComponent(iid)}?${params.toString()}`, 300_000, 7_000, false, outcome);
}

/** Historical candles for an expired F&O contract (`GET /v1/expired/candles`). */
export async function gatewayExpiredCandles(
  key: string,
  interval = "day",
  from?: string,
  to?: string,
  broker?: string,
  outcome?: GatewayCallOutcome,
): Promise<Record<string, unknown> | null> {
  if (!key.trim() || !from?.trim() || !to?.trim()) return null;
  const params = new URLSearchParams({
    key: key.trim(),
    interval: interval.trim() || "day",
    from: from.trim(),
    to: to.trim(),
  });
  if (broker) params.set("broker", broker);
  return await gwFetch(`/v1/expired/candles?${params.toString()}`, 300_000, 10_000, false, outcome);
}
