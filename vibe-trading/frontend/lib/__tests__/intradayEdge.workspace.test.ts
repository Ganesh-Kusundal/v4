import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({
  api: {
    getDeskState: vi.fn(),
    putDeskState: vi.fn(),
    importDeskCandidates: vi.fn(),
    refreshDeskCandidates: vi.fn(),
    confirmDeskProposal: vi.fn(),
  },
}));

import { api } from "../api";
import { ApiError } from "../client";
import {
  confirmIntradayOrder,
  fetchIntradayWorkspace,
  importIndianCandidateFromMarket,
  refreshIndianCandidates,
  saveIntradayWorkspace,
  WorkspaceConflictError,
} from "../intradayEdge";

const WIRE = {
  revision: 4,
  no_trade_banner: false,
  passing_count: 0,
  watchlist_count: 0,
  trading_day: {
    date: "2026-12-18",
    macro_context: {
      us_markets_change_pct: 1.2,
      gift_nifty_bias: "Positive",
      crude_oil_trend: "Down",
      dollar_index_trend: "Flat",
      overall_sentiment: "Bullish",
    },
    routine_progress: {
      pre_market_prep_done: true,
      news_scan_done: false,
      post_open_scan_done: false,
      five_point_filter_done: false,
      watchlist_finalized: false,
      position_sizing_done: false,
    },
  },
  journal_entries: [{ id: "jrn_001", symbol: "EXAMPLEBANK", result: "Profit", pnl: 2000, process_followed: true }],
  candidates: [] as unknown[],
  sectors: [],
  import_errors: {},
};

const RELIANCE_WIRE = {
  record: {
    id: "RELIANCE",
    symbol: "RELIANCE",
    sector: "Energy",
    status: "RAW",
    source: "Top Gainers",
    current_price: 500,
    day_change_pct: 2,
    attest: { catalyst_description: "Gainers" },
    evidence: {
      name: "Reliance Industries",
      gap_pct: 1.5,
      nifty_change_pct: 0.4,
      near_52week_extreme: true,
      metrics: { volume_pace_ratio: 2.3 },
    },
    market: { avg_daily_volume: 5200000 },
  },
  gate_result: {},
  plan: {},
};

beforeEach(() => vi.resetAllMocks());

