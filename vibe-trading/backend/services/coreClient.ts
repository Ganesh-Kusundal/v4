/**
 * Thin HTTP client for TradeX Core (`tradex_interfaces`, default 127.0.0.1:8000).
 *
 * Phase 1 consumes `/health/ready` and `/api/charts/history/{exchange}:{symbol}`
 * as a deterministic Parquet datalake fallback when the live broker gateway
 * cannot serve an Indian equity history window.
 */
import { getCoreApiUrl, getCoreServiceToken } from "./config.ts";
import type { OhlcvBar } from "./marketData.ts";
import { simulatePortfolioResultSchema } from "../../shared/schemas.ts";

export interface CoreHealthStatus {
  configured: boolean;
  reachable: boolean;
  ready: boolean;
  status: string;
  detail?: string;
}

const IST_OFFSET_MS = 5.5 * 3600 * 1000;

function coreHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  const token = getCoreServiceToken();
  if (token) {
    headers["authorization"] = `Bearer ${token}`;
    headers["x-service-token"] = token;
    // Core `require_auth` accepts session cookie or X-API-Key only.
    headers["x-api-key"] = token;
  }
  return headers;
}

function toEpochSeconds(isoOrDate?: string): number | undefined {
  if (!isoOrDate) return undefined;
  const trimmed = isoOrDate.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
    const ms = Date.parse(`${trimmed}T00:00:00+05:30`);
    return Number.isFinite(ms) ? Math.floor(ms / 1000) : undefined;
  }
  const ms = Date.parse(trimmed);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : undefined;
}

function toCoreInterval(timeframe: string): string {
  const tf = timeframe.trim();
  if (tf === "1d" || tf === "1D" || tf === "D" || tf === "d") return "1D";
  return tf;
}

function epochSecondsToIstDate(epochSec: number): string | null {
  if (!Number.isFinite(epochSec) || epochSec <= 0) return null;
  const ms = (epochSec > 1e11 ? epochSec : epochSec * 1000) + IST_OFFSET_MS;
  return new Date(ms).toISOString().slice(0, 10);
}

/** Full IST wall-clock ISO (`2026-12-04T09:15:00`) for an epoch stamp. */
function epochToIstIso(epochSec: number): string | null {
  if (!Number.isFinite(epochSec) || epochSec <= 0) return null;
  const ms = (epochSec > 1e11 ? epochSec : epochSec * 1000) + IST_OFFSET_MS;
  return new Date(ms).toISOString().slice(0, 19);
}

