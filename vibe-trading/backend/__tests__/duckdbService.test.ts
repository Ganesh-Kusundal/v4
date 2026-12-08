import assert from "node:assert/strict";
import test from "node:test";
import { buildAutoOpenUiBlockFromTools } from "../../shared/openuiSpec.ts";
import { getStoredRun } from "../services/backtestData.ts";
import {
  backtestIntradayScreener,
  getAutoSyncStatus,
  getDatalakeCandles,
  getIntradayScreenerLake,
  getMarketBreadth,
  maybeTriggerAutoGapSync,
  queryDatalakeSql,
  resetAutoSyncStateForTests,
  runIntradayScreener,
  screenUniverseMomentum,
  syncDatalakeGaps,
  type BridgeRunner,
} from "../services/duckdbService.ts";

test("screenUniverseMomentum triggers background gap sync once when has_gap is true and respects single-flight", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  try {
    process.env.CORE_API_URL = "http://core.test";
    let resolveGapSync!: (value: Record<string, unknown>) => void;
    const gapSyncPromise = new Promise<Record<string, unknown>>((resolve) => {
      resolveGapSync = resolve;
    });
    let gapSyncStarted = false;
    const momentumBody = {
      ok: true,
      source: "datalake",
      universe_count: 501,
      data_max_date: "2026-12-02",
      expected_last_closed_date: "2026-12-04",
      has_gap: true,
      rows: [{ symbol: "WELSPUNLIV", ret_window_pct: 51.43 }],
    };
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/lake/momentum")) {
        return new Response(JSON.stringify(momentumBody), { status: 200 });
      }
      if (url.includes("/api/lake/gap-sync/status")) {
        if (!gapSyncStarted) return new Response(JSON.stringify({ gap_sync_status: { status: "running" } }), { status: 200 });
        return new Response(
          JSON.stringify({ gap_sync_status: { status: "completed", last_report: { ok: true, written: 1200, converged: true }, last_error: null } }),
          { status: 200 },
        );
      }
      if (url.includes("/api/lake/gap-sync")) {
        gapSyncStarted = true;
        return new Response(JSON.stringify({ started: true, already_running: false }), { status: 200 });
      }
      throw new Error(`unexpected url ${url}`);
    }) as typeof fetch;
    const runner: BridgeRunner = async () => gapSyncPromise;

    const first = await screenUniverseMomentum({ lookback_days: 63, limit: 5 }, { runner });
    assert.equal(first.auto_gap_sync_triggered, true);
    assert.equal(getAutoSyncStatus().status, "running");

    const second = await screenUniverseMomentum({ lookback_days: 63, limit: 5 }, { runner });
    assert.equal(second.auto_gap_sync_triggered, false);

    resolveGapSync({ ok: true, written: 1200, converged: true });
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(getAutoSyncStatus().status, "completed");

    const third = maybeTriggerAutoGapSync(true, "repeat check", {
      runner,
      nowMs: Date.now(),
    });
    assert.equal(third.triggered, false);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    resetAutoSyncStateForTests();
  }
});

test("maybeTriggerAutoGapSync does nothing when has_gap is false", () => {
  resetAutoSyncStateForTests();
  let called = false;
  const runner: BridgeRunner = async () => {
    called = true;
    return { ok: true };
  };
  const res = maybeTriggerAutoGapSync(false, "no gap", { runner });
  assert.equal(res.triggered, false);
  assert.equal(called, false);
  assert.equal(getAutoSyncStatus().status, "idle");
});

test("buildAutoOpenUiBlockFromTools emits CandlestickWidget for screen_universe_momentum top leader", () => {
  const block = buildAutoOpenUiBlockFromTools([
    {
      tool: "screen_universe_momentum",
      status: "ok",
      arguments: { lookback_days: "63" },
      preview: "Screened 501 symbols (63d): WELSPUNLIV(51.43%), PVRINOX(38.37%)",
    },
  ]);

  assert.ok(block.includes('chart1 = CandlestickWidget("WELSPUNLIV", "3M", "1d", 400)'));
});

