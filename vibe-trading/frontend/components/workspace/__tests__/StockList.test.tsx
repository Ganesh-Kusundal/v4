import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { istDate } from "@/hooks/useWorkspaceQuotes";
import type { FactsState } from "@/hooks/useStockFacts";
import { api } from "@/lib/api";
import { parseWatchlist, type WatchlistDoc } from "@/lib/workspace/documents";
import { SavedDocument } from "@/lib/workspace/savedDocument";
import { StockList } from "../StockList";

const NONE: FactsState = { rows: [], status: "ready", retry: () => {} };

async function setup(symbols: string[], props: Partial<Parameters<typeof StockList>[0]> = {}) {
  vi.spyOn(api, "getSavedWorkspace").mockResolvedValue({ data: { v: 1, symbols }, revision: 1 });
  vi.spyOn(api, "putSavedWorkspace").mockResolvedValue({ revision: 2 });
  const watchlist = new SavedDocument<WatchlistDoc>("workspace:watchlist", parseWatchlist, { v: 1, symbols: [] });
  await watchlist.load();
  const onSelect = vi.fn();
  render(
    <StockList selected="NSE:TCS" onSelect={onSelect} watchlist={watchlist} held={new Set()} unusual={NONE} quotes={{}} {...props} />,
  );
  return { watchlist, onSelect };
}

const section = (name: string) => within(screen.getByRole("region", { name }));
const rowNames = (name: string) =>
  section(name)
    .queryAllByRole("button")
    .filter((b) => b.hasAttribute("data-row"))
    .map((b) => b.querySelector("span")?.textContent);

afterEach(() => vi.restoreAllMocks());