export async function coreHealthReady(timeoutMs = 1500): Promise<CoreHealthStatus> {
  const base = getCoreApiUrl();
  if (!base) {
    return { configured: false, reachable: false, ready: false, status: "unconfigured" };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/health/ready`, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    const text = await res.text();
    let json: Record<string, unknown> | null = null;
    try {
      const parsed = text ? (JSON.parse(text) as unknown) : null;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        json = parsed as Record<string, unknown>;
      }
    } catch {
      json = null;
    }
    if (!res.ok) {
      return {
        configured: true,
        reachable: true,
        ready: false,
        status: "not_ready",
        detail: typeof json?.detail === "string" ? json.detail : `HTTP ${res.status}`,
      };
    }
    return {
      configured: true,
      reachable: true,
      ready: true,
      status: typeof json?.status === "string" ? json.status : "ok",
    };
  } catch (err) {
    return {
      configured: true,
      reachable: false,
      ready: false,
      status: "unreachable",
      detail: err instanceof Error ? err.message : String(err),
    };
  } finally {
    clearTimeout(timer);
  }
}

export async function coreHistoryById(
  instrumentId: string,
  timeframe = "1D",
  fromIso?: string,
  toIso?: string,
  timeoutMs = 3000,
): Promise<{ bars: OhlcvBar[]; source: "datalake" | "gateway" } | null> {
  const base = getCoreApiUrl();
  if (!base) return null;

  const match = /^(NSE|BSE):([A-Z0-9.\-&]+)$/i.exec(instrumentId.trim());
  if (!match) return null;

  const exchange = match[1].toUpperCase();
  const symbol = match[2].toUpperCase().replace(/\.(NS|BO)$/i, "");
  const params = new URLSearchParams({
    interval: toCoreInterval(timeframe),
    limit: "5000",
  });
  const fromSec = toEpochSeconds(fromIso);
  const toSec = toEpochSeconds(toIso);
  if (fromSec !== undefined) params.set("from", String(fromSec));
  if (toSec !== undefined) params.set("to", String(toSec));

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const url = `${base}/api/charts/history/${encodeURIComponent(exchange)}:${encodeURIComponent(symbol)}?${params.toString()}`;
    const res = await fetch(url, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json()) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !Array.isArray(json.bars)) return null;
    if (json.source === "none") return null;

    const byDay = new Map<string, OhlcvBar>();
    for (const rawBar of json.bars as Array<Record<string, unknown>>) {
      const t = Number(rawBar?.time);
      const close = Number(rawBar?.close);
      const dateStr = epochSecondsToIstDate(t);
      if (!dateStr || !Number.isFinite(close) || close <= 0) continue;
      const open = Number(rawBar?.open);
      const high = Number(rawBar?.high);
      const low = Number(rawBar?.low);
      byDay.set(dateStr, {
        time: dateStr,
        open: Number.isFinite(open) && open > 0 ? open : close,
        high: Number.isFinite(high) && high > 0 ? high : close,
        low: Number.isFinite(low) && low > 0 ? low : close,
        close,
        volume: Math.round(Number(rawBar?.volume) || 0),
      });
    }

    const bars = [...byDay.values()].sort((a, b) => a.time.localeCompare(b.time));
    if (bars.length < 5) return null;

    return {
      bars,
      source: json.source === "broker" ? "gateway" : "datalake",
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** One intraday bar with an IST naive ISO stamp, second precision. */
export interface IntradayBar {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

/**
 * Raw intraday history from core `GET /api/charts/history/{exchange}:{symbol}`
 * (spec 0006 Task 2). Unlike `coreHistoryById`, bars keep their full IST
 * datetime and are never collapsed by day, so 5m/15m session bars survive.
 * Sorted ascending, deduped by stamp keeping the last sample. Null on any
 * miss; a short-but-real window still returns its bars (no 5-bar floor, which
 * would erase a genuine early-session read).
 */
export async function coreIntradayBars(
  instrumentId: string,
  timeframe: string,
  fromIso: string,
  toIso: string,
  timeoutMs = 3000,
): Promise<{ bars: IntradayBar[]; source: string } | null> {
  const base = getCoreApiUrl();
  if (!base) return null;

  const match = /^(NSE|BSE):([A-Z0-9.\-&]+)$/i.exec(instrumentId.trim());
  if (!match) return null;

  const exchange = match[1].toUpperCase();
  const symbol = match[2].toUpperCase().replace(/\.(NS|BO)$/i, "");
  const params = new URLSearchParams({
    interval: toCoreInterval(timeframe),
    limit: "5000",
  });
  const fromSec = toEpochSeconds(fromIso);
  const toSec = toEpochSeconds(toIso);
  if (fromSec !== undefined) params.set("from", String(fromSec));
  if (toSec !== undefined) params.set("to", String(toSec));

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const url = `${base}/api/charts/history/${encodeURIComponent(exchange)}:${encodeURIComponent(symbol)}?${params.toString()}`;
    const res = await fetch(url, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json()) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !Array.isArray(json.bars)) return null;
    if (json.source === "none") return null;

    const byTime = new Map<string, IntradayBar>();
    for (const rawBar of json.bars as Array<Record<string, unknown>>) {
      const t = Number(rawBar?.time);
      const close = Number(rawBar?.close);
      const time = epochToIstIso(t);
      if (!time || !Number.isFinite(close) || close <= 0) continue;
      const open = Number(rawBar?.open);
      const high = Number(rawBar?.high);
      const low = Number(rawBar?.low);
      byTime.set(time, {
        time,
        open: Number.isFinite(open) && open > 0 ? open : close,
        high: Number.isFinite(high) && high > 0 ? high : close,
        low: Number.isFinite(low) && low > 0 ? low : close,
        close,
        volume: Math.round(Number(rawBar?.volume) || 0),
      });
    }

    const bars = [...byTime.values()].sort((a, b) => a.time.localeCompare(b.time));
    return {
      bars,
      source: typeof json.source === "string" ? json.source : "datalake",
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export interface CoreWorkspaceBlob {
  data: Record<string, unknown>;
  revision: number;
  updatedAt: string | null;
}

/** GET a workspace blob from core `GET /api/charts/workspace/{layout_id}`. Null on 404 or any miss. */
export async function coreWorkspaceGet(
  layoutId: string,
  timeoutMs = 3000,
): Promise<CoreWorkspaceBlob | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/charts/workspace/${encodeURIComponent(layoutId)}`, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || typeof json.data !== "object" || json.data === null) return null;
    return {
      data: json.data as Record<string, unknown>,
      revision: typeof json.revision === "number" ? json.revision : 0,
      updatedAt: typeof json.updated_at === "string" ? json.updated_at : null,
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export type CoreWorkspacePutResult =
  | { ok: true; revision: number }
  | { ok: false; conflict: true; storedRevision: number };/** PUT a workspace blob with optimistic revision. Null on transport failure. */
export async function coreWorkspacePut(
  layoutId: string,
  data: Record<string, unknown>,
  revision: number | null,
  timeoutMs = 3000,
): Promise<CoreWorkspacePutResult | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/charts/workspace/${encodeURIComponent(layoutId)}`, {
      method: "PUT",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify({ data, revision }),
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (res.status === 409) {
      const detail = (json?.detail ?? {}) as Record<string, unknown>;
      const stored = typeof detail.stored_revision === "number" ? detail.stored_revision : -1;
      return { ok: false, conflict: true, storedRevision: stored };
    }
    if (!res.ok) return null;
    if (!json || typeof json.revision !== "number") return null;
    return { ok: true, revision: json.revision };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// --- durable entities (spec 0007 P3) -------------------------------------
// One revision-checked JSON document per (kind, entity_id) in the core agent
// store. The BFF keeps these records in memory as a cache; a successful core
// write is what makes a mutation durable.

export interface CoreEntity {
  data: Record<string, unknown>;
  revision: number;
  updatedAt: string | null;
}

export type CoreEntityPutResult =
  | { ok: true; revision: number }
  | { ok: false; conflict: true; storedRevision: number };

function entityUrl(base: string, kind: string, entityId: string): string {
  return `${base}/api/agent/entities/${encodeURIComponent(kind)}/${encodeURIComponent(entityId)}`;
}

/** Read one entity. Null when absent or on transport failure. */
export async function coreEntityGet(
  kind: string,
  entityId: string,
  timeoutMs = 3000,
): Promise<CoreEntity | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(entityUrl(base, kind, entityId), {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json.data !== "object" || json.data === null) return null;
    return {
      data: json.data as Record<string, unknown>,
      revision: typeof json.revision === "number" ? json.revision : 0,
      updatedAt: typeof json.updated_at === "string" ? json.updated_at : null,
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** List one entity kind. Null on transport failure. */
export async function coreEntityList(
  kind: string,
  timeoutMs = 3000,
): Promise<Array<{ entity_id: string; data: Record<string, unknown>; revision: number }> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/agent/entities/${encodeURIComponent(kind)}`, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as unknown;
    if (!Array.isArray(json)) return null;
    return json.flatMap((row) => {
      const r = row as Record<string, unknown>;
      if (typeof r.entity_id !== "string" || typeof r.data !== "object" || r.data === null) {
        return [];
      }
      return [
        {
          entity_id: r.entity_id,
          data: r.data as Record<string, unknown>,
          revision: typeof r.revision === "number" ? r.revision : 0,
        },
      ];
    });
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Create (revision null) or CAS-update an entity. Null on transport failure. */
export async function coreEntityPut(
  kind: string,
  entityId: string,
  data: Record<string, unknown>,
  revision: number | null,
  timeoutMs = 3000,
): Promise<CoreEntityPutResult | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(entityUrl(base, kind, entityId), {
      method: "PUT",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify({ data, revision }),
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (res.status === 409) {
      const detail = (json?.detail ?? {}) as Record<string, unknown>;
      const stored = typeof detail.stored_revision === "number" ? detail.stored_revision : -1;
      return { ok: false, conflict: true, storedRevision: stored };
    }
    if (!res.ok) return null;
    if (!json || typeof json.revision !== "number") return null;
    return { ok: true, revision: json.revision };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Delete one entity. False on transport failure or absent row. */
export async function coreEntityDelete(
  kind: string,
  entityId: string,
  timeoutMs = 3000,
): Promise<boolean> {
  const base = getCoreApiUrl();
  if (!base) return false;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(entityUrl(base, kind, entityId), {
      method: "DELETE",
      headers: coreHeaders(),
      signal: controller.signal,
    });
    return res.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/** Guardrailed lake SQL via core `POST /api/lake/query`. Null on transport failure. */
export async function coreLakeQuery(
  sql: string,
  limit = 100,
  timeoutMs = 60_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/query`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify({ sql, limit }),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Market breadth via core `POST /api/lake/breadth`. Null on transport failure. */
export async function coreLakeBreadth(
  params: { dma?: number; days?: number } = {},
  timeoutMs = 60_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/breadth`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Universe momentum via core `POST /api/lake/momentum`. Null on transport failure. */
export async function coreLakeMomentum(
  params: {
    lookback_days?: number;
    direction?: "strong" | "weak";
    limit?: number;
    min_price?: number;
    only_above_sma50?: boolean;
  } = {},
  timeoutMs = 60_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/momentum`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Intraday lake screener via core `POST /api/lake/intraday-screener`. Null on transport failure. */
export async function coreLakeIntradayScreener(
  params: { limit?: number; min_price?: number; min_avg_volume?: number } = {},
  timeoutMs = 45_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/intraday-screener`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Run intraday screener via core `POST /api/lake/intraday-screener/run`. Null on transport failure. */
export async function coreLakeRunIntradayScreener(
  params: Record<string, unknown> = {},
  timeoutMs = 60_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/intraday-screener/run`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Backtest intraday screener via core `POST /api/lake/intraday-screener/backtest`. Null on transport failure. */
export async function coreLakeBacktestIntradayScreener(
  params: Record<string, unknown> = {},
  timeoutMs = 90_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/intraday-screener/backtest`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Datalake candles via core `POST /api/lake/candles`. Null on transport failure. */
export async function coreLakeCandles(
  params: { symbol: string; days?: number; interval?: string } = { symbol: "" },
  timeoutMs = 45_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/candles`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function coreLakeGapSync(
  params: {
    symbols?: string[];
    lookback_days?: number;
    budget_seconds?: number;
    dry_run?: boolean;
    wait?: boolean;
  } = {},
  timeoutMs = 300_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/gap-sync`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("ok" in json) && !("started" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function coreLakeGapSyncStatus(
  timeoutMs = 30_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/gap-sync/status`, {
      method: "GET",
      headers: { ...coreHeaders() },
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !json.gap_sync_status) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// Lab simulate params: BFF-side sanitize for the 400 surface (P2).
// Execution lives on core; core re-sanitizes with identical clamps.
export class BacktestValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BacktestValidationError";
  }
}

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

const VALID_STRATEGIES = new Set<BacktestStrategyId>([
  "sma_crossover",
  "rsi_mean_reversion",
  "breakout_channel",
  "bollinger_reversion",
]);

const SAFE_SYMBOL_RE = /^[A-Z0-9.\-^=/]{1,14}$/;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function parseIsoDate(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!ISO_DATE_RE.test(trimmed)) return null;
  const ms = Date.parse(`${trimmed}T00:00:00Z`);
  if (!Number.isFinite(ms)) return null;
  // Ensure normalized calendar date (rejects e.g. 2026-02-31)
  if (new Date(ms).toISOString().slice(0, 10) !== trimmed) return null;
  return trimmed;
}

function clampNumber(raw: unknown, min: number, max: number, fallback: number): number {
  const n = typeof raw === "number" ? raw : Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

function clampInt(raw: unknown, min: number, max: number, fallback: number): number {
  return Math.round(clampNumber(raw, min, max, fallback));
}

function round2(n: number): number {
  return Number((Number.isFinite(n) ? n : 0).toFixed(2));
}

export function sanitizeBacktestParams(input: Record<string, unknown>): BacktestSimulationParams {
  const rawSym = typeof input.symbol === "string" ? input.symbol.trim().toUpperCase() : "RELIANCE.NS";
  const symbol = SAFE_SYMBOL_RE.test(rawSym) ? rawSym : "RELIANCE.NS";

  const rawStrategy = typeof input.strategy === "string" ? input.strategy.trim() : "sma_crossover";
  const strategy: BacktestStrategyId = VALID_STRATEGIES.has(rawStrategy as BacktestStrategyId)
    ? (rawStrategy as BacktestStrategyId)
    : "sma_crossover";

  let fastPeriod = clampInt(input.fast_period, 2, 100, strategy === "rsi_mean_reversion" ? 14 : 15);
  let slowPeriod = clampInt(input.slow_period, 5, 220, strategy === "sma_crossover" ? 45 : 20);
  if (strategy === "sma_crossover" && fastPeriod >= slowPeriod) {
    slowPeriod = Math.min(220, fastPeriod + 10);
  }

  let rsiOversold = clampNumber(input.rsi_oversold, 10, 45, 32);
  let rsiOverbought = clampNumber(input.rsi_overbought, 55, 90, 68);
  if (rsiOversold >= rsiOverbought) {
    rsiOverbought = Math.min(90, rsiOversold + 20);
  }

  const todayIso = new Date().toISOString().slice(0, 10);
  let startDate = parseIsoDate(input.start_date);
  let endDate = parseIsoDate(input.end_date);

  if (startDate || endDate) {
    if (startDate && startDate < "2000-01-01") startDate = "2000-01-01";
    if (endDate && endDate > todayIso) endDate = todayIso;
    if (!endDate) endDate = todayIso;
    if (!startDate) {
      const endMs = Date.parse(`${endDate}T00:00:00Z`);
      startDate = new Date(endMs - 365 * 86400 * 1000).toISOString().slice(0, 10);
    }
    if (startDate >= endDate) {
      throw new BacktestValidationError("Start date must be earlier than end date.");
    }
    const spanDays = (Date.parse(`${endDate}T00:00:00Z`) - Date.parse(`${startDate}T00:00:00Z`)) / (86400 * 1000);
    if (spanDays < 7) {
      throw new BacktestValidationError("Please choose a date range of at least 7 calendar days.");
    }
    if (spanDays > 3655) {
      throw new BacktestValidationError("Date range cannot exceed 10 years.");
    }
  }

  return {
    symbol,
    strategy,
    lookback_days: clampInt(input.lookback_days, 30, 1260, 252),
    start_date: startDate,
    end_date: endDate,
    initial_capital: clampNumber(input.initial_capital, 1000, 100_000_000, 100_000),
    fast_period: fastPeriod,
    slow_period: slowPeriod,
    rsi_oversold: round2(rsiOversold),
    rsi_overbought: round2(rsiOverbought),
    bollinger_std: round2(clampNumber(input.bollinger_std, 1.0, 3.5, 2.0)),
    position_size_pct: round2(clampNumber(input.position_size_pct, 10, 100, 100)),
    stop_loss_pct: round2(clampNumber(input.stop_loss_pct, 0, 50, 8)),
    take_profit_pct: round2(clampNumber(input.take_profit_pct, 0, 150, 0)),
    commission_bps: round2(clampNumber(input.commission_bps, 0, 100, 5)),
    slippage_bps: round2(clampNumber(input.slippage_bps, 0, 100, 5)),
    risk_free_rate_pct: round2(clampNumber(input.risk_free_rate_pct, 0, 15, 6.5)),
  };
}


/** Lab simulator via core `POST /api/lake/simulate`. Null on transport failure; 400s ride `httpStatus`/`detail`. */
export async function coreLakeSimulate(
  params: Record<string, unknown>,
  timeoutMs = 90_000,
): Promise<{ body: Record<string, unknown> | null; httpStatus: number; detail?: string }> {
  const base = getCoreApiUrl();
  if (!base) return { body: null, httpStatus: 0 };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/simulate`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (res.status === 400) {
      const err = (json?.error ?? {}) as Record<string, unknown>;
      const detail =
        (typeof json?.detail === "string" ? json.detail : undefined) ??
        (typeof err.message === "string" ? err.message : undefined);
      return { body: null, httpStatus: 400, detail };
    }
    if (!res.ok || !json || typeof json !== "object") return { body: null, httpStatus: res.status };
    return { body: json, httpStatus: res.status };
  } catch {
    return { body: null, httpStatus: 0 };
  } finally {
    clearTimeout(timer);
  }
}

/** Portfolio simulator via core `POST /api/lake/simulate-portfolio`. Null on transport failure. */
export async function coreLakeSimulatePortfolio(
  params: Record<string, unknown>,
  timeoutMs = 120_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/simulate-portfolio`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object") return null;
    // Contract check: a wrong-typed equity_curve must fail closed to
    // unavailable (callers mark the run unavailable), never leak into
    // metric arithmetic as NaN.
    const parsed = simulatePortfolioResultSchema.safeParse(json);
    if (!parsed.success) return null;
    return parsed.data as Record<string, unknown>;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Correlation compute via core `POST /api/lake/correlation`. Null on transport failure. */
export async function coreLakeCorrelation(
  params: Record<string, unknown>,
  timeoutMs = 90_000,
): Promise<Record<string, unknown> | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/api/lake/correlation`, {
      method: "POST",
      headers: { ...coreHeaders(), "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !("correlation" in json)) return null;
    return json;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export interface CoreRestrictions {
  symbol: string;
  exchange: string;
  series: string | null;
  isT2T: "yes" | "no" | "unknown";
  freeFloatPct: number | null;
  circuitBandPct: number | null;
  exDates: string[];
  tickSize: number | null;
  lotSize: number | null;
  source: string;
}

export interface CoreBracketDto {
  instrument_id: string;
  side: "BUY" | "SELL";
  order_type: "LIMIT";
  quantity: number;
  price: string;
  stop_loss_price: string;
  target_price: string;
  trailing_jump?: string;
  product?: string;
}

export interface CorePlainDto {
  instrument_id: string;
  side: "BUY" | "SELL";
  order_type: string;
  quantity: number;
  price?: string;
  trigger_price?: string;
  product?: string;
}

/**
 * Outcome of a core order mutation (Inc2a, Finding 1): `accepted` carries an
 * order id, `rejected` is an explicit core refusal (safe to release the
 * intent), `uncertain` means core may already have accepted under the same
 * idempotency key (timeout/transport/no-id) and the intent must reconcile
 * against core before any replacement is proposed.
 */
export type CoreOrderOutcome = "accepted" | "rejected" | "uncertain";

export type CoreBracketResult =
  | { ok: true; orderId: string; status: string; outcome: "accepted" }
  | { ok: false; status: number; detail: string; outcome: CoreOrderOutcome };

/** Statuses where core answered definitively and no order was accepted.
 * 409 is excluded: it signals an in-flight reservation under the same key,
 * so the intent stays uncertain until the original operation reconciles. */
function isDefinitiveRejection(status: number): boolean {
  return status === 400 || status === 403 || status === 404 || status === 422 || status === 423;
}

function coreErrorDetail(json: unknown, fallback: string): string {
  if (json && typeof json === "object") {
    const rec = json as Record<string, unknown>;
    if (typeof rec.detail === "string") return rec.detail;
    if (rec.detail && typeof rec.detail === "object") {
      const d = rec.detail as Record<string, unknown>;
      if (typeof d.message === "string") return d.message;
    }
    const err = rec.error as Record<string, unknown> | undefined;
    if (err && typeof err.message === "string") return err.message;
  }
  return fallback;
}

/** Submit a bracket order to core `POST /orders/bracket`. Never throws. */
export async function coreSubmitBracket(
  dto: CoreBracketDto,
  idempotencyKey: string,
  timeoutMs = 8000,
): Promise<CoreBracketResult> {
  const base = getCoreApiUrl();
  if (!base) return { ok: false, status: 502, detail: "Core API URL is not configured.", outcome: "rejected" };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/orders/bracket`, {
      method: "POST",
      headers: {
        ...coreHeaders(),
        "content-type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(dto),
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!res.ok) {
      return {
        ok: false,
        status: res.status,
        detail: coreErrorDetail(json, `Core bracket submission failed (${res.status}).`),
        outcome: isDefinitiveRejection(res.status) ? "rejected" : "uncertain",
      };
    }
    const orderId = typeof json?.order_id === "string" ? json.order_id : "";
    if (!orderId) {
      return { ok: false, status: 502, detail: "Core bracket response carried no order id; submission outcome is uncertain.", outcome: "uncertain" };
    }
    const status = typeof json?.status === "string" ? json.status : "OPEN";
    // Core answers risk/kill-switch refusals with 2xx + status REJECTED.
    if (status.toUpperCase() === "REJECTED") {
      return { ok: false, status: 422, detail: typeof json?.message === "string" && json.message ? json.message : "Core rejected the order.", outcome: "rejected" };
    }
    return { ok: true, orderId, status, outcome: "accepted" };
  } catch {
    return { ok: false, status: 502, detail: "Core orders endpoint unreachable; submission outcome is uncertain.", outcome: "uncertain" };
  } finally {
    clearTimeout(timer);
  }
}

/** Submit a plain order to core `POST /orders`. Never throws. */
export async function coreSubmitOrder(
  dto: CorePlainDto,
  idempotencyKey: string,
  timeoutMs = 8000,
): Promise<CoreBracketResult> {
  const base = getCoreApiUrl();
  if (!base) return { ok: false, status: 502, detail: "Core API URL is not configured.", outcome: "rejected" };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/orders`, {
      method: "POST",
      headers: {
        ...coreHeaders(),
        "content-type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(dto),
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!res.ok) {
      return {
        ok: false,
        status: res.status,
        detail: coreErrorDetail(json, `Core order submission failed (${res.status}).`),
        outcome: isDefinitiveRejection(res.status) ? "rejected" : "uncertain",
      };
    }
    const orderId = typeof json?.order_id === "string" ? json.order_id : "";
    if (!orderId) {
      return { ok: false, status: 502, detail: "Core order response carried no order id; submission outcome is uncertain.", outcome: "uncertain" };
    }
    const status = typeof json?.status === "string" ? json.status : "OPEN";
    // Core answers risk/kill-switch refusals with 2xx + status REJECTED.
    if (status.toUpperCase() === "REJECTED") {
      return { ok: false, status: 422, detail: typeof json?.message === "string" && json.message ? json.message : "Core rejected the order.", outcome: "rejected" };
    }
    return { ok: true, orderId, status, outcome: "accepted" };
  } catch {
    return { ok: false, status: 502, detail: "Core orders endpoint unreachable; submission outcome is uncertain.", outcome: "uncertain" };
  } finally {
    clearTimeout(timer);
  }
}

/** Cancel an order through core `DELETE /orders/{order_id}`. Never throws. */
export async function coreCancelOrder(
  orderId: string,
  idempotencyKey: string,
  timeoutMs = 8000,
): Promise<CoreBracketResult> {
  const base = getCoreApiUrl();
  if (!base) return { ok: false, status: 502, detail: "Core API URL is not configured.", outcome: "rejected" };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}/orders/${encodeURIComponent(orderId)}`, {
      method: "DELETE",
      headers: { ...coreHeaders(), "Idempotency-Key": idempotencyKey },
      signal: controller.signal,
    });
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!res.ok) {
      return {
        ok: false,
        status: res.status,
        detail: coreErrorDetail(json, `Core cancel failed (${res.status}).`),
        outcome: isDefinitiveRejection(res.status) ? "rejected" : "uncertain",
      };
    }
    return { ok: true, orderId, status: typeof json?.status === "string" ? json.status : "CANCELLED", outcome: "accepted" };
  } catch {
    return { ok: false, status: 502, detail: "Core orders endpoint unreachable; cancel outcome is uncertain.", outcome: "uncertain" };
  } finally {
    clearTimeout(timer);
  }
}

/** Restriction facts from core `GET /api/intraday/restrictions/{exchange}:{symbol}`. Null on any miss. */
export async function coreRestrictions(
  exchange: string,
  symbol: string,
  timeoutMs = 3000,
): Promise<CoreRestrictions | null> {
  const base = getCoreApiUrl();
  if (!base) return null;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const url = `${base}/api/intraday/restrictions/${encodeURIComponent(exchange)}:${encodeURIComponent(symbol)}`;
    const res = await fetch(url, { headers: coreHeaders(), signal: controller.signal });
    if (!res.ok) return null;
    const json = (await res.json()) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || typeof json.symbol !== "string") return null;
    const num = (v: unknown): number | null =>
      typeof v === "number" && Number.isFinite(v) ? v : null;
    return {
      symbol: json.symbol,
      exchange: typeof json.exchange === "string" ? json.exchange : exchange,
      series: typeof json.series === "string" ? json.series : null,
      isT2T: json.isT2T === "yes" || json.isT2T === "no" ? json.isT2T : "unknown",
      freeFloatPct: num(json.freeFloatPct),
      circuitBandPct: num(json.circuitBandPct),
      exDates: Array.isArray(json.exDates)
        ? json.exDates.filter((d): d is string => typeof d === "string")
        : [],
      tickSize: num(json.tickSize),
      lotSize: num(json.lotSize),
      source: typeof json.source === "string" ? json.source : "core",
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Universe members from core `GET /api/charts/symbols?source=universe&universe=<name>`
 * (spec 0006 Task 5). Returns bare symbols (e.g. `TCS`); null on any miss so
 * callers fall back to the CSV list. Never fabricated.
 */
export async function coreUniverseSymbols(
  universe: string,
  timeoutMs = 3000,
): Promise<string[] | null> {
  const base = getCoreApiUrl();
  if (!base) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const params = new URLSearchParams({ source: "universe", universe });
    const res = await fetch(`${base}/api/charts/symbols?${params.toString()}`, {
      headers: coreHeaders(),
      signal: controller.signal,
    });
    if (!res.ok) return null;
    const json = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!json || typeof json !== "object" || !Array.isArray(json.symbols)) return null;
    const symbols = (json.symbols as Array<Record<string, unknown>>)
      .map((row) => (typeof row?.symbol === "string" ? row.symbol.trim().toUpperCase() : ""))
      .filter((s) => s.length > 0);
    return symbols.length > 0 ? symbols : null;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}
