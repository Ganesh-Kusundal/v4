import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NseMarketSummary } from "@/components/dashboard/NseMarketSummary";
import { api, type NseMarket } from "@/lib/api";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, getNseMarket: vi.fn() } };
});

// NSE's real answers of 28 Dec 2026, 15:20 IST, cut to what the card reads.
const ANSWERS: Record<string, Record<string, unknown>> = {
  opening: {
    nseTimestamp: "28-Dec-2026 15:20:33",
    benchmark: { name: "Nifty 50", openingGap: { points: 0.4, direction: "above" } },
    breadth: { count: 2663, advanced: 930, declined: 1675, unchanged: 58 },
    niftyMovers: {
      gainers: [{ name: "Max Healthcare", symbol: "MAXHEALTH", percChange: 1.89 }],
      losers: [{ name: "Tata Consumer Products", symbol: "TATACONSUM", percChange: -1.94 }],
    },
    usdInrFutures: { last: 93.48, expiry: "29 December 2026" },
  },
  summary: {
    nseTimestamp: "28-Dec-2026 15:20:33",
    sectoral: {
      gainers: [{ name: "Nifty IT", percChange: 0.57 }],
      losers: [{ name: "Nifty Media", percChange: -1.44 }],
    },
    mostActive: { byValue: [{ name: "Oravel Stays", symbol: "PRISMOYO", percChange: -1.92, valueCrore: 2196.61 }] },
    fiftyTwoWeek: { newHighs: 25, newLows: 201 },
  },
  valuation: { date: "2026-12-24", pe: { current: 20.59, percentile: 23.4 }, window_from: "2024-10-07" },
};
const answer = (view: string) => ({ source: "NSE", view, data: ANSWERS[view] }) as unknown as NseMarket;
const ask = vi.mocked(api).getNseMarket;

describe("NseMarketSummary", () => {
  beforeEach(() => {
    ask.mockReset();
    ask.mockImplementation(async (view) => answer(view));
  });

  it("shows NSE's figures with their source and time", async () => {
    render(<NseMarketSummary />);
    expect(await screen.findByText("0.4 points above")).toBeInTheDocument();
    expect(screen.getByText("930 up · 1,675 down")).toBeInTheDocument();
    expect(await screen.findByText("25 highs · 201 lows")).toBeInTheDocument();
    expect(screen.getByText("93.48")).toBeInTheDocument();
    expect(screen.getByText("20.59")).toBeInTheDocument();
    expect(screen.getByText(/higher than on 23% of days since 2024-10-07/i)).toBeInTheDocument();

    const losers = within(screen.getByRole("list", { name: "Nifty 50 losers" }));
    expect(losers.getByText("TATACONSUM")).toBeInTheDocument();
    expect(losers.getByText("-1.94%")).toHaveClass("text-danger");
    const sectors = within(screen.getByRole("list", { name: "Strongest and weakest sectors" }));
    expect(sectors.getByText("+0.57%")).toHaveClass("text-success");
    expect(sectors.getByText("Nifty Media")).toBeInTheDocument();
    expect(screen.getByText(/Source: NSE, 28-Dec-2026 15:20:33 IST/)).toBeInTheDocument();
  });

  it("shows what has arrived while the slow summary is still loading", async () => {
    ask.mockImplementation((view) => (view === "summary" ? new Promise(() => {}) : Promise.resolve(answer(view))));
    render(<NseMarketSummary />);
    expect(await screen.findByText("930 up · 1,675 down")).toBeInTheDocument();
    expect(screen.queryByText(/highs ·/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /refresh/i })).toBeDisabled();
  });

  it("says which part failed and keeps the rest", async () => {
    ask.mockImplementation((view) =>
      view === "valuation" ? Promise.reject(new Error("NSE's server is busy.")) : Promise.resolve(answer(view)),
    );
    render(<NseMarketSummary />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Nifty P/E: NSE's server is busy.");
    expect(await screen.findByText("25 highs · 201 lows")).toBeInTheDocument();
  });

  it("does not break when NSE leaves parts out", async () => {
    ask.mockImplementation(async (view) => ({ ...answer(view), data: {} }));
    render(<NseMarketSummary />);
    await waitFor(() => expect(screen.getByRole("button", { name: /refresh/i })).toBeEnabled());
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.queryByText(/undefined|NaN/)).not.toBeInTheDocument();
  });

  it("asks NSE again only when Refresh is pressed", async () => {
    render(<NseMarketSummary />);
    const refresh = screen.getByRole("button", { name: /refresh/i });
    await waitFor(() => expect(refresh).toBeEnabled());
    expect(ask).toHaveBeenCalledTimes(3);
    await userEvent.click(refresh);
    expect(ask).toHaveBeenCalledTimes(6);
  });
});
