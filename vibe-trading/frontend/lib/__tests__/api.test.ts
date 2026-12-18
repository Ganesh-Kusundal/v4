import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api";

async function loadApiModule() {
  vi.resetModules();
  return import("../api");
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("generated client", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => ""),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("downloads the core portfolio CSV bytes from the schema path", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("symbol,qty\nRELIANCE,10\n", { headers: { "content-type": "text/csv" } }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const blob = await api.downloadPortfolioCsv();
    expect(await blob.text()).toContain("RELIANCE");
    expect(fetchMock).toHaveBeenCalledWith("/api/portfolio/export.csv", expect.objectContaining({ method: "GET" }));
  });

  it("preserves the structured T4 error envelope (code, message, correlation_id)", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      error: {
        code: "connection_in_use",
        message: "remove this connection from the portfolio before deleting it",
        correlation_id: "corr-1",
      },
    }, 400)));
    const { api } = await loadApiModule();
    await expect(api.deleteSession("main-alpaca")).rejects.toMatchObject({
      status: 400,
      code: "connection_in_use",
      message: "remove this connection from the portfolio before deleting it",
      correlationId: "corr-1",
    });
  });

  it("translates the server's message-size error into a recovery instruction", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      error: { code: "message_too_long", max_length: 100_000, message: "Shorten input" },
    }, 422)));
    const { api } = await loadApiModule();
    await expect(api.sendMessage("session", "oversized")).rejects.toMatchObject({
      status: 422, code: "message_too_long", message: expect.stringContaining("Shorten it"),
    });
  });

  it("rejects non-JSON responses with a descriptive error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("<!doctype html><html><body>SPA</body></html>", {
          status: 200,
          headers: { "content-type": "text/html" },
        }),
      ),
    );
    const { api } = await loadApiModule();
    await expect(api.listSessions()).rejects.toMatchObject({
      name: "ApiError",
      status: 200,
      message: expect.stringContaining("Expected JSON from /api/agent/sessions, got text/html"),
    } satisfies Partial<ApiError>);
  });

  it("never sends a stored API key and calls the core sessions path", async () => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => "remote-test-key"),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    const { api } = await loadApiModule();
    await expect(api.listSessions()).resolves.toEqual([]);
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(fetchMock.mock.calls[0][0]).toBe("/api/agent/sessions");
    expect(init.headers).toBeUndefined();
  });

  it("maps core SessionOut rows to session items", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse([
      { id: "s1", title: "One", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-02T00:00:00Z", message_count: 3 },
    ])));
    const { api } = await loadApiModule();
    await expect(api.listSessions()).resolves.toEqual([
      { session_id: "s1", title: "One", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-02T00:00:00Z" },
    ]);
  });

  it("resolves authorization errors through the active i18n key", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({
        error: { code: "unauthorized", message: "server fallback", correlation_id: "c-9" },
      }, 401)),
    );

    const apiModule = await loadApiModule();
    const { default: i18n } = await import("@/i18n");
    i18n.addResource("en", "translation", "agent.authRequired", "Add an API key in Settings.");
    await i18n.changeLanguage("en");

    expect(apiModule.AUTH_REQUIRED_MESSAGE).toBe("Add an API key in Settings.");
    await expect(apiModule.api.listSessions()).rejects.toMatchObject({
      status: 401,
      message: "Add an API key in Settings.",
    } satisfies Partial<ApiError>);
  });
});

