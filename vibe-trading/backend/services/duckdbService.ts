import { registerScreenerBacktestRun } from "./backtestData.ts";
import { coreLakeBacktestIntradayScreener, coreLakeBreadth, coreLakeCandles, coreLakeGapSync, coreLakeGapSyncStatus, coreLakeIntradayScreener, coreLakeMomentum, coreLakeQuery, coreLakeRunIntradayScreener } from "./coreClient.ts";
import type { OhlcvBar } from "./marketData.ts";

/**
 * Lake door (spec 0007 P1): every function resolves through the core lake
 * routes. The spawned ``scripts/duckdb_bridge.py`` transport was retired
 * after golden-fixture parity; ``LAKE_BRIDGE_FALLBACK`` is still parsed so
 * existing deployments that set it keep booting, but it no longer spawns
 * anything. Injected ``BridgeRunner`` deps remain as the test seam.
 */
export function lakeBridgeFallbackEnabled(): boolean {
  return !/^(0|off|false)$/i.test((process.env.LAKE_BRIDGE_FALLBACK ?? "").trim());
}

const AUTO_SYNC_COOLDOWN_MS = 15 * 60 * 1000;

export type BridgeCommand =
  | "screen_momentum"
  | "intraday_screener"
  | "run_intraday_screener"
  | "backtest_intraday_screener"
  | "market_breadth"
  | "query_sql"
  | "gap_sync"
  | "get_candles";

export interface AutoSyncStatus {
  status: "idle" | "running" | "completed" | "failed";
  started_at: string | null;
  finished_at: string | null;
  trigger_reason: string | null;
  last_report: Record<string, unknown> | null;
  last_error: string | null;
}

export type BridgeRunner = (
  command: BridgeCommand,
  payload: Record<string, unknown>,
  timeoutMs?: number,
) => Promise<Record<string, unknown>>;

/**
 * Default runner: the bridge spawn path is deleted, so an uninjected
 * runner fails loudly instead of silently shelling out. Production code
 * paths resolve through core; tests inject fakes through ``deps.runner``.
 */
const defaultBridgeRunner: BridgeRunner = async (command) => {
  throw new Error(`lake bridge transport retired: ${command} requires CORE_API_URL`);
};

const CORE_GAP_SYNC_POLL_MS = 5_000;
const CORE_GAP_SYNC_MAX_WAIT_MS = 1_260_000;

async function runGapSyncViaCore(
  payload: Record<string, unknown>,
  timeoutMs: number,
): Promise<Record<string, unknown> | null> {
  const started = await coreLakeGapSync({ ...payload, wait: false }, 30_000);
  if (!started) return null;
  if (started.started === false && started.already_running === true) {
    // Another caller already owns the job; mirror its eventual report.
  } else if (started.started !== true && started.already_running !== true) {
    return null;
  }
  const deadline = Date.now() + timeoutMs;
  let lastStatus: Record<string, unknown> | null = null;
  while (Date.now() < deadline) {
    const statusResp = await coreLakeGapSyncStatus();
    if (statusResp) {
      const status = statusResp.gap_sync_status as Record<string, unknown>;
      lastStatus = status;
      if (status.status === "completed" || status.status === "failed") {
        const report = status.last_report as Record<string, unknown> | null;
        if (report) return report;
        return {
          ok: status.status === "completed",
          error: typeof status.last_error === "string" ? status.last_error : "gap_sync_failed",
        };
      }
    }
    await new Promise((resolve) => setTimeout(resolve, CORE_GAP_SYNC_POLL_MS));
  }
  if (lastStatus && lastStatus.status === "running") {
    return { ok: true, converged: false, detail: "core gap sync still running" };
  }
  return null;
}

const autoSyncState: AutoSyncStatus = {
  status: "idle",
  started_at: null,
  finished_at: null,
  trigger_reason: null,
  last_report: null,
  last_error: null,
};

let lastAttemptFinishedMs = 0;

export function getAutoSyncStatus(): AutoSyncStatus {
  return { ...autoSyncState };
}

export function resetAutoSyncStateForTests(): void {
  autoSyncState.status = "idle";
  autoSyncState.started_at = null;
  autoSyncState.finished_at = null;
  autoSyncState.trigger_reason = null;
  autoSyncState.last_report = null;
  autoSyncState.last_error = null;
  lastAttemptFinishedMs = 0;
}

