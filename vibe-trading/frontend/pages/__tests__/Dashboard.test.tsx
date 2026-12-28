import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Dashboard } from "@/pages/Dashboard";
import { api, type MarketIndexSummary, type MarketOverviewResponse, type PortfolioSnapshot } from "@/lib/api";

vi.mock("@/lib/echarts", () => ({
  echarts: { init: () => ({ setOption: vi.fn(), on: vi.fn(), off: vi.fn(), resize: vi.fn(), dispose: vi.fn() }) },
  CHART_GROUP: "quant-charts",
  connectCharts: vi.fn(),
}));
vi.mock("@/hooks/useLiveQuotes", () => ({ useLiveQuotes: () => ({ quotes: {}, status: "live" }) }));
vi.mock("@/components/dashboard/GlobalMarketNewsSection", () => ({ GlobalMarketNewsSection: () => null }));
vi.mock("@/components/dashboard/NseMarketSummary", () => ({ NseMarketSummary: () => <p>NSE card</p> }));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: { ...actual.api, getMarketOverview: vi.fn(), listRuns: vi.fn(), getPortfolio: vi.fn(), getYahooQuote: vi.fn() },
  };
});

const index = (symbol: string, change1d: number, changePeriod: number) =>
  ({
    symbol, name: `${symbol} index`, last: 100, unit: "pts", color: "#888", source: "lake",
    change_1d_pct: change1d, change_period_pct: changePeriod, ann_vol_pct: 12, sparkline: [],
  }) as unknown as MarketIndexSummary;

const overview = {
  as_of: "2026-12-24", range: "3M", market: "IN", currency: "INR",
  indices: [index("NIFTY", -0.5, 6.25), index("INDIAVIX", 4.5, -8.75)],
  performance_series: { dates: [], series: {} },
  sectors: [],
  volatility_series: { dates: [], nifty_vol_20d: [], banknifty_vol_20d: [], median_vol: null },
  breadth: { advancers: 188, decliners: 308, total: 500, as_of: "2026-12-24", avg_vol_pct: 12, vix_level: 14, regime: "Risk-On" },
} as unknown as MarketOverviewResponse;

const snapshot = {
  snapshot_id: "core", created_at: "2026-12-24T04:30:00.000Z", complete: true, mode: "paper",
  totals: { usd: null, cny: null, inr: 150000 },
  accounts: [{ broker: "core", status: "ok" }],
  positions: [{ symbol: "RELIANCE", market_value: 25000 }],
  warnings: [],
} as unknown as PortfolioSnapshot;

const mocked = vi.mocked(api);
const show = () => render(<MemoryRouter><Dashboard /></MemoryRouter>);

describe("Dashboard numbers", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.getMarketOverview.mockResolvedValue(overview);
    mocked.listRuns.mockResolvedValue([]);
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot });
  });

  it("labels each change with its window and shows a VIX rise as bad news", async () => {
    show();
    const cards = await screen.findByRole("region", { name: "Headline benchmarks" });
    const nifty = within(await within(cards).findByRole("button", { name: /NIFTY index/ }));
    expect(nifty.getByText("-0.50%").parentElement).toHaveTextContent("1D");
    expect(nifty.getByText("-0.50%").parentElement).toHaveClass("text-danger");
    expect(nifty.getByText("+6.25%").parentElement).toHaveTextContent("3M");

    const vix = within(within(cards).getByRole("button", { name: /INDIAVIX index/ }));
    expect(vix.getByText("+4.50%").parentElement).toHaveClass("text-danger");
    expect(vix.getByText("-8.75%")).toHaveClass("text-success");
    expect(screen.getByText(/3M regime/)).toBeInTheDocument();
  });

  it("counts stocks up and down for the latest session, and shows no count when there is none", async () => {
    const { unmount } = show();
    expect(await screen.findByText("188 up · 308 down")).toBeInTheDocument();
    expect(screen.getByText(/of 500 stocks, 2026-12-24/)).toBeInTheDocument();
    unmount();

    // An undated count is the old one, over a dozen indices: not stocks.
    mocked.getMarketOverview.mockResolvedValue({
      ...overview, breadth: { ...overview.breadth, advancers: 9, decliners: 3, total: 12, as_of: undefined },
    });
    show();
    expect(await screen.findByText(/3M regime/)).toBeInTheDocument();
    expect(screen.queryByText(/ up · /)).not.toBeInTheDocument();
  });

  it("shows the portfolio without waiting for the market, and says when it is still loading", async () => {
    mocked.getMarketOverview.mockReturnValue(new Promise(() => {}));
    let finish!: (value: { status: string; snapshot: PortfolioSnapshot }) => void;
    mocked.getPortfolio.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    show();
    expect(screen.getByText("Loading portfolio…")).toBeInTheDocument();
    expect(screen.queryByText(/snapshot unavailable/)).toBeNull();
    await act(async () => finish({ status: "ok", snapshot }));
    expect(screen.getByText("RELIANCE")).toBeInTheDocument();
    expect(screen.getByText(/Paper account/)).toBeInTheDocument();
  });

  it("shows NSE's figures for India and not for the global view", async () => {
    show();
    expect(screen.getByText("NSE card")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Global/ }));
    expect(screen.queryByText("NSE card")).not.toBeInTheDocument();
  });

  it("says the portfolio is unavailable when the read fails", async () => {
    mocked.getPortfolio.mockRejectedValue(new Error("down"));
    show();
    expect(await screen.findByText(/snapshot unavailable/)).toBeInTheDocument();
  });
});
