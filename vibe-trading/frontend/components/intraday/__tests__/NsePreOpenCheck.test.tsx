import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NsePreOpenCheck } from "@/components/intraday/NsePreOpenCheck";
import { api, type NseMarket } from "@/lib/api";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, getNseMarket: vi.fn() } };
});

// NSE's real answers of 29 Dec 2026: RELIANCE at 09:12 (before the bell), M&M at 09:20.
const QUOTES: Record<string, Pick<NseMarket, "gap" | "data">> = {
  RELIANCE: {
    gap: { phase: "pre-open", pct: 0.05 },
    data: {
      updatedAt: "2026-12-29T03:42:32.698690835Z",
      stock: { openPrice: 1231.0, preClosePrice: 1230.4, volume: 16548, value: 2.0370588, perChange: 0.18 },
    },
  },
  "M&M": {
    gap: { phase: "open", pct: 0 },
    data: {
      updatedAt: "2026-12-29T03:50:27.694353254Z",
      stock: { openPrice: 3452.0, preClosePrice: 3452.0, volume: 54438, value: 18.799673358 },
    },
  },
};
const OPENING = {
  nseTimestamp: "29-Dec-2026 09:12:34",
  benchmark: { name: "Nifty 50", open: 25401.3, openingGap: { direction: "above", points: 10.65 } },
  breadth: { count: 2654, advanced: 1101, declined: 1127 },
};
const ask = vi.mocked(api).getNseMarket;
const answer = (view: string, symbol?: string) =>
  ({ source: "NSE", view, ...(symbol ? QUOTES[symbol] : { data: OPENING }) }) as unknown as NseMarket;
const check = () => userEvent.click(screen.getByRole("button", { name: "Check watchlist with NSE" }));

describe("NsePreOpenCheck", () => {
  beforeEach(() => {
    ask.mockReset();
    ask.mockImplementation(async (view, _signal, symbol) => answer(view, symbol));
  });

  it("asks NSE only when pressed, then shows each stock's open, gap and volume", async () => {
    render(<NsePreOpenCheck symbols={["RELIANCE", "M&M"]} />);
    expect(ask).not.toHaveBeenCalled();
    await check();

    const reliance = within(await screen.findByRole("row", { name: /RELIANCE/ }));
    expect(reliance.getByText("1,230.40")).toBeInTheDocument();
    expect(reliance.getByText("1,231.00")).toBeInTheDocument();
    expect(reliance.getByText("+0.05%")).toHaveClass("text-success");
    expect(reliance.getByText("16,548")).toBeInTheDocument();
    expect(reliance.getByText("Pre-open result · 09:12")).toBeInTheDocument();
    // NSE's own change is still the day before's at this hour: never shown.
    expect(reliance.queryByText(/0\.18/)).not.toBeInTheDocument();

    const mm = within(screen.getByRole("row", { name: /M&M/ }));
    expect(mm.getByText("0.00%")).toBeInTheDocument();
    expect(mm.getByText("Today's open · 09:20")).toBeInTheDocument();

    expect(
      screen.getByText(/Nifty 50 open 25,401\.30, 10\.65 points above the last close · 1,101 up · 1,127 down of 2,654/),
    ).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(3);
    expect(ask).toHaveBeenCalledWith("quote", expect.anything(), "M&M");
  });

  it("shows no figures for a stock NSE has nothing for today yet", async () => {
    ask.mockImplementation(async (view, _signal, symbol) => ({
      ...answer(view, symbol),
      ...(symbol ? { gap: { phase: "none", pct: null } } : {}),
    }));
    render(<NsePreOpenCheck symbols={["RELIANCE"]} />);
    await check();
    const row = within(await screen.findByRole("row", { name: /RELIANCE/ }));
    expect(row.getByText("No figures for today yet")).toBeInTheDocument();
    expect(row.queryByText("1,231.00")).not.toBeInTheDocument();
    expect(row.queryByText("16,548")).not.toBeInTheDocument();
  });

  it("says why one stock failed and keeps the rest", async () => {
    ask.mockImplementation((view, _signal, symbol) =>
      symbol === "M&M" ? Promise.reject(new Error("Symbol 'M&M' not found")) : Promise.resolve(answer(view, symbol)),
    );
    render(<NsePreOpenCheck symbols={["RELIANCE", "M&M"]} />);
    await check();
    expect(await screen.findByRole("alert")).toHaveTextContent("M&M: Symbol 'M&M' not found");
    expect(within(screen.getByRole("row", { name: /RELIANCE/ })).getByText("+0.05%")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Check watchlist with NSE" })).toBeEnabled());
  });

  it("has nothing to ask with an empty watchlist", () => {
    render(<NsePreOpenCheck symbols={[]} />);
    expect(screen.getByRole("button", { name: "Check watchlist with NSE" })).toBeDisabled();
    expect(screen.getByText(/Add stocks to the watchlist first/)).toBeInTheDocument();
  });
});
