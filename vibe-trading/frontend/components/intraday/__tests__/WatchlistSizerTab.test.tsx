/**
 * Sizer side and per-leg fee readouts (spec 0006 AC-9): the side select
 * writes side into the plan update, and feesAtStop / feesAtTarget /
 * breakevenPrice render from the plan (dash when null).
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WatchlistSizerTab } from "@/components/intraday/WatchlistSizerTab";
import type {
  IntradayComputedPayload,
  IntradayEdgeState,
  IntradayOrderProposal,
  PositionPlan,
  StockCandidate,
} from "@/lib/intradayEdge";

const plan: PositionPlan = {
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

const candidate = {
  id: "c1",
  symbol: "SBIN",
  name: "State Bank of India",
  sector: "Banking",
  status: "FINAL_WATCHLIST",
  orderId: undefined,
  filters: { volatility: { atrPctOfPrice: 1.2 } },
  positionPlan: plan,
} as unknown as StockCandidate;

const state = {
  archivedDays: [],
  candidates: [candidate],
} as unknown as IntradayEdgeState;

const computed = { guardrails: [] } as unknown as IntradayComputedPayload;

const proposal: IntradayOrderProposal = {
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

function renderTab(
  onUpdatePositionPlan = vi.fn(),
  overrides: {
    onProposeTrade?: () => Promise<IntradayOrderProposal | null>;
    onConfirmTrade?: (token: string) => Promise<boolean>;
  } = {},
) {
  render(
    <WatchlistSizerTab
      state={state}
      computed={computed}
      onUpdatePositionPlan={onUpdatePositionPlan}
      onProposeTrade={overrides.onProposeTrade ?? vi.fn(async () => null)}
      onConfirmTrade={overrides.onConfirmTrade ?? vi.fn(async () => false)}
      onCancelTrade={vi.fn()}
      onRemoveFromWatchlist={vi.fn()}
      onDailyResetWatchlist={vi.fn()}
      onNavigateTab={vi.fn()}
    />,
  );
  return onUpdatePositionPlan;
}

describe("WatchlistSizerTab side and fees (spec 0006 AC-9)", () => {
  it("renders fees at stop/target and breakeven from the plan", () => {
    renderTab();
    expect(screen.getByText(/Fees at stop/)).toBeInTheDocument();
    expect(screen.getByText(/Fees at target/)).toBeInTheDocument();
    expect(screen.getAllByText(/Breakeven/).length).toBeGreaterThan(0);
  });

  it("writes SHORT side into the plan update when selected", () => {
    const onUpdate = renderTab();
    fireEvent.change(screen.getByLabelText("Trade side for SBIN"), {
      target: { value: "SHORT" },
    });
    expect(onUpdate).toHaveBeenCalledTimes(1);
    const [, nextPlan] = onUpdate.mock.calls[0] as [string, PositionPlan];
    expect(nextPlan.side).toBe("SHORT");
  });
});

describe("WatchlistSizerTab confirm in-flight guard (S12)", () => {
  it("disables Confirm while a confirmation is in flight", async () => {
    let resolveConfirm!: (v: boolean) => void;
    const onConfirmTrade = vi.fn(
      () =>
        new Promise<boolean>((res) => {
          resolveConfirm = res;
        }),
    );
    renderTab(undefined, {
      onProposeTrade: vi.fn(async () => proposal),
      onConfirmTrade,
    });

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /review trade/i }));
    const button = await screen.findByRole("button", { name: /confirm order/i });

    await user.click(button);
    expect(button).toBeDisabled();
    expect(onConfirmTrade).toHaveBeenCalledWith("tok-1");

    // A failed confirmation keeps the proposal card up, so the button must
    // re-arm rather than vanish — observable proof the guard releases.
    resolveConfirm(false);
    await waitFor(() => expect(button).not.toBeDisabled());
  });
});
