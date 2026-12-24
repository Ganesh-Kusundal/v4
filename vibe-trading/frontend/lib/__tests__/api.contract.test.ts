import { afterEach, describe, expect, it, vi } from "vitest";

async function loadApiModule() {
  vi.resetModules();
  return import("../api");
}

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe("generated-client contract at the api boundary", () => {
  it("lifts metrics and equity verbatim from a core run record", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      run_id: "run-1",
      status: "completed",
      mode: "backtested",
      fill_model: "simulated",
      spec_hash: "abc",
      created_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:01:00Z",
      report_worthy: true,
      error: null,
      result: {
        metrics: { total_return: 0.12, sharpe: 1.4, max_drawdown: -0.05, num_trades: 9 },
        equity_curve: [
          { time: 1700000000, value: 100000 },
          { time: 1700086400, value: 112000 },
        ],
        trades: [{ time: 1700000000, side: "BUY", price: 2500.5, qty: 4, reason: "signal" }],
      },
    })));
    const { api } = await loadApiModule();
    const run = await api.getRun("run-1");
    expect(run.run_id).toBe("run-1");
    expect(run.mode).toBe("backtested");
    expect(run.fill_model).toBe("simulated");
    expect(run.metrics?.total_return).toBe(0.12);
    expect(run.equity_curve).toEqual([
      { time: "1700000000", equity: 100000, drawdown: "" },
      { time: "1700086400", equity: 112000, drawdown: "" },
    ]);
    expect(run.trade_markers?.[0].price).toBe(2500.5);
  });

  it("passes the core runs list through with mode and fill model", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse([
      {
        run_id: "run-2", status: "completed", mode: "screened", fill_model: "simulated",
        created_at: "2026-01-02T00:00:00Z", total_return: 0.03, sharpe: null,
      },
    ])));
    const { api } = await loadApiModule();
    const runs = await api.listRuns();
    expect(runs).toHaveLength(1);
    expect(runs[0].mode).toBe("screened");
    expect(runs[0].fill_model).toBe("simulated");
  });

  it("builds the portfolio snapshot from the one /api/portfolio read", async () => {
    const fetchMock = vi.fn(async (_url: string) =>
      jsonResponse({
        mode: "paper",
        account: { balance: 50000, equity: 150000, margin: 10000, currency: "INR" },
        positions: [
          {
            instrument: "NSE:RELIANCE", quantity: 10, avg_price: 2400, mark_price: 2500, market_value: 25000,
            unrealized_pnl: 1000, realized_pnl: 0, ts: 1767225600000, mark_source: "LTP",
          },
          { instrument: "NSE:TCS", quantity: -5, avg_price: 3000, unrealized_pnl: 0, realized_pnl: 0 },
        ],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const { snapshot } = await api.getPortfolio();
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(["/api/portfolio"]);
    expect(snapshot?.totals.inr).toBe(150000);
    expect(snapshot?.accounts[0].broker_account?.balance).toBe(50000);
    expect(snapshot?.positions).toHaveLength(2);
    expect(snapshot?.positions[0]).toMatchObject({
      symbol: "RELIANCE", quantity: 10, market_value: 25000, priced: true, updated_at: "2026-01-01T00:00:00.000Z",
    });
    expect(snapshot?.positions[1]).toMatchObject({
      symbol: "TCS", quantity: -5, market_value: null, priced: false, position_kind: "position",
    });
    expect(snapshot?.mode).toBe("paper");
    expect(Number.isNaN(Date.parse(snapshot!.created_at))).toBe(false);
  });

  it("reports a failed portfolio read instead of an empty portfolio", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 503 })));
    const { api } = await loadApiModule();
    await expect(api.getPortfolio()).rejects.toMatchObject({ status: 503 });
  });
});

describe("saved workspace and instrument search", () => {
  it("reads a saved document, URL-encoding its id, and answers null when there is none", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ layout_id: "workspace:drawings:NSE:M%26M", data: { a: 1 }, revision: 3 }))
      .mockResolvedValueOnce(new Response("{}", { status: 404 }))
      .mockResolvedValueOnce(new Response("{}", { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    await expect(api.getSavedWorkspace("workspace:drawings:NSE:M%26M")).resolves.toMatchObject({ data: { a: 1 }, revision: 3 });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/charts/workspace/workspace%3Adrawings%3ANSE%3AM%2526M");
    await expect(api.getSavedWorkspace("workspace:layout")).resolves.toBeNull();
    await expect(api.getSavedWorkspace("workspace:layout")).rejects.toMatchObject({ status: 500 });
  });

  it("puts the document with its revision and force", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ layout_id: "workspace:layout", revision: 4 }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const body = { data: { v: 1 }, revision: 3, force: false };
    await expect(api.putSavedWorkspace("workspace:layout", body)).resolves.toMatchObject({ revision: 4 });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/charts/workspace/workspace%3Alayout");
    expect(fetchMock.mock.calls[0][1].method).toBe("PUT");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(body);
  });

  it("lets a save outlive the page unless its body is too large in UTF-8 for the browser to allow it", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ layout_id: "workspace:layout", revision: 4 }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const save = (text: string) => api.putSavedWorkspace("workspace:layout", { data: { text }, revision: 3, force: false });
    await save("x".repeat(59_000));
    await save("x".repeat(60_000));
    await save("\u20b9".repeat(25_000)); // the rupee sign: 25,000 characters, 75,000 bytes
    const sent = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(sent.map(([, init]) => init.keepalive)).toEqual([true, false, false]);
  });

  it("searches instruments", async () => {
    const rows = [{ instrument_id: "NSE:M&M", symbol: "M&M", exchange: "NSE", asset_class: "equity" }];
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(rows));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    await expect(api.searchInstruments("M&M")).resolves.toEqual(rows);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/market/instruments?q=M%26M");
  });

  it("reads a universe's stocks", async () => {
    const rows = [{ instrument_id: "NSE:M&M", symbol: "M&M", exchange: "NSE", asset_class: "equity" }];
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(rows));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    await expect(api.getUniverse("nifty500")).resolves.toEqual(rows);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/market/universe/nifty500");
  });

  it("asks the screener for facts on the named stocks, and reads 'none stored' as no facts", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ rows: [{ symbol: "INFY" }] }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error: "no_matching_existing_symbols" }), { status: 404 }))
      .mockResolvedValueOnce(new Response("{}", { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    await expect(api.getStockFacts({ symbols: ["INFY"] })).resolves.toEqual([{ symbol: "INFY" }]);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/lake/intraday-screener");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ symbols: ["INFY"], order_by: "rank" });
    await expect(api.getStockFacts({ symbols: ["NOPE"] })).resolves.toEqual([]);
    await expect(api.getStockFacts({ order_by: "pace", limit: 20 })).rejects.toMatchObject({ status: 500 });
  });

  it("does not read a 404 as 'no facts' when no stocks were named", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error: "empty_datalake" }), { status: 404 })));
    const { api } = await loadApiModule();
    await expect(api.getStockFacts({ order_by: "pace", limit: 10 })).rejects.toMatchObject({ status: 404 });
  });
});