describe("API failure recovery", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubEnv("VITE_API_TIMEOUT_MS", "1000");
    vi.stubGlobal("localStorage", { getItem: () => "", setItem: vi.fn(), removeItem: vi.fn() });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  function hangUntilAbort(signal: AbortSignal) {
    return new Promise<never>((_, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    });
  }

  it("bounds a stalled conversation-list request and clears its timer", async () => {
    vi.stubGlobal("fetch", vi.fn((_url, init) => hangUntilAbort(init.signal)));
    const { api } = await loadApiModule();
    const pending = expect(api.listSessions()).rejects.toMatchObject({
      code: "request_timeout", message: expect.stringContaining("timed out"),
    });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps the timeout active while reading a stalled response body", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url, init) => ({
      ok: true,
      text: () => hangUntilAbort(init.signal),
    })));
    const { api } = await loadApiModule();
    const pending = expect(api.listSessions()).rejects.toMatchObject({ code: "request_timeout" });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
  });

  it("explains a failed server connection in the active locale", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const { api } = await loadApiModule();
    await expect(api.listSessions()).rejects.toMatchObject({
      code: "network_error", message: expect.stringContaining("Check that it is running"),
    });
  });

  it("does not replay a timed-out write and reports its uncertain outcome", async () => {
    const fetchMock = vi.fn((_url, init) => hangUntilAbort(init.signal));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const pending = expect(api.renameSession("session", "new title")).rejects.toMatchObject({
      code: "request_timeout", message: expect.stringContaining("check the current state"),
    });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});

describe("toRunData backtest result", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", { getItem: vi.fn(() => ""), setItem: vi.fn(), removeItem: vi.fn() });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  const episodes = {
    basis: "equity_curve", duration_unit: "bars", recovery_rtol: 0, available: true, reason: null, total: 1,
    items: [{ depth: 0.01, peak: 1790141100, trough: 1790155500, recovery: null, duration_bars: 48 }],
    current: null,
  };
  const trip = {
    instrument: "NSE:ZZ", entry_time: 1790141400, exit_time: 1790155500, side: "LONG", qty: 98,
    entry_price: 1010.51, exit_price: 999.5, gross_pnl: -1078.98, return_pct: -1.0895,
    holding_minutes: 235, exit_reason: "stop",
  };

  it("keeps the server's numbers untouched", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      status: "success", run_id: "r1", mode: "backtested",
      result: {
        metrics: { total_return: -0.01, win_rate: null, net_profit: -1164.58 },
        equity_curve: [{ time: 1790135100, value: 100000, drawdown: -0.002 }],
        benchmark_curve: [{ time: 1790135100, value: 100000, drawdown: -0.001 }],
        trades: [{ time: 1790141400, side: "BUY", price: 1010.5, qty: 98, reason: "b", rejected: false, stop: 1006.4, target: null }],
        round_trips: [trip],
        drawdown_episodes: episodes,
        source: "datalake", bars_used: 69, fill_model: "simulated", square_off_applied: true,
      },
    })));
    const { api } = await loadApiModule();
    const run = await api.getRun("r1");
    expect(run.round_trips).toEqual([trip]);
    expect(run.round_trips?.[0].instrument).toBe("NSE:ZZ");
    expect(run.round_trips?.[0].exit_reason).toBe("stop");
    expect(run.metrics?.win_rate).toBeNull();
    expect(run.metrics?.net_profit).toBe(-1164.58);
    expect(run.equity_curve?.[0].drawdown).toBe(-0.002);
    expect(run.benchmark_curve).toHaveLength(1);
    expect(run.benchmark_curve?.[0].drawdown).toBe(-0.001);
    expect(run.drawdown_episodes).toEqual(episodes);
    expect(run.risk_xray).toBeUndefined();
    expect(run.bars_used).toBe(69);
    expect(run.source).toBe("datalake");
    expect(run.fill_model).toBe("simulated");
    expect(run.square_off_applied).toBe(true);
    // The server sends fill times as epoch-second numbers; the marker keeps them (it used to drop them to "").
    expect(run.trade_markers?.[0]).toMatchObject({ time: "1790141400", qty: 98, stop: 1006.4, target: null, rejected: false });
  });

  it("does not invent a risk panel or round trips for a run without them", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ status: "success", run_id: "r2", result: {} })));
    const { api } = await loadApiModule();
    const run = await api.getRun("r2");
    expect(run.risk_xray).toBeUndefined();
    expect(run.drawdown_episodes).toBeUndefined();
    expect(run.round_trips).toBeUndefined();
    expect(run.benchmark_curve).toBeUndefined();
  });
});

