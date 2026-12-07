/**
 * The portfolio page renders the real gateway snapshot (INR-only since the
 * sample-portfolio removal): totals in ₹, unpriced rows as "—", a failed broker
 * as an error section with Retry, and an honest "nothing recorded" history
 * card. The old cases fed an IBKR/Longbridge/Binance USD snapshot that the
 * backend no longer produces and asserted UI the portfolio round removed; they
 * were deleted rather than satisfied — fake data must not come back to make a
 * test pass.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Portfolio } from "@/pages/Portfolio";
import { api, type PortfolioSnapshot } from "@/lib/api";
import i18n from "@/i18n";

vi.mock("@/lib/echarts", () => ({
  echarts: { init: () => ({ setOption: vi.fn(), on: vi.fn(), off: vi.fn(), resize: vi.fn(), dispose: vi.fn() }) },
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      getPortfolio: vi.fn(),
      getPortfolioHistory: vi.fn(),
      getPortfolioSettings: vi.fn(),
      refreshPortfolio: vi.fn(),
    },
  };
});

const mocked = api as unknown as {
  getPortfolio: ReturnType<typeof vi.fn>;
  getPortfolioHistory: ReturnType<typeof vi.fn>;
  getPortfolioSettings: ReturnType<typeof vi.fn>;
  refreshPortfolio: ReturnType<typeof vi.fn>;
};

/** A gateway-shaped INR snapshot: one priced long, one short holding (a
 *  negative quantity must keep its minus sign in the Holdings table), one
 *  unpriced row, and Dhan reported as failed. */
const snapshot: PortfolioSnapshot = {
  snapshot_id: "snap_gw_test",
  created_at: "2026-12-01T04:30:00.000Z",
  complete: false,
  display_currency: "INR",
  totals: { usd: null, cny: null, inr: 150000, display: 150000 },
  fx: null,
  accounts: [
    {
      source_kind: "connection",
      source_id: "upstox",
      broker: "upstox",
      label: "Upstox",
      currency: "INR",
      status: "ok",
      last_success_at: "2026-12-01T04:30:00.000Z",
      total_inr: 150000,
      total_display: 150000,
      total_usd: null,
      total_cny: null,
      broker_account: { balance: 100000, equity: 150000, margin: 0 },
      position_count: 3,
      priced_position_count: 2,
      unpriced_position_count: 1,
    },
    {
      source_kind: "connection",
      source_id: "dhan",
      broker: "dhan",
      label: "Dhan",
      currency: "INR",
      status: "error",
      last_success_at: null,
      total_inr: null,
      total_display: null,
      total_usd: null,
      total_cny: null,
      broker_account: null,
      position_count: 0,
      priced_position_count: 0,
      unpriced_position_count: 0,
      error_code: "gateway_unreachable",
      error: "The TradeX gateway could not be reached.",
    },
  ],
  positions: [
    {
      source_id: "upstox",
      source_label: "Upstox",
      profile_id: "tradex_gateway",
      broker: "upstox",
      symbol: "RELIANCE",
      name: "Reliance Industries",
      instrument: "NSE:RELIANCE",
      position_kind: "holding",
      asset_type: "equity",
      market: "NSE",
      currency: "INR",
      quantity: 10,
      cost_price: 2412.5,
      market_price: 2450,
      market_value: 24500,
      unrealized_pnl: 375,
      pnl_pct: 1.55,
      market_value_usd: null,
      market_value_cny: null,
      priced: true,
      updated_at: "2026-12-01T04:30:00.000Z",
    },
    {
      source_id: "upstox",
      source_label: "Upstox",
      profile_id: "tradex_gateway",
      broker: "upstox",
      symbol: "BANKBARODA",
      name: "Bank of Baroda",
      instrument: "NSE:BANKBARODA",
      position_kind: "holding",
      asset_type: "equity",
      market: "NSE",
      currency: "INR",
      quantity: -10,
      cost_price: 240,
      market_price: 250,
      market_value: -2500,
      unrealized_pnl: -100,
      pnl_pct: -4.17,
      market_value_usd: null,
      market_value_cny: null,
      priced: true,
      updated_at: "2026-12-01T04:30:00.000Z",
    },
    {
      source_id: "upstox",
      source_label: "Upstox",
      profile_id: "tradex_gateway",
      broker: "upstox",
      symbol: "UNPRICED",
      name: "Unpriced Name",
      instrument: null,
      position_kind: "holding",
      asset_type: "equity",
      market: "NSE",
      currency: "INR",
      quantity: 5,
      cost_price: 100,
      market_price: null,
      market_value: null,
      unrealized_pnl: null,
      pnl_pct: null,
      market_value_usd: null,
      market_value_cny: null,
      priced: false,
      updated_at: "2026-12-01T04:30:00.000Z",
    },
  ],
  warnings: ["Dhan could not be read and is excluded from the total."],
};

describe("Portfolio page (gateway snapshot)", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("en");
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [] });
    mocked.getPortfolioSettings.mockResolvedValue({ status: "ok", settings: { display_currency: "INR", sources: [] }, catalog: [] });
    mocked.refreshPortfolio.mockResolvedValue({ status: "ok", snapshot });
  });

  it("shows the INR total and keeps the minus sign of a short holding", async () => {
    render(<Portfolio />);
    // The ₹1,50,000 total shows twice (headline metric and the broker's equity
    // line); both come from the snapshot, neither is a fabricated number.
    expect((await screen.findAllByText("₹1,50,000")).length).toBeGreaterThanOrEqual(1);
    // part23 #2: the Holdings table (signed=false) must render "-10", not "10".
    expect(screen.getAllByText("BANKBARODA").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("-10")).toBeInTheDocument();
  });

  it("renders an unpriced row as dashes, never as ₹0", async () => {
    render(<Portfolio />);
    const row = (await screen.findByText("UNPRICED")).closest("tr")!;
    expect(row).toHaveTextContent("Unpriced");
    // LTP, value, weight and P&L are all "—" — never ₹0.
    expect(within(row).getAllByText("—").length).toBeGreaterThanOrEqual(3);
  });

  it("shows a failed broker as an error section with a working Retry", async () => {
    render(<Portfolio />);
    expect(await screen.findByText("Portfolio unavailable for this broker")).toBeInTheDocument();
    expect(screen.getByText("The TradeX gateway could not be reached.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(mocked.refreshPortfolio).toHaveBeenCalledTimes(1));
  });

  it("says nothing is recorded yet on the empty history card", async () => {
    render(<Portfolio />);
    expect(await screen.findByText("Portfolio history is not recorded yet.")).toBeInTheDocument();
  });
});
