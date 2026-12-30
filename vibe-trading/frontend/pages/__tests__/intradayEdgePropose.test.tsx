/**
 * M2: the desk propose flow saves the current draft first and proposes the
 * candidate from the save's returned payload — the confirm card and the
 * server's bracket derive from the same saved plan, never from the stale
 * optimistic draft. A failed save aborts with a toast and never proposes.
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast, Toaster } from "sonner";
import { IntradayEdge } from "@/pages/IntradayEdge";
import { api } from "@/lib/api";
import {
  fetchIntradayBreadth,
  fetchIndianHeatmap,
  fetchIndianScreener,
  fetchIntradayWorkspace,
  importIndianCandidateFromMarket,
  proposeIntradayOrder,
  saveIntradayWorkspace,
  type IndianScreenerItem,
  type IntradayComputedPayload,
  type IntradayEdgeState,
  type IntradayOrderProposal,
  type IndianScreenerResponse,
  type IntradayWorkspacePayload,
  type PositionPlan,
  type StockCandidate,
} from "@/lib/intradayEdge";

vi.mock("@/hooks/useLiveQuotes", () => ({
  useLiveQuotes: () => ({ quotes: {}, status: "idle" as const, lastTickAt: null }),
}));

// Stands in for the scanner: one row whose button quick-adds DIXON.
vi.mock("@/components/intraday/LiveDeskView", () => ({
  LiveDeskView: ({ onQuickWatchlist }: { onQuickWatchlist: (item: IndianScreenerItem) => void }) => (
    <button
      type="button"
      onClick={() =>
        onQuickWatchlist({
          symbol: "DIXON",
          sector: "Consumer Durables",
          bucket: "Volume Shockers",
          volumeRatio: 5,
          atrPctOfPrice: 3.5,
          formattedPrice: "₹11,207.00",
        } as IndianScreenerItem)
      }
    >
      Add DIXON to Watchlist
    </button>
  ),
}));

vi.mock("@/lib/intradayEdge", async () => {
  const actual = await vi.importActual<typeof import("@/lib/intradayEdge")>("@/lib/intradayEdge");
  return {
    ...actual,
    fetchIntradayWorkspace: vi.fn(),
    fetchIndianScreener: vi.fn(),
    fetchIndianHeatmap: vi.fn(),
    fetchIntradayBreadth: vi.fn(),
    refreshIndianCandidates: vi.fn(),
    importIndianCandidateFromMarket: vi.fn(),
    syncIntradayHeatmap: vi.fn(),
    saveIntradayWorkspace: vi.fn(),
    proposeIntradayOrder: vi.fn(),
    confirmIntradayOrder: vi.fn(),
    cancelIntradayOrder: vi.fn(),
  };
});

const basePlan: PositionPlan = {
  totalCapital: 100000,
  maxRiskPct: 1,
  maxRiskAmount: 1000,
  plannedEntry: 100,
  plannedStopLoss: 98,
  plannedTarget: 104,
  side: "LONG",
  productMode: "MIS",
  tickSize: 0.05,
  riskPerShare: 2,
  calculatedQuantity: 100,
  capitalDeployed: 10000,
  capitalAllocationPct: 2,
  marginRequired: 2000,
  estimatedCharges: 42,
  breakevenMovePct: 0.21,
  feesAtStop: 30,
  feesAtTarget: 36,
  breakevenPrice: 100.36,
  netRewardRatio: 1.9,
  keyLevelsNote: "",
};

const baseCandidate = {
  id: "c1",
  symbol: "SBIN",
  name: "State Bank of India",
  sector: "Banking",
  status: "FINAL_WATCHLIST",
  orderId: undefined,
  filters: { volatility: { atrPctOfPrice: 1.2 } },
  positionPlan: basePlan,
} as unknown as StockCandidate;

const baseProposal: IntradayOrderProposal = {
  token: "tok-1",
  expiresAt: "2026-12-29T10:15:00.000Z",
  summary: {
    candidateId: "c1",
    symbol: "SBIN",
    side: "BUY",
    quantity: 100,
    entry: 100,
    stopLoss: 98,
    target: 104,
    product: "MIS",
  },
};

const computed = { guardrails: [], watchlistCount: 1 } as unknown as IntradayComputedPayload;

function stateWith(candidates: StockCandidate[]): IntradayEdgeState {
  return {
    activeDemo: "custom",
    tradingDay: { date: "2026-12-29" },
    newsEvents: [],
    sectors: [],
    candidates,
    journalEntries: [],
    archivedDays: [],
    revengeCooldownActive: false,
    lastLossSymbol: null,
  } as unknown as IntradayEdgeState;
}

const workspacePayload = (candidates: StockCandidate[]): IntradayWorkspacePayload => ({
  state: stateWith(candidates),
  computed,
});

const screener = { evaluatedSymbols: 0, items: [] } as unknown as IndianScreenerResponse;

function renderPage() {
  return render(
    <>
      <Toaster position="bottom-right" />
      <IntradayEdge />
    </>,
  );
}

async function openWatchlistTab(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /watchlist & sizer/i }));
  return await screen.findByRole("button", { name: /review trade/i });
}

beforeEach(() => {
  vi.resetAllMocks();
  toast.dismiss(); // sonner keeps toasts across renders: without this a test reads the last one's
  vi.mocked(fetchIntradayWorkspace).mockResolvedValue(workspacePayload([baseCandidate]));
  vi.mocked(fetchIndianScreener).mockResolvedValue(screener);
  vi.mocked(fetchIndianHeatmap).mockRejectedValue(new Error("heatmap unused in this test"));
  vi.mocked(fetchIntradayBreadth).mockRejectedValue(new Error("breadth unused in this test"));
});

describe("IntradayEdge propose flow (M2: save before propose)", () => {
  it("proposes from the saved plan, not the optimistic draft", async () => {
    // The persisted payload the save returns carries the server's plan (entry 95);
    // the optimistic draft still holds the local edit (entry 100).
    const savedCandidate = {
      ...baseCandidate,
      positionPlan: { ...basePlan, plannedEntry: 95 },
    } as unknown as StockCandidate;
    vi.mocked(saveIntradayWorkspace).mockImplementation(async (draftState) => ({
      state: { ...draftState, candidates: [savedCandidate] },
      computed,
    }));
    vi.mocked(proposeIntradayOrder).mockResolvedValue(baseProposal);

    const user = userEvent.setup();
    renderPage();
    await openWatchlistTab(user);
    await user.click(await screen.findByRole("button", { name: /review trade/i }));

    await waitFor(() => expect(proposeIntradayOrder).toHaveBeenCalledTimes(1));

    // The draft went to the save; the candidate came back from the save's payload.
    expect(saveIntradayWorkspace).toHaveBeenCalledTimes(1);
    const draftArg = vi.mocked(saveIntradayWorkspace).mock.calls[0][0];
    expect(draftArg.candidates[0].positionPlan.plannedEntry).toBe(100);

    const candidateArg = vi.mocked(proposeIntradayOrder).mock.calls[0][1];
    expect(candidateArg?.positionPlan.plannedEntry).toBe(95);

    // The saved plan lands back in the UI and the confirm card renders.
    expect(await screen.findByDisplayValue("95")).toBeInTheDocument();
    expect(await screen.findByText(/confirm bracket/i)).toBeInTheDocument();
  });

  it("aborts with a toast when the save fails", async () => {
    vi.mocked(saveIntradayWorkspace).mockRejectedValue(new Error("network"));

    const user = userEvent.setup();
    renderPage();
    await openWatchlistTab(user);
    await user.click(await screen.findByRole("button", { name: /review trade/i }));

    await waitFor(() => expect(screen.getByText(/unable to save/i)).toBeInTheDocument());
    expect(proposeIntradayOrder).not.toHaveBeenCalled();
  });
});

describe("IntradayEdge watchlist tab", () => {
  it("asks NSE about the watchlist stocks only when the pre-open check is pressed", async () => {
    const ask = vi
      .spyOn(api, "getNseMarket")
      .mockResolvedValue({ source: "NSE", view: "quote", data: {}, gap: { phase: "none", pct: null } } as never);
    const user = userEvent.setup();
    renderPage();
    await openWatchlistTab(user);
    expect(ask).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Check watchlist with NSE" }));
    expect(ask).toHaveBeenCalledWith("quote", expect.anything(), "SBIN");
  });
});

describe("IntradayEdge quick-add from the scanner", () => {
  const GATES = ["liquidity", "volatility", "restrictions", "catalyst", "technicalSetup"];

  /** DIXON as the desk returns it: a status, and which of the five gates it fails. */
  const dixon = (status: StockCandidate["status"], failing: string[] = []) =>
    ({
      ...baseCandidate,
      id: "DIXON",
      symbol: "DIXON",
      status,
      filters: Object.fromEntries(GATES.map((gate) => [gate, { passed: !failing.includes(gate), atrPctOfPrice: 1.2 }])),
    }) as unknown as StockCandidate;

  async function quickAdd(imported: StockCandidate, saved: StockCandidate) {
    vi.mocked(fetchIntradayWorkspace).mockResolvedValue(workspacePayload([]));
    vi.mocked(importIndianCandidateFromMarket).mockResolvedValue({
      workspace: workspacePayload([imported]),
      candidate: imported,
      alreadyExists: false,
    });
    vi.mocked(saveIntradayWorkspace).mockResolvedValue(workspacePayload([saved]));
    renderPage();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Add DIXON to Watchlist" }));
  }

  it("says the desk rejected the stock, and which gates it fails, instead of 'Added'", async () => {
    // The server takes the save, re-checks the gates and demotes the stock.
    const rejected = dixon("REJECTED", ["restrictions", "catalyst"]);
    await quickAdd(rejected, rejected);

    expect(await screen.findByText(/DIXON was not added.*restrictions, catalyst/i)).toBeInTheDocument();
    expect(screen.queryByText(/^Added DIXON/)).not.toBeInTheDocument();
  });

  it("says 'Added' when the desk keeps the stock on the watchlist", async () => {
    await quickAdd(dixon("RAW"), dixon("FINAL_WATCHLIST"));

    expect(await screen.findByText(/^Added DIXON/)).toBeInTheDocument();
    expect(screen.queryByText(/was not added/i)).not.toBeInTheDocument();
  });
});
