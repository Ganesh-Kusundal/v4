import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { istDate } from "@/hooks/useWorkspaceQuotes";
import { parseWatchlist, type WatchlistDoc } from "@/lib/workspace/documents";
import { SavedDocument } from "@/lib/workspace/savedDocument";
import { StockHeader } from "../StockHeader";
import { StockList } from "../StockList";

const quote = { instrument: "NSE:TCS", ltp: 4000, changePct: 1.234 };

describe("StockHeader", () => {
  it("shows '—', never 0, for a price, change or ATR that is missing", () => {
    const { container } = render(<StockHeader symbol="NSE:TCS" quote={null} facts={null} />);
    expect(screen.getAllByText("—")).toHaveLength(3);
    screen.getByText("Volume —× normal for this time");
    expect(container).toHaveTextContent("— – —");
    expect(container.textContent).not.toMatch(/0/);
  });

  it("shows the volume label with a dash for a stock whose last_date is not today", () => {
    const { rerender } = render(
      <StockHeader symbol="NSE:TCS" quote={quote} facts={{ symbol: "TCS", last_date: "2020-01-01", pace_ratio: 3.2 }} />,
    );
    screen.getByText("Volume —× normal for this time");
    rerender(<StockHeader symbol="NSE:TCS" quote={quote} facts={{ symbol: "TCS", last_date: istDate(), pace_ratio: 3.2 }} />);
    screen.getByText("Volume 3.2× normal for this time");
  });

  it("shows the day change from the live quote, and the header and list agree", () => {
    const facts = { symbol: "TCS", last_date: istDate(), day_change_pct: -9 };
    const watchlist = new SavedDocument<WatchlistDoc>("workspace:watchlist", parseWatchlist, { v: 1, symbols: [] });
    render(
      <>
        <StockHeader symbol="NSE:TCS" quote={quote} facts={facts} />
        <StockList
          selected="NSE:TCS"
          onSelect={() => {}}
          watchlist={watchlist}
          held={new Set()}
          unusual={{ rows: [facts], status: "ready", retry: () => {} }}
          quotes={{ "NSE:TCS": quote }}
        />
      </>,
    );
    expect(screen.getAllByText("+1.23%")).toHaveLength(2);
    expect(screen.queryByText("-9.00%")).toBeNull();
  });

  it("fills the day change from today's screener row until a quote arrives, never from an older day", () => {
    const facts = { symbol: "TCS", last_date: istDate(), day_change_pct: -9 };
    const { rerender } = render(<StockHeader symbol="NSE:TCS" quote={null} facts={facts} />);
    screen.getByText("-9.00%");
    rerender(<StockHeader symbol="NSE:TCS" quote={null} facts={{ ...facts, last_date: "2020-01-01" }} />);
    expect(screen.queryByText("-9.00%")).toBeNull();
  });
});