describe("StockList", () => {
  it("lists at most 10 unusual stocks, in the order the backend gave; says so when there are none, and offers Try again when it fails", async () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({ symbol: `S${12 - i}`, last_date: istDate() }));
    await setup([], { unusual: { ...NONE, rows: [{ symbol: "OLD", last_date: "2020-01-01" }, ...rows] } });
    expect(rowNames("Unusual volume today")).toEqual(rows.slice(0, 10).map((r) => r.symbol));
  });

  it("says when nothing is unusual", async () => {
    await setup([]);
    screen.getByText("Nothing unusual yet today");
  });

  it("dates the unusual list when none of its rows is from today", async () => {
    await setup([], { unusual: { ...NONE, rows: [{ symbol: "A", last_date: "2020-01-03" }, { symbol: "B", last_date: "2020-01-02" }] } });
    screen.getByText("As of 2020-01-03");
    expect(screen.queryByText("Nothing unusual yet today")).toBeNull();
  });

  it("fills a watchlist row's change from today's unusual row only", async () => {
    await setup(["NSE:TCS", "NSE:INFY"], {
      unusual: {
        ...NONE,
        rows: [
          { symbol: "TCS", last_date: istDate(), day_change_pct: -9 },
          { symbol: "INFY", last_date: "2020-01-01", day_change_pct: 7 },
        ],
      },
    });
    expect(section("Watchlist").getByText("-9.00%")).toBeTruthy();
    expect(screen.queryByText("+7.00%")).toBeNull();
  });

  it("aligns rows and search results to the start of the line, for right-to-left languages", async () => {
    vi.spyOn(api, "searchInstruments").mockResolvedValue([
      { instrument_id: "NSE:ITC", symbol: "ITC", exchange: "NSE", asset_class: "equity" },
    ]);
    await setup(["NSE:TCS"]);
    await userEvent.click(screen.getByRole("button", { name: "Add a stock" }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search stocks" }), "itc");
    for (const button of [await screen.findByRole("button", { name: "ITC" }), screen.getByRole("button", { name: /TCS.*—/ })]) {
      expect(button).toHaveClass("text-start");
    }
  });

  it("moves the focus to the neighbour's remove button, or to Add a stock, when a stock is removed", async () => {
    await setup(["NSE:A", "NSE:B", "NSE:C"]);
    const press = async (symbol: string) => {
      screen.getByRole("button", { name: `Remove ${symbol}` }).focus();
      await userEvent.keyboard("{Enter}");
    };
    await press("B");
    expect(screen.getByRole("button", { name: "Remove C" })).toHaveFocus();
    await press("C");
    expect(screen.getByRole("button", { name: "Remove A" })).toHaveFocus();
    await press("A");
    expect(screen.getByRole("button", { name: "Add a stock" })).toHaveFocus();
  });

  it("says no match only for a finished search that found nothing", async () => {
    let answer: (found: []) => void = () => {};
    const search = vi.spyOn(api, "searchInstruments").mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    await setup([]);
    await userEvent.click(screen.getByRole("button", { name: "Add a stock" }));
    const box = screen.getByRole("searchbox", { name: "Search stocks" });
    expect(screen.queryByRole("status")).toBeNull();
    await userEvent.type(box, "z");
    expect(screen.queryByRole("status")).toBeNull();
    await act(async () => answer([]));
    expect(screen.getByRole("status")).toHaveTextContent(i18n.t("workspace.noMatch"));
    search.mockRejectedValue(new Error("down"));
    await userEvent.type(box, "z");
    await screen.findByText("Couldn't load this list");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("offers Try again when the unusual list fails", async () => {
    const retry = vi.fn();
    await setup([], { unusual: { rows: [], status: "failed", retry } });
    screen.getByText("Couldn't load this list");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalled();
  });

  it("offers 'Add a stock' and 'Use Nifty 50' on an empty watchlist; Nifty 50 adds 50", async () => {
    vi.spyOn(api, "getUniverse").mockResolvedValue(
      Array.from({ length: 50 }, (_, i) => ({ instrument_id: `NSE:N${i}`, symbol: `N${i}`, exchange: "NSE", asset_class: "equity" })),
    );
    const { watchlist } = await setup([]);
    screen.getByRole("button", { name: "Add a stock" });
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Use Nifty 50" })));
    expect(watchlist.snapshot.value.symbols).toHaveLength(50);
    expect(rowNames("Watchlist")).toHaveLength(50);
  });

  it("refuses a 51st stock with the full message", async () => {
    vi.spyOn(api, "searchInstruments").mockResolvedValue([
      { instrument_id: "NSE:EXTRA", symbol: "EXTRA", exchange: "NSE", asset_class: "equity" },
      { instrument_id: "BSE:EXTRA", symbol: "EXTRA-BSE", exchange: "BSE", asset_class: "equity" },
    ]);
    const { watchlist } = await setup(Array.from({ length: 50 }, (_, i) => `NSE:W${i}`));
    await userEvent.click(screen.getByRole("button", { name: "Add a stock" }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search stocks" }), "ex");
    expect(screen.queryByRole("button", { name: "EXTRA-BSE" })).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "EXTRA" }));
    screen.getByText("The watchlist holds 50 stocks. Remove one to add another.");
    expect(watchlist.snapshot.value.symbols).not.toContain("NSE:EXTRA");

    await userEvent.click(screen.getByRole("button", { name: "Remove W0" }));
    expect(watchlist.snapshot.value.symbols).toHaveLength(49);
  });

  it("moves through the list with the arrow keys and selects with Enter", async () => {
    const { onSelect } = await setup(["NSE:TCS", "NSE:INFY"]);
    screen.getByRole("button", { name: /TCS.*—/ }).focus();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(onSelect).toHaveBeenLastCalledWith("NSE:INFY");
    await userEvent.keyboard("{ArrowUp}{Enter}");
    expect(onSelect).toHaveBeenLastCalledWith("NSE:TCS");
  });

  it("marks a held stock 'Held'", async () => {
    await setup(["NSE:TCS", "NSE:INFY"], { held: new Set(["NSE:INFY"]) });
    expect(screen.getAllByText("Held")).toHaveLength(1);
    expect(screen.getByText("Held").closest("button")).toHaveTextContent("INFY");
  });

  it("accepts no watchlist edits while it is loading, and says it is loading", () => {
    const watchlist = new SavedDocument<WatchlistDoc>("workspace:watchlist", parseWatchlist, { v: 1, symbols: [] });
    render(<StockList selected="" onSelect={() => {}} watchlist={watchlist} held={new Set()} unusual={NONE} quotes={{}} />);
    expect(screen.queryByRole("button", { name: "Add a stock" })).toBeNull();
    screen.getByText("Loading…");
  });
});