test("targeted syncDatalakeGaps does not block subsequent full-universe auto gap sync", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  try {
    process.env.CORE_API_URL = "http://core.test";
    const gapCalls: Array<Record<string, unknown>> = [];
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/lake/gap-sync/status")) {
        return new Response(
          JSON.stringify({ gap_sync_status: { status: "completed", last_report: { ok: true, written: 10, converged: true }, last_error: null } }),
          { status: 200 },
        );
      }
      if (url.includes("/api/lake/gap-sync")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        gapCalls.push(body);
        if (body.wait === false) {
          return new Response(JSON.stringify({ started: true, already_running: false }), { status: 200 });
        }
        return new Response(JSON.stringify({ ok: true, written: 10, converged: true }), { status: 200 });
      }
      if (url.includes("/api/lake/momentum")) {
        return new Response(
          JSON.stringify({
            ok: true,
            has_gap: true,
            data_max_date: "2026-12-02",
            expected_last_closed_date: "2026-12-04",
            rows: [],
          }),
          { status: 200 },
        );
      }
      throw new Error(`unexpected url ${url}`);
    }) as typeof fetch;
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };

    await syncDatalakeGaps({ symbols: ["TCS"], lookback_days: 7, wait: true }, { runner });
    const screenRes = await screenUniverseMomentum({ lookback_days: 63 }, { runner });
    assert.equal(screenRes.auto_gap_sync_triggered, true);

    await new Promise((r) => setTimeout(r, 10));
    assert.equal(gapCalls.length, 2);
    assert.deepEqual(gapCalls[0].symbols, ["TCS"]);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    resetAutoSyncStateForTests();
  }
});

test("getDatalakeCandles normalizes core response and falls back to unavailable", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  try {
    process.env.CORE_API_URL = "http://core.test";
    let mode: "ok" | "empty" = "ok";
    globalThis.fetch = (async () => {
      if (mode === "ok") {
        return new Response(
          JSON.stringify({
            ok: true,
            source: "datalake",
            bars: [{ time: "2026-11-06", open: 230, high: 242, low: 229, close: 240.78, volume: 1000 }],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ ok: true, source: "unavailable", bars: [] }), { status: 200 });
    }) as typeof fetch;
    const ok = await getDatalakeCandles("NSE:WELSPUNLIV", 63);
    assert.equal(ok.source, "datalake");
    assert.equal(ok.bars.length, 1);

    mode = "empty";
    const miss = await getDatalakeCandles("UNKNOWN", 63);
    assert.equal(miss.source, "unavailable");
    assert.deepEqual(miss.bars, []);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
  }
});

test("backtestIntradayScreener registers StoredRun in backtestData and triggers gap sync if stale", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  try {
    process.env.CORE_API_URL = "http://core.test";
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/lake/intraday-screener/backtest")) {
        return new Response(
          JSON.stringify({
            ok: true,
            source: "datalake",
            universe_count: 501,
            period: { start_date: "2026-10-01", end_date: "2026-11-06", trading_days_evaluated: 25, days_with_signals: 2 },
            rules: { scan_time: "09:45", entry_time: "09:50", exit_time: "15:15" },
            metrics: {
              final_value: 103200,
              total_return: 0.032,
              annual_return: 0.35,
              max_drawdown: -0.012,
              sharpe: 2.1,
              volatility: 0.14,
              win_rate: 0.65,
              trade_count: 10,
            },
            equity_curve: [
              { time: "2026-10-01", equity: 101000, drawdown: 0 },
              { time: "2026-10-02", equity: 99788, drawdown: -0.012 },
              { time: "2026-10-05", equity: 103200, drawdown: 0 },
            ],
            sample_trades: [
              { date: "2026-10-01", symbol: "SAILIFE", side: "BUY", entry_px: 1700, exit_px: 1735, exit_reason: "TIME", ret_pct: 1.96, rel_vol: 12.4, gap_pct: 2.1 },
            ],
            data_max_date: "2026-11-06",
            expected_last_closed_date: "2026-12-04",
            has_gap: false,
          }),
          { status: 200 },
        );
      }
      throw new Error(`unexpected url ${url}`);
    }) as typeof fetch;
    const runner: BridgeRunner = async () => ({ ok: true, converged: true });

    const res = await backtestIntradayScreener({ scan_time: "09:45", entry_time: "09:50", exit_time: "15:15" }, { runner });
    assert.equal(res.ok, true);
    assert.ok(typeof res.run_id === "string" && res.run_id.startsWith("run_scr_"));
    const stored = getStoredRun(String(res.run_id));
    assert.ok(stored, "run_id must be retrievable via getStoredRun");
    assert.equal(stored.codes[0], "SAILIFE");
    assert.equal((stored.data.metrics as Record<string, number>).trade_count, 10);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    resetAutoSyncStateForTests();
  }
});