describe("backtesting lab client", () => {
  it("keys each indicator plot as id.plot and drops warm-up nulls", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      id: "boll", meta: {}, schema_version: "1.0.0",
      points: [{ time: 100, upper: null, lower: null }, { time: 400, upper: 12, lower: 8 }],
    })));
    const { api } = await loadApiModule();
    const series = await api.computeIndicator({ exchange: "NSE", symbol: "ZZ", interval: "5m", id: "boll", from: 1, to: 2 });
    expect(series).toEqual({ "boll.upper": [{ time: "400", value: 12 }], "boll.lower": [{ time: "400", value: 8 }] });
  });

  it("reads the backtestable strategies with their params", async () => {
    const backtestable = [{ id: "x_new", params: [{ name: "band", type: "float", default: 1.5 }] }];
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ strategies: [], scanners: [], backtestable, schema_version: "1.0.0" })));
    const { api } = await loadApiModule();
    expect(await api.getBacktestStrategies()).toEqual(backtestable);
  });
});

describe("options chain client", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", { getItem: vi.fn(() => ""), setItem: vi.fn(), removeItem: vi.fn() });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("maps the core expiries/pairs payload and sends the expiry as an ISO date", async () => {
    const epoch = Date.UTC(2026, 11, 24) / 1000;
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      underlying: "IDX:NIFTY",
      live: true,
      expiries: [{
        expiry: "2026-12-24",
        reference_price: "25607.3",
        atm_strike: "25600",
        pairs: [{
          strike: "25600",
          call: "NFO:NIFTY-24DEC-25600-CE",
          put: "NFO:NIFTY-24DEC-25600-PE",
          call_live: { ltp: "120.5", oi: "1000", volume: "50", greeks: { delta: 0.55 } },
          call_leg: { ltp: 118, bid: 119, ask: 121, iv: 0.14 },
          put_live: null,
          put_leg: { ltp: 95, iv: 0.16, greeks: { delta: -0.45 } },
        }],
      }],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const res = await api.getOptionsChain("NIFTY", epoch);

    expect(fetchMock.mock.calls[0][0]).toBe("/api/market/option-chain/NIFTY?expiry=2026-12-24");
    expect(res.ok).toBe(true);
    expect(res.source).toBe("live");
    expect(res.data).toMatchObject({
      ticker: "NIFTY",
      underlying_price: 25607.3,
      atm_strike: 25600,
      expiration: epoch,
      expirations: [epoch],
      calls_count: 1,
      puts_count: 1,
    });
    expect(res.data!.calls[0]).toMatchObject({
      contract_symbol: "NFO:NIFTY-24DEC-25600-CE",
      strike: 25600,
      last_price: 120.5,
      bid: 119,
      ask: 121,
      volume: 50,
      open_interest: 1000,
      implied_volatility: 0.14,
      delta: 0.55,
      expiration: epoch,
    });
    expect(res.data!.puts[0]).toMatchObject({
      contract_symbol: "NFO:NIFTY-24DEC-25600-PE",
      strike: 25600,
      last_price: 95,
      implied_volatility: 0.16,
      delta: -0.45,
    });
  });

  it("leaves spot and ATM null when the chain carries no reference price", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      underlying: "MCX:GOLD",
      expiries: [{
        expiry: "2026-12-30",
        reference_price: null,
        atm_strike: null,
        pairs: [{ strike: "120000", call: "MCX:GOLD-CE", put: "MCX:GOLD-PE" }],
      }],
    })));
    const { api } = await loadApiModule();
    const res = await api.getOptionsChain("MCX:GOLD");

    expect(res.source).toBe("core");
    expect(res.data?.underlying_price).toBeNull();
    expect(res.data?.atm_strike).toBeNull();
    expect(res.data?.calls[0]).toMatchObject({ strike: 120000, last_price: null, delta: null });
  });
});
