/**
 * Journal expectancy tiles and equity curve (spec 0006 AC-13): null payoff
 * renders as an em dash placeholder, and the equity curve section renders
 * for a non-empty curve / empty-state copy for none.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ProcessJournalTab } from "@/components/intraday/ProcessJournalTab";
import type {
  IntradayComputedPayload,
  IntradayEdgeState,
  JournalAnalytics,
} from "@/lib/intradayEdge";

function analytics(partial: Partial<JournalAnalytics>): JournalAnalytics {
  return {
    totalLogged: 3,
    tradeCount: 2,
    noTradeDays: 1,
    overallWinRatePct: 50,
    totalNetPnl: 500,
    avgWin: 1500,
    avgLoss: -1000,
    payoffRatio: 1.5,
    expectancyPerTrade: 250,
    equityCurve: [{ date: "2026-12-01", cumulativePnl: 1500 }],
    processComparison: {
      followed: { label: "Yes", trades: 2, wins: 1, winRatePct: 50, netPnl: 500 },
      skipped: { label: "No", trades: 0, wins: 0, winRatePct: 0, netPnl: 0 },
    },
    byCatalyst: [],
    bySentiment: [],
    ...partial,
  };
}

const state = {
  activeDemo: "custom",
  tradingDay: {
    date: "2026-12-08",
    macroContext: {
      usMarketsChangePct: 0,
      giftNiftyBias: "Flat",
      crudeOilTrend: "Flat",
      dollarIndexTrend: "Flat",
      overallSentiment: "Flat",
    },
    routineProgress: {
      preMarketPrepDone: false,
      newsScanDone: false,
      postOpenScanDone: false,
      fivePointFilterDone: false,
      watchlistFinalized: false,
      positionSizingDone: false,
    },
    isNoTradeDay: false,
    manualNoTradeOverride: false,
  },
  newsEvents: [],
  sectors: [],
  candidates: [],
  journalEntries: [],
  archivedDays: [],
  revengeCooldownActive: false,
  lastLossSymbol: null,
} as unknown as IntradayEdgeState;

function computedWith(journalAnalytics: JournalAnalytics): IntradayComputedPayload {
  return {
    isNoTradeDay: false,
    passingCount: 0,
    watchlistCount: 0,
    evaluations: {},
    guardrails: [],
    journalAnalytics,
  } as unknown as IntradayComputedPayload;
}

function renderTab(journalAnalytics: JournalAnalytics) {
  return render(
    <ProcessJournalTab
      state={state}
      computed={computedWith(journalAnalytics)}
      onAddJournalEntry={vi.fn()}
      onDeleteJournalEntry={vi.fn()}
      onUnlockRevengeCooldown={vi.fn()}
    />,
  );
}

describe("ProcessJournalTab expectancy (spec 0006 AC-13)", () => {
  it("shows avg win/loss, payoff and expectancy tiles", () => {
    renderTab(analytics({}));
    expect(screen.getByText("Avg Win")).toBeInTheDocument();
    expect(screen.getByText("Avg Loss")).toBeInTheDocument();
    expect(screen.getByText("Payoff Ratio")).toBeInTheDocument();
    expect(screen.getByText("1.50x")).toBeInTheDocument();
    expect(screen.getByText("Expectancy / Trade")).toBeInTheDocument();
    expect(screen.getByText("Cumulative Equity Curve (₹)")).toBeInTheDocument();
  });

  it("renders a dash for a null payoff ratio", () => {
    renderTab(analytics({ payoffRatio: null, avgWin: 0, avgLoss: 0, tradeCount: 0, equityCurve: [] }));
    expect(screen.getByText("Payoff Ratio")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.getAllByText("No trades logged yet.").length).toBeGreaterThan(0);
  });
});