test("partial gap_sync (converged: false) allows retry after 60s instead of 15-minute lockout", async () => {
  resetAutoSyncStateForTests();
  const runner: BridgeRunner = async (command) => {
    if (command === "gap_sync") {
      return { ok: true, converged: false, written: 1000 };
    }
    return { ok: true, has_gap: true, data_max_date: "2026-11-06", expected_last_closed_date: "2026-12-04", rows: [] };
  };

  const first = maybeTriggerAutoGapSync(true, "initial partial", { runner });
  assert.equal(first.triggered, true);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(getAutoSyncStatus().status, "completed");

  const tooSoon = maybeTriggerAutoGapSync(true, "10s later", { runner, nowMs: Date.now() + 10_000 });
  assert.equal(tooSoon.triggered, false);

  const after65s = maybeTriggerAutoGapSync(true, "65s later", { runner, nowMs: Date.now() + 65_000 });
  assert.equal(after65s.triggered, true);
  await new Promise((r) => setTimeout(r, 10));
  resetAutoSyncStateForTests();
});

// P1 lake door: via marker + LAKE_BRIDGE_FALLBACK flag (spec 0007 slice 1).
// Bridge spawn is asserted through the injected BridgeRunner, the same
// mechanism the suites above use; fetch is mocked for the core route.
const realFetchForLake = globalThis.fetch;

function mockCoreFetch(respond: () => Response): string[] {
  const seen: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    seen.push(String(input));
    return respond();
  }) as typeof fetch;
  return seen;
}

function coreOkResponse(payload: Record<string, unknown>): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

test("queryDatalakeSql core success carries via=core and never spawns the bridge", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() =>
      coreOkResponse({
        ok: true,
        source: "datalake",
        columns: ["x"],
        rows: [[1]],
        row_count: 1,
        truncated: false,
        point_in_time_safe: true,
      }),
    );
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await queryDatalakeSql({ sql: "SELECT 1 AS x", limit: 5 }, { runner });
    assert.equal(result.via, "core");
    assert.equal(result.ok, true);
    assert.deepEqual(result.rows, [[1]]);
    assert.equal(bridgeCalls, 0);
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("queryDatalakeSql core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await queryDatalakeSql({ sql: "SELECT 1 AS x" }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("queryDatalakeSql core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable and never spawns the bridge", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await queryDatalakeSql({ sql: "SELECT 1 AS x" }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("queryDatalakeSql passes core guardrail refusal through as via=core without a bridge re-run", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() =>
      coreOkResponse({ ok: false, error: "query_not_allowed", detail: "DROP TABLE is not allowed" }),
    );
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await queryDatalakeSql({ sql: "DROP TABLE ohlcv" }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "query_not_allowed");
    assert.equal(result.via, "core");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

// P1 slice 2: market breadth switches to core behind the same fallback flag.
// Auto-sync on has_gap must keep working on both transports, so bridge
// results with has_gap true need the gap_sync runner to settle.
const breadthBridgeResult = {
  ok: true,
  source: "datalake",
  dma: 20,
  universe_count: 501,
  data_max_date: "2026-12-04",
  latest_breadth_date: "2026-12-04",
  expected_last_closed_date: "2026-12-04",
  has_gap: false,
  rows: [{ date: "2026-12-04", advances: 300, declines: 180, pct_above_dma: 55.5 }],
};