function launchBackgroundGapSync(
  reason: string,
  opts: { symbols?: string[]; lookbackDays?: number; budgetSeconds?: number; runner?: BridgeRunner } = {},
): boolean {
  if (autoSyncState.status === "running") return false;
  const runner = opts.runner ?? defaultBridgeRunner;
  autoSyncState.status = "running";
  autoSyncState.started_at = new Date().toISOString();
  autoSyncState.finished_at = null;
  autoSyncState.trigger_reason = reason;
  autoSyncState.last_error = null;

  const payload: Record<string, unknown> = {
    lookback_days: opts.lookbackDays ?? 45,
    budget_seconds: opts.budgetSeconds ?? 1200,
  };
  if (opts.symbols?.length) payload.symbols = opts.symbols;

  const runViaBridge = async (): Promise<Record<string, unknown>> => {
    if (process.env.CORE_API_URL?.trim()) {
      const viaCore = await runGapSyncViaCore(payload, CORE_GAP_SYNC_MAX_WAIT_MS).catch(() => null);
      if (viaCore) return viaCore;
    }
    return runner("gap_sync", payload, 1_260_000);
  };

  void runViaBridge()
    .then((report) => {
      autoSyncState.finished_at = new Date().toISOString();
      // If a partial catch-up run did not converge yet, allow retry after 60s
      // instead of waiting the full 15-minute cooldown.
      const converged = report.ok === true && report.converged === true;
      lastAttemptFinishedMs = converged
        ? Date.now()
        : Date.now() - (AUTO_SYNC_COOLDOWN_MS - 60_000);
      if (report.ok === true) {
        autoSyncState.status = "completed";
        autoSyncState.last_report = report;
        autoSyncState.last_error = null;
      } else {
        autoSyncState.status = "failed";
        autoSyncState.last_report = report;
        autoSyncState.last_error = String(report.detail ?? report.error ?? "gap_sync_failed");
      }
    })
    .catch((err) => {
      autoSyncState.finished_at = new Date().toISOString();
      lastAttemptFinishedMs = Date.now() - (AUTO_SYNC_COOLDOWN_MS - 60_000);
      autoSyncState.status = "failed";
      autoSyncState.last_error = err instanceof Error ? err.message : String(err);
    });

  return true;
}

export function maybeTriggerAutoGapSync(
  hasGap: boolean,
  reason: string,
  opts: {
    symbols?: string[];
    lookbackDays?: number;
    runner?: BridgeRunner;
    nowMs?: number;
  } = {},
): { triggered: boolean; state: AutoSyncStatus } {
  if (!hasGap || process.env.DISABLE_AUTO_GAP_SYNC === "true") {
    return { triggered: false, state: getAutoSyncStatus() };
  }
  const nowMs = opts.nowMs ?? Date.now();
  if (autoSyncState.status === "running") {
    return { triggered: false, state: getAutoSyncStatus() };
  }
  if (lastAttemptFinishedMs > 0 && nowMs - lastAttemptFinishedMs < AUTO_SYNC_COOLDOWN_MS) {
    return { triggered: false, state: getAutoSyncStatus() };
  }

  const triggered = launchBackgroundGapSync(reason, opts);
  return { triggered, state: getAutoSyncStatus() };
}

export async function screenUniverseMomentum(
  params: {
    lookback_days?: number;
    direction?: "strong" | "weak";
    limit?: number;
    min_price?: number;
    only_above_sma50?: boolean;
  } = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  const runner = deps.runner ?? defaultBridgeRunner;
  let result: Record<string, unknown>;
  let via: "core" | "none";
  const viaCore = await coreLakeMomentum(params).catch(() => null);
  if (viaCore) {
    result = viaCore;
    via = "core";
  } else {
    result = {
      ok: false,
      error: "lake_unavailable",
      detail: "core lake momentum unreachable (bridge transport retired)",
    };
    via = "none";
  }
  const hasGap = Boolean(result.has_gap);
  const syncInfo = maybeTriggerAutoGapSync(
    hasGap,
    `screen_momentum detected stale/gapped data (max=${String(result.data_max_date ?? "none")}, expected=${String(result.expected_last_closed_date ?? "unknown")})`,
    { runner },
  );
  return {
    ...result,
    via,
    auto_gap_sync_triggered: syncInfo.triggered,
    gap_sync_status: syncInfo.state,
  };
}

export interface IntradayLakeScreenerRow {
  symbol: string;
  last_date: string;
  last_open: number;
  last_close: number;
  prev_close: number;
  day_change_pct: number;
  gap_pct: number;
  avg_daily_volume: number;
  latest_volume: number;
  volume_ratio: number;
  atr14: number;
  atr_pct: number;
  high_52w: number;
  low_52w: number;
  near_52w_extreme: boolean;
}

