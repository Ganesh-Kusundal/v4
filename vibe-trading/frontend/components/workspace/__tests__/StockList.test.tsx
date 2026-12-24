import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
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

  it("accepts no watchlist edits while it is loading", () => {
    const watchlist = new SavedDocument<WatchlistDoc>("workspace:watchlist", parseWatchlist, { v: 1, symbols: [] });
    render(<StockList selected="" onSelect={() => {}} watchlist={watchlist} held={new Set()} unusual={NONE} quotes={{}} />);
    expect(screen.queryByRole("button", { name: "Add a stock" })).toBeNull();
  });
});
