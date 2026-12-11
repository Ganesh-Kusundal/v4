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

  it("builds the portfolio snapshot only from server positions/holdings/account fields", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/positions") {
        return jsonResponse([{
          instrument: "NSE:RELIANCE", quantity: "10", avg_price: "2400", mark_price: "2500",
          unrealized_pnl: "1000", realized_pnl: "0", total_pnl: "1000",
          is_long: true, is_short: false, marked_at: "2026-01-01T00:00:00Z",
        }]);
      }
      if (url === "/holdings") {
        return jsonResponse([{ instrument_id: "NSE:TCS", quantity: 5 }]);
      }
      return jsonResponse({ balance: "50000", equity: "150000", margin: "10000" });
    });
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const { snapshot } = await api.getPortfolio();
    expect(snapshot?.totals.inr).toBe(150000);
    expect(snapshot?.accounts[0].broker_account?.balance).toBe(50000);
    expect(snapshot?.positions).toHaveLength(2);
    expect(snapshot?.positions[0]).toMatchObject({ symbol: "RELIANCE", quantity: 10, priced: true });
    expect(snapshot?.positions[1]).toMatchObject({ symbol: "TCS", quantity: 5, priced: false });
  });
});