export async function getIntradayScreenerLake(
  params: { limit?: number; min_price?: number; min_avg_volume?: number } = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<{
  ok: boolean;
  universe_count: number;
  evaluated_symbols: number;
  advances: number;
  declines: number;
  pct_above_sma20: number | null;
  data_max_date: string | null;
  rows: IntradayLakeScreenerRow[];
}> {
  const result: Record<string, unknown> =
    (await coreLakeIntradayScreener(params).catch(() => null)) ?? {
      ok: false,
      error: "lake_unavailable",
      detail: "core lake intraday screener unreachable (bridge transport retired)",
    };
  return {
    ok: result.ok === true,
    universe_count: Number(result.universe_count ?? 0),
    evaluated_symbols: Number(result.evaluated_symbols ?? 0),
    advances: Number(result.advances ?? 0),
    declines: Number(result.declines ?? 0),
    pct_above_sma20: typeof result.pct_above_sma20 === "number" ? Number(result.pct_above_sma20) : null,
    data_max_date: typeof result.data_max_date === "string" ? result.data_max_date : null,
    rows: Array.isArray(result.rows) ? (result.rows as IntradayLakeScreenerRow[]) : [],
  };
}

export async function getMarketBreadth(
  params: { dma?: number; days?: number } = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  const runner = deps.runner ?? defaultBridgeRunner;
  let result: Record<string, unknown>;
  let via: "core" | "none";
  const viaCore = await coreLakeBreadth(params).catch(() => null);
  if (viaCore) {
    result = viaCore;
    via = "core";
  } else {
    result = {
      ok: false,
      error: "lake_unavailable",
      detail: "core lake breadth unreachable (bridge transport retired)",
    };
    via = "none";
  }
  const hasGap = Boolean(result.has_gap);
  const syncInfo = maybeTriggerAutoGapSync(
    hasGap,
    `market_breadth detected stale/gapped data (latest=${String(result.latest_breadth_date ?? "none")}, expected=${String(result.expected_last_closed_date ?? "unknown")})`,
    { runner },
  );
  return {
    ...result,
    via,
    auto_gap_sync_triggered: syncInfo.triggered,
    gap_sync_status: syncInfo.state,
  };
}

export async function queryDatalakeSql(
  params: { sql: string; limit?: number },
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  // P1 lake door: core is the only transport (bridge spawn retired after
  // golden parity). A core in-band guardrail refusal (ok:false) passes
  // through as-is. Every return carries an additive `via` marker
  // ("core" | "none") for observability; existing fields are untouched.
  const viaCore = await coreLakeQuery(params.sql, params.limit ?? 100).catch(() => null);
  if (viaCore) return { ...viaCore, via: "core" };
  return {
    ok: false,
    error: "lake_unavailable",
    detail: "core lake query unreachable (bridge transport retired)",
    via: "none",
  };
}

export async function syncDatalakeGaps(
  params: {
    symbols?: string[];
    lookback_days?: number;
    budget_seconds?: number;
    dry_run?: boolean;
    wait?: boolean;
  } = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  const runner = deps.runner ?? defaultBridgeRunner;
  const targeted = Array.isArray(params.symbols) && params.symbols.length > 0 && params.symbols.length <= 10;
  const shouldWait = params.wait === true || params.dry_run === true || targeted;

  if (shouldWait) {
    if (autoSyncState.status === "running" && !params.dry_run) {
      return {
        ok: true,
        already_running: true,
        gap_sync_status: getAutoSyncStatus(),
      };
    }
    const syncPayload: Record<string, unknown> = {
      symbols: params.symbols,
      lookback_days: params.lookback_days ?? 45,
      budget_seconds: params.budget_seconds ?? 180,
      dry_run: Boolean(params.dry_run),
      wait: true,
    };
    let report: Record<string, unknown> | null =
      await coreLakeGapSync(syncPayload, 240_000).catch(() => null);
    if (!report) {
      report = {
        ok: false,
        error: "lake_unavailable",
        detail: "core lake gap sync unreachable (bridge transport retired)",
      };
    }
    if (!params.dry_run) {
      autoSyncState.finished_at = new Date().toISOString();
      // Only full-universe syncs start the auto-sync cooldown so a targeted
      // single-symbol sync never blocks automatic universe backfill.
      if (!targeted) {
        lastAttemptFinishedMs = Date.now();
      }
      autoSyncState.last_report = report;
      autoSyncState.status = report.ok === true ? "completed" : "failed";
      autoSyncState.last_error = report.ok === true ? null : String(report.detail ?? report.error ?? "gap_sync_failed");
      autoSyncState.trigger_reason = targeted ? `targeted sync (${params.symbols!.join(",")})` : "manual sync";
    }
    return {
      ...report,
      gap_sync_status: getAutoSyncStatus(),
    };
  }

  const triggered = launchBackgroundGapSync("manual full universe gap sync", {
    symbols: params.symbols,
    lookbackDays: params.lookback_days,
    budgetSeconds: params.budget_seconds,
    runner,
  });
  return {
    ok: true,
    started: triggered,
    already_running: !triggered,
    gap_sync_status: getAutoSyncStatus(),
  };
}

export async function runIntradayScreener(
  params: Record<string, unknown> = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  const runner = deps.runner ?? defaultBridgeRunner;
  let result: Record<string, unknown>;
  let via: "core" | "none";
  const viaCore = await coreLakeRunIntradayScreener(params).catch(() => null);
  if (viaCore) {
    result = viaCore;
    via = "core";
  } else {
    result = {
      ok: false,
      error: "lake_unavailable",
      detail: "core lake run intraday screener unreachable (bridge transport retired)",
    };
    via = "none";
  }
  const hasGap = Boolean(result.has_gap);
  const syncInfo = maybeTriggerAutoGapSync(
    hasGap,
    `run_intraday_screener detected stale/gapped data (as_of=${String(result.as_of_date ?? "none")}, expected=${String(result.expected_last_closed_date ?? "unknown")})`,
    { runner },
  );
  return {
    ...result,
    via,
    auto_gap_sync_triggered: syncInfo.triggered,
    gap_sync_status: syncInfo.state,
  };
}

export async function backtestIntradayScreener(
  params: Record<string, unknown> = {},
  deps: { runner?: BridgeRunner } = {},
): Promise<Record<string, unknown>> {
  const runner = deps.runner ?? defaultBridgeRunner;
  let result: Record<string, unknown>;
  let via: "core" | "none";
  const viaCore = await coreLakeBacktestIntradayScreener(params).catch(() => null);
  if (viaCore) {
    result = viaCore;
    via = "core";
  } else {
    result = {
      ok: false,
      error: "lake_unavailable",
      detail: "core lake backtest intraday screener unreachable (bridge transport retired)",
    };
    via = "none";
  }
  const hasGap = Boolean(result.has_gap);
  const syncInfo = maybeTriggerAutoGapSync(
    hasGap,
    `backtest_intraday_screener detected stale/gapped data (max=${String(result.data_max_date ?? "none")}, expected=${String(result.expected_last_closed_date ?? "unknown")})`,
    { runner },
  );

  let runId: string | undefined;
  if (result.ok === true && Array.isArray(result.equity_curve) && result.equity_curve.length > 0) {
    const sampleTrades = Array.isArray(result.sample_trades)
      ? (result.sample_trades as Array<Record<string, unknown>>)
      : [];
    const period = (result.period ?? {}) as Record<string, unknown>;
    const rules = (result.rules ?? {}) as Record<string, unknown>;
    const metrics = (result.metrics ?? {}) as Record<string, number>;
    const equityCurve = result.equity_curve as Array<{ time: string; equity: number; drawdown: number }>;
    const codes = Array.from(
      new Set(sampleTrades.map((t) => String(t.symbol ?? "").trim()).filter(Boolean)),
    );
    const stored = registerScreenerBacktestRun({
      prompt: `Intraday Screener (${String(rules.scan_time ?? "09:45")} scan -> ${String(rules.entry_time ?? "09:50")}..${String(rules.exit_time ?? "15:15")})`,
      codes,
      startDate: String(period.start_date ?? equityCurve[0]?.time ?? ""),
      endDate: String(period.end_date ?? equityCurve[equityCurve.length - 1]?.time ?? ""),
      metrics,
      equityCurve,
      sampleTrades,
      rules,
    });
    runId = stored.run_id;
  }

  return {
    ...result,
    via,
    run_id: runId,
    auto_gap_sync_triggered: syncInfo.triggered,
    gap_sync_status: syncInfo.state,
  };
}

export async function getDatalakeCandles(
  symbol: string,
  days = 126,
  deps: { runner?: BridgeRunner; interval?: string } = {},
): Promise<{ bars: OhlcvBar[]; source: string }> {
  const interval = deps.interval ?? "1d";
  const result: Record<string, unknown> | null =
    await coreLakeCandles({ symbol, days, interval }).catch(() => null);
  if (!result) {
    return { bars: [], source: "unavailable" };
  }
  const rawBars = Array.isArray(result.bars) ? (result.bars as OhlcvBar[]) : [];
  if (result.source === "datalake" && rawBars.length > 0) {
    return { bars: rawBars, source: "datalake" };
  }
  return { bars: [], source: "unavailable" };
}