test("getMarketBreadth core success carries via=core and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() => coreOkResponse(breadthBridgeResult));
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getMarketBreadth({ dma: 20, days: 1 }, { runner });
    assert.equal(result.via, "core");
    assert.equal(result.ok, true);
    assert.equal((result.rows as unknown[]).length, 1);
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.ok(result.gap_sync_status);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen[0].includes("/api/lake/breadth"));
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("getMarketBreadth core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getMarketBreadth({ dma: 20, days: 1 }, { runner });
    assert.equal(result.via, "none");
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("getMarketBreadth core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getMarketBreadth({ dma: 20, days: 1 }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.ok(result.gap_sync_status);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

// P1 slice 3: universe momentum switches to core behind the same fallback
// flag. Auto-sync post-processing stays BFF-side on both transports.
const momentumCoreResult = {
  ok: true,
  source: "datalake",
  direction: "strong",
  lookback_days: 63,
  universe_count: 501,
  evaluated_symbols: 480,
  stale_symbols_count: 0,
  min_symbol_last_date: "2026-12-04",
  data_max_date: "2026-12-04",
  expected_last_closed_date: "2026-12-04",
  has_gap: false,
  rows: [{ symbol: "TCS", ret_window_pct: 12.3 }],
};

test("screenUniverseMomentum core success carries via=core and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() => coreOkResponse(momentumCoreResult));
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await screenUniverseMomentum(
      { lookback_days: 63, direction: "strong", limit: 15, min_price: 20 },
      { runner },
    );
    assert.equal(result.via, "core");
    assert.equal(result.ok, true);
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.ok(result.gap_sync_status);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen[0].includes("/api/lake/momentum"));
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("screenUniverseMomentum core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await screenUniverseMomentum({ lookback_days: 63, limit: 5 }, { runner });
    assert.equal(result.via, "none");
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("screenUniverseMomentum core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await screenUniverseMomentum({ lookback_days: 63, limit: 5 }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.ok(result.gap_sync_status);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

// P1 slice 4: intraday screener family. The typed lake normalizer drops
// has_gap/expected dates and must never trigger gap sync; run/backtest
// keep BFF post-processing. Validation refusals pass through via=core.
const intradayLakeResult = {
  ok: true,
  source: "datalake",
  universe_count: 501,
  evaluated_symbols: 480,
  advances: 300,
  declines: 180,
  above_sma20_count: 240,
  pct_above_sma20: 50,
  lagging_symbols_count: 0,
  data_max_date: "2026-12-04",
  expected_last_closed_date: "2026-12-04",
  has_gap: true,
  rows: [{ symbol: "TCS", last_close: 100 }],
};

test("getIntradayScreenerLake core success normalizes without via leak or gap sync", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() => coreOkResponse(intradayLakeResult));
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getIntradayScreenerLake(
      { limit: 45, min_price: 20, min_avg_volume: 50_000 },
      { runner },
    );
    assert.equal(result.ok, true);
    assert.equal(result.universe_count, 501);
    assert.equal(result.rows.length, 1);
    assert.equal((result as Record<string, unknown>).via, undefined);
    assert.equal((result as Record<string, unknown>).has_gap, undefined);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen[0].includes("/api/lake/intraday-screener"));
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("getIntradayScreenerLake core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getIntradayScreenerLake({ limit: 5 }, { runner });
    assert.equal(result.ok, false);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("getIntradayScreenerLake core failure with LAKE_BRIDGE_FALLBACK=0 returns typed unavailable without spawn", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getIntradayScreenerLake({ limit: 5 }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.universe_count, 0);
    assert.deepEqual(result.rows, []);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

const runScreenerResult = {
  ok: true,
  source: "datalake",
  as_of_date: "2026-12-04",
  scan_time: "09:45",
  direction: "long",
  universe_count: 501,
  data_max_date: "2026-12-04",
  expected_last_closed_date: "2026-12-04",
  has_gap: false,
  rows: [{ symbol: "TCS", rel_vol: 2.1 }],
};

test("runIntradayScreener core success carries via=core and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() => coreOkResponse(runScreenerResult));
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await runIntradayScreener({ scan_time: "09:45", max_picks: 5 }, { runner });
    assert.equal(result.via, "core");
    assert.equal(result.ok, true);
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.ok(result.gap_sync_status);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen[0].includes("/api/lake/intraday-screener/run"));
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("runIntradayScreener core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await runIntradayScreener({ scan_time: "09:45" }, { runner });
    assert.equal(result.via, "none");
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("runIntradayScreener core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable without spawn", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await runIntradayScreener({ scan_time: "09:45" }, { runner });
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(result.auto_gap_sync_triggered, false);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("backtestIntradayScreener core validation refusal passes through via=core without bridge re-run", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() =>
      coreOkResponse({
        ok: false,
        error: "look_ahead_bias",
        detail: "entry_time (09:45) must be >= scan_time (09:50) to avoid look-ahead bias.",
      }),
    );
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await backtestIntradayScreener(
      { scan_time: "09:50", entry_time: "09:45", exit_time: "15:15" },
      { runner },
    );
    assert.equal(result.ok, false);
    assert.equal(result.error, "look_ahead_bias");
    assert.equal(result.via, "core");
    assert.equal(result.run_id, undefined);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("backtestIntradayScreener core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await backtestIntradayScreener(
      { scan_time: "09:45", entry_time: "15:15", exit_time: "09:50" },
      { runner },
    );
    assert.equal(result.via, "none");
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("backtestIntradayScreener core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable without spawn", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await backtestIntradayScreener(
      { scan_time: "09:45", entry_time: "09:50", exit_time: "15:15" },
      { runner },
    );
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(result.via, "none");
    assert.equal(result.run_id, undefined);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

// P1 slice 5: datalake candles. The typed return keeps only bars/source;
// via stays on the raw path insight only and never leaks into the gate.
const candlesCoreResult = {
  ok: true,
  source: "datalake",
  symbol: "TCS",
  interval: "5m",
  bars: [{ time: "2026-12-04 09:15", open: 100, high: 101, low: 99, close: 100.5, volume: 1000 }],
};

test("getDatalakeCandles core success returns datalake bars without spawn", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() => coreOkResponse(candlesCoreResult));
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getDatalakeCandles("NSE:TCS.NS", 5, { runner, interval: "5m" });
    assert.equal(result.source, "datalake");
    assert.equal(result.bars.length, 1);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen[0].includes("/api/lake/candles"));
    assert.equal(seen.length, 1);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("getDatalakeCandles core failure returns unavailable and never spawns (bridge retired)", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getDatalakeCandles("TCS", 5, { runner, interval: "5m" });
    assert.equal(result.source, "unavailable");
    assert.deepEqual(result.bars, []);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("getDatalakeCandles core failure with LAKE_BRIDGE_FALLBACK=0 returns unavailable without spawn", async () => {
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await getDatalakeCandles("TCS", 5, { runner, interval: "5m" });
    assert.equal(result.source, "unavailable");
    assert.deepEqual(result.bars, []);
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
  }
});

test("syncDatalakeGaps core success returns report and never spawns the bridge", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    const seen = mockCoreFetch(() =>
      coreOkResponse({ ok: true, converged: true, written: 42, gap_sync_status: { status: "completed" } }),
    );
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await syncDatalakeGaps(
      { symbols: ["TCS"], lookback_days: 7, wait: true },
      { runner },
    );
    assert.equal(result.ok, true);
    assert.equal(result.written, 42);
    assert.equal(bridgeCalls, 0);
    assert.ok(seen.some((url) => url.includes("/api/lake/gap-sync")));
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("syncDatalakeGaps core failure with LAKE_BRIDGE_FALLBACK=0 returns lake_unavailable without spawn", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    process.env.LAKE_BRIDGE_FALLBACK = "0";
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async () => {
      bridgeCalls += 1;
      return { ok: true };
    };
    const result = await syncDatalakeGaps(
      { symbols: ["TCS"], lookback_days: 7, wait: true },
      { runner },
    );
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});

test("syncDatalakeGaps core failure returns typed unavailable and never spawns (bridge retired)", async () => {
  resetAutoSyncStateForTests();
  const savedCoreUrl = process.env.CORE_API_URL;
  const savedFallback = process.env.LAKE_BRIDGE_FALLBACK;
  try {
    process.env.CORE_API_URL = "http://core.test";
    delete process.env.LAKE_BRIDGE_FALLBACK;
    mockCoreFetch(() => {
      throw new Error("ECONNREFUSED");
    });
    let bridgeCalls = 0;
    const runner: BridgeRunner = async (command) => {
      bridgeCalls += 1;
      assert.equal(command, "gap_sync");
      return { ok: true, converged: true, written: 7 };
    };
    const result = await syncDatalakeGaps(
      { symbols: ["TCS"], lookback_days: 7, wait: true },
      { runner },
    );
    assert.equal(result.ok, false);
    assert.equal(result.error, "lake_unavailable");
    assert.equal(bridgeCalls, 0);
  } finally {
    globalThis.fetch = realFetchForLake;
    if (savedCoreUrl === undefined) delete process.env.CORE_API_URL;
    else process.env.CORE_API_URL = savedCoreUrl;
    if (savedFallback === undefined) delete process.env.LAKE_BRIDGE_FALLBACK;
    else process.env.LAKE_BRIDGE_FALLBACK = savedFallback;
    resetAutoSyncStateForTests();
  }
});