describe("intraday workspace over the server desk", () => {
  it("reads macro, routine and journal from the server, not defaults", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    expect(ws.revision).toBe(4);
    expect(ws.state.tradingDay.macroContext.overallSentiment).toBe("Bullish");
    expect(ws.state.tradingDay.routineProgress.preMarketPrepDone).toBe(true);
    expect(ws.state.journalEntries[0].id).toBe("jrn_001");
  });

  it("saves with the last revision it saw", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    vi.mocked(api.putDeskState).mockResolvedValue({ ...WIRE, revision: 5 });
    const ws = await fetchIntradayWorkspace();
    const saved = await saveIntradayWorkspace(ws.state);
    expect(vi.mocked(api.putDeskState).mock.calls[0][0].revision).toBe(4);
    expect(saved.revision).toBe(5);
  });

  it("serialises back-to-back saves: revisions N then N+1, no 409", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    vi.mocked(api.putDeskState)
      .mockImplementationOnce(async () => {
        await gate;
        return { ...WIRE, revision: 5 };
      })
      .mockResolvedValueOnce({ ...WIRE, revision: 6 });
    const first = saveIntradayWorkspace(ws.state);
    const second = saveIntradayWorkspace(ws.state);
    await Promise.resolve();
    expect(vi.mocked(api.putDeskState)).toHaveBeenCalledTimes(1);
    release();
    await Promise.all([first, second]);
    expect(vi.mocked(api.putDeskState).mock.calls.map((c) => c[0].revision)).toEqual([4, 5]);
  });

  it("a failed save does not block the next one", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    vi.mocked(api.putDeskState)
      .mockRejectedValueOnce(new ApiError("boom", 500))
      .mockResolvedValueOnce({ ...WIRE, revision: 5 });
    const bad = saveIntradayWorkspace(ws.state);
    const good = saveIntradayWorkspace(ws.state);
    await expect(bad).rejects.toBeInstanceOf(ApiError);
    expect((await good).revision).toBe(5);
  });

  it("turns a 409 into WorkspaceConflictError", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    vi.mocked(api.putDeskState).mockRejectedValue(new ApiError("stale revision", 409, "stale_revision"));
    await expect(saveIntradayWorkspace(ws.state)).rejects.toBeInstanceOf(WorkspaceConflictError);
  });

  it("a save queued before an import landed is refused, not sent with the fresh revision", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    vi.mocked(api.putDeskState).mockImplementationOnce(async () => {
      await gate;
      throw new ApiError("stale revision", 409, "stale_revision");
    });
    vi.mocked(api.importDeskCandidates).mockResolvedValue({ ...WIRE, revision: 5, candidates: [RELIANCE_WIRE] });
    const a = saveIntradayWorkspace(ws.state);
    const b = saveIntradayWorkspace(ws.state); // draft built before the import
    await importIndianCandidateFromMarket({ symbol: "RELIANCE" });
    release();
    await expect(a).rejects.toBeInstanceOf(WorkspaceConflictError);
    await expect(b).rejects.toBeInstanceOf(WorkspaceConflictError);
    expect(vi.mocked(api.putDeskState)).toHaveBeenCalledTimes(1);
  });

  it("a save queued behind a 409 is not sent on the stale view", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    const ws = await fetchIntradayWorkspace();
    vi.mocked(api.putDeskState).mockRejectedValueOnce(new ApiError("stale revision", 409, "stale_revision"));
    const a = saveIntradayWorkspace(ws.state);
    const b = saveIntradayWorkspace(ws.state);
    await expect(a).rejects.toBeInstanceOf(WorkspaceConflictError);
    await expect(b).rejects.toBeInstanceOf(WorkspaceConflictError);
    expect(vi.mocked(api.putDeskState)).toHaveBeenCalledTimes(1);
  });

  it("imports through the server and returns the measured candidate", async () => {
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    vi.mocked(api.importDeskCandidates).mockResolvedValue({ ...WIRE, revision: 5, candidates: [RELIANCE_WIRE] });
    const res = await importIndianCandidateFromMarket({ symbol: "RELIANCE", source: "Top Gainers" });
    expect(vi.mocked(api.importDeskCandidates)).toHaveBeenCalledWith(
      expect.objectContaining({ symbols: ["RELIANCE"], source: "Top Gainers" }),
    );
    expect(res.candidate.filters.liquidity.avgDailyVolume).toBe(5200000);
    expect(res.candidate.currentPrice).toBe(500);
    expect(res.candidate.name).toBe("Reliance Industries");
    expect(res.candidate.gapPct).toBe(1.5);
    expect(res.candidate.near52WeekExtreme).toBe(true);
    expect(res.candidate.source).toBe("Top Gainers");
    expect(res.candidate.filters.liquidity.volumePaceRatio).toBe(2.3);
    expect(res.candidate.filters.catalyst.description).toBe("Gainers");
  });

  it("refreshes only the ids it is given", async () => {
    vi.mocked(api.refreshDeskCandidates).mockResolvedValue(WIRE);
    await refreshIndianCandidates(["A"]);
    expect(vi.mocked(api.refreshDeskCandidates)).toHaveBeenCalledWith({ ids: ["A"] });
  });

  it("does not report an uncertain confirm as a submitted order", async () => {
    vi.mocked(api.confirmDeskProposal).mockResolvedValue({ proposal_id: "p1", status: "uncertain" });
    await expect(confirmIntradayOrder("p1")).rejects.toThrow(/may or may not be placed/);
  });

  it("returns the order id of a confirmed order", async () => {
    vi.mocked(api.confirmDeskProposal).mockResolvedValue({ order_id: "o1", status: "OPEN" });
    vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
    expect((await confirmIntradayOrder("p1")).orderId).toBe("o1");
  });
});
