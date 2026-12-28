import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";
import { api, type InstrumentMatch, type MarketOverviewResponse, type PortfolioSnapshot, type SafetyStatus } from "@/lib/api";
import "@/i18n";
import en from "@/i18n/locales/en.json";
import { WorkspaceTopBar } from "../WorkspaceTopBar";

type Props = Parameters<typeof WorkspaceTopBar>[0];

const safety = (over: Partial<SafetyStatus> = {}): SafetyStatus =>
  ({
    kill_switch_active: false,
    kill_switch_reason: null,
    live_orders_armed: true,
    orders_allowed: true,
    orders_allowed_reason: null,
    ...over,
  }) as SafetyStatus;

const portfolio = (mode: string | null, balance: number | null = 125000) =>
  ({ mode, positions: [], accounts: [{ broker_account: { balance } }] }) as unknown as PortfolioSnapshot;

const overview = {
  indices: [
    { symbol: "NIFTY", last: 24000, change_1d_pct: 0.4, source: "datalake" },
    { symbol: "INDIAVIX", last: 13.5, change_1d_pct: -1, source: "datalake" },
  ],
  breadth: { advancers: 30, decliners: 18, total: 50, vix_level: null },
} as unknown as MarketOverviewResponse;

const stock = (id: string, over: Partial<InstrumentMatch> = {}): InstrumentMatch => ({
  instrument_id: id,
  symbol: id.split(":")[1],
  exchange: id.split(":")[0],
  asset_class: "equity",
  ...over,
});

const bar = (over: Partial<Props> = {}) => (
  <MemoryRouter>
    <WorkspaceTopBar
      portfolio={null}
      portfolioFailed={false}
      quotes={{}}
      priceState="none"
      asOf={null}
      showMarket
      onSelect={() => {}}
      {...over}
    />
  </MemoryRouter>
);

let getSafety: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.restoreAllMocks();
  getSafety = vi.spyOn(api, "getSafety").mockResolvedValue(safety());
  vi.spyOn(api, "getMarketOverview").mockResolvedValue(overview);
  vi.spyOn(api, "searchInstruments").mockResolvedValue([]);
});

it("shows 'Orders allowed', and '! Orders blocked' with the reason in words and a link to /runtime", async () => {
  const first = render(bar());
  expect(await screen.findByRole("button", { name: "Orders allowed" })).toBeInTheDocument();
  first.unmount();

  getSafety.mockResolvedValue(
    safety({ orders_allowed: false, orders_allowed_reason: "kill_switch_active", kill_switch_active: true, kill_switch_reason: "daily loss limit" }),
  );
  render(bar());
  const chip = await screen.findByRole("button", { name: "! Orders blocked" });
  expect(chip).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(chip);
  expect(screen.getByText("Orders blocked: the kill switch is on (daily loss limit)")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Change this on Trading status" })).toHaveAttribute("href", "/runtime");
});

it("says why orders are blocked in words, and shows a reason it does not know as it came", async () => {
  getSafety.mockResolvedValue(safety({ orders_allowed: false, orders_allowed_reason: "live_orders_disarmed" }));
  const first = render(bar());
  fireEvent.click(await screen.findByRole("button", { name: "! Orders blocked" }));
  expect(screen.getByText(`Orders blocked: ${en.workspace.blockedReasons.live_orders_disarmed}`)).toBeInTheDocument();
  first.unmount();

  getSafety.mockResolvedValue(safety({ orders_allowed: false, orders_allowed_reason: "margin_call" }));
  render(bar());
  fireEvent.click(await screen.findByRole("button", { name: "! Orders blocked" }));
  expect(screen.getByText("Margin call")).toBeInTheDocument();
});

it("keeps the last cash and says so when the portfolio can't be read", async () => {
  const view = render(bar({ portfolio: portfolio("paper"), portfolioFailed: true }));
  expect(screen.getByText("Cash ₹1,25,000.00")).toBeInTheDocument();
  expect(screen.getByText(/^Cannot reach the API server/)).toHaveAttribute("role", "status");
  view.rerender(bar({ portfolio: portfolio("paper") }));
  expect(screen.queryByText(/^Cannot reach the API server/)).toBeNull();
  await screen.findByRole("button", { name: "Orders allowed" });
});

it("shows 'Order status unknown' when orders_allowed is null or the request fails, never 'Orders allowed'", async () => {
  getSafety.mockResolvedValue(safety({ orders_allowed: null }));
  const first = render(bar());
  await waitFor(() => expect(getSafety).toHaveBeenCalled());
  expect(screen.getByRole("button", { name: "Order status unknown" })).toBeInTheDocument();
  first.unmount();

  vi.useFakeTimers();
  try {
    getSafety.mockReset().mockResolvedValueOnce(safety()).mockRejectedValue(new Error("down"));
    render(bar());
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByRole("button", { name: "Orders allowed" })).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(screen.getByRole("button", { name: "Order status unknown" })).toBeInTheDocument();
    expect(screen.queryByText("Orders allowed")).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

it("shows Paper trading, Live trading or neither, from the portfolio mode", async () => {
  const view = render(bar({ portfolio: portfolio("paper") }));
  expect(screen.getByText("Paper trading")).toBeInTheDocument();
  expect(screen.getByText("Cash ₹1,25,000.00")).toBeInTheDocument();
  view.rerender(bar({ portfolio: portfolio("live") }));
  expect(screen.getByText("Live trading")).toBeInTheDocument();
  expect(screen.queryByText("Paper trading")).toBeNull();
  for (const unknown of [portfolio(null, null), portfolio("replay", null), null]) {
    view.rerender(bar({ portfolio: unknown }));
    expect(screen.queryByText(/(Paper|Live) trading/)).toBeNull();
    expect(screen.getByText("Cash —")).toBeInTheDocument();
  }
  await screen.findByRole("button", { name: "Orders allowed" });
});

it("says 'Prices as of', 'Delayed prices' or 'Market closed' with the time, for the three price states", async () => {
  const asOf = Date.UTC(2026, 11, 24, 5, 12, 7); // 10:42:07 IST
  const view = render(bar({ priceState: "live", asOf }));
  expect(screen.getByText("Prices as of 10:42:07")).toBeInTheDocument();
  view.rerender(bar({ priceState: "delayed", asOf }));
  expect(screen.getByText("Delayed prices, as of 10:42:07")).toBeInTheDocument();
  view.rerender(bar({ priceState: "closed", asOf }));
  expect(screen.getByText("Market closed. Last price 10:42:07.")).toBeInTheDocument();
  view.rerender(bar({ priceState: "closed", asOf: null }));
  expect(screen.getByText("Market closed. Last price —.")).toBeInTheDocument();
  view.rerender(bar({ priceState: "none" }));
  expect(screen.queryByText(/Prices as of|Delayed|Market closed/)).toBeNull();
  await screen.findByRole("button", { name: "Orders allowed" });
});

it("shows the market strip from server figures, with the live quote over them, and '—' for a made-up row", async () => {
  const view = render(bar({ quotes: { "IDX:NIFTY": { instrument: "IDX:NIFTY", ltp: 24100.5, changePct: 0.82 } as Props["quotes"][string] } }));
  expect(await screen.findByText("24,100.50")).toBeInTheDocument();
  expect(screen.getByText("+0.82%")).toBeInTheDocument();
  expect(screen.getByText("30 up")).toBeInTheDocument();
  expect(screen.getByText("18 down")).toBeInTheDocument();
  expect(screen.getByText("13.50")).toBeInTheDocument();
  view.unmount();

  vi.mocked(api.getMarketOverview).mockResolvedValue({
    ...overview,
    indices: overview.indices.map((index) => ({ ...index, source: "unavailable" })),
    breadth: { ...overview.breadth, advancers: 0, decliners: 0, total: 0 },
  });
  render(bar());
  expect(await screen.findByText("Nifty 50")).toBeInTheDocument();
  expect(screen.queryByText("24,000.00")).toBeNull();
  expect(screen.queryByText("0 up")).toBeNull();
});

it("keeps the market strip, with dashes, after a failed read", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(api.getMarketOverview).mockReset().mockResolvedValueOnce(overview).mockRejectedValue(new Error("down"));
    render(bar({ quotes: { "IDX:NIFTY": { instrument: "IDX:NIFTY", ltp: 24100.5 } as Props["quotes"][string] } }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("13.50")).toBeInTheDocument();
    // The overview's change belongs to the overview's older price.
    expect(screen.getByText("Nifty 50").parentElement).toHaveTextContent("Nifty 5024,100.50—");
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(screen.queryByText("13.50")).toBeNull();
    expect(screen.getByText("VIX").parentElement).toHaveTextContent("VIX——");
    // The live price does not depend on that read.
    expect(screen.getByText("Nifty 50").parentElement).toHaveTextContent("Nifty 5024,100.50—");
  } finally {
    vi.useRealTimers();
  }
});

it("has no control that sends an order or changes the kill switch", async () => {
  const trip = vi.spyOn(api, "safetyKillSwitch");
  const arm = vi.spyOn(api, "safetyLiveOrders");
  render(bar({ portfolio: portfolio("live") }));
  const chip = await screen.findByRole("button", { name: "Orders allowed" });
  fireEvent.click(chip);
  // The chip opens an explanation; the one way on is a link to another page.
  expect(screen.getAllByRole("button")).toEqual([chip]);
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.queryByRole("switch")).toBeNull();
  expect(trip).not.toHaveBeenCalled();
  expect(arm).not.toHaveBeenCalled();
});

it("searches as you type; arrows and Enter pick a stock; a slow earlier answer is ignored; futures, options and other exchanges are left out", async () => {
  let answerSlow: (found: InstrumentMatch[]) => void = () => {};
  const search = vi.mocked(api.searchInstruments).mockImplementation((q) =>
    q === "t"
      ? new Promise((resolve) => (answerSlow = resolve))
      : Promise.resolve([
          stock("NSE:TATASTEEL"),
          stock("NFO:TATASTEEL", { asset_class: "future" }),
          stock("NSE:TATASTEEL|2026-12-31|100|CE", { asset_class: "option" }),
          stock("NSE:TATAINDEX", { asset_class: "index" }),
          stock("BSE:TATASTEEL"),
          stock("NSE:TATAPOWER"),
        ]),
  );
  const onSelect = vi.fn();
  render(bar({ onSelect }));
  const box = screen.getByRole("combobox", { name: "Search stocks" });
  fireEvent.change(box, { target: { value: "  " } });
  fireEvent.change(box, { target: { value: "t" } });
  await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
  fireEvent.change(box, { target: { value: "ta" } });
  const list = await screen.findByRole("listbox");
  await act(async () => answerSlow([stock("NSE:TCS")]));
  expect(within(list).getAllByRole("option").map((o) => o.textContent)).toEqual(["TATASTEEL", "TATAPOWER"]);

  fireEvent.keyDown(box, { key: "ArrowDown" });
  expect(within(list).getByRole("option", { name: "TATAPOWER" })).toHaveAttribute("aria-selected", "true");
  fireEvent.keyDown(box, { key: "ArrowDown" });
  fireEvent.keyDown(box, { key: "ArrowUp" });
  fireEvent.keyDown(box, { key: "Enter" });
  expect(onSelect).toHaveBeenCalledExactlyOnceWith("NSE:TATAPOWER");
  expect(box).toHaveValue("");
  expect(screen.queryByRole("listbox")).toBeNull();
});

it("scrolls the result the arrow keys highlight into view", async () => {
  vi.mocked(api.searchInstruments).mockResolvedValue([stock("NSE:TCS"), stock("NSE:TATASTEEL"), stock("NSE:TATAPOWER")]);
  const scrolled: [Element, unknown][] = [];
  // jsdom has no scrollIntoView to spy on.
  Element.prototype.scrollIntoView = function (this: Element, options?: unknown) {
    scrolled.push([this, options]);
  };
  try {
    render(bar());
    const box = screen.getByRole("combobox", { name: "Search stocks" });
    fireEvent.change(box, { target: { value: "t" } });
    const options = within(await screen.findByRole("listbox")).getAllByRole("option");
    fireEvent.keyDown(box, { key: "ArrowUp" });
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(scrolled).toEqual([
      [options[2], { block: "nearest" }],
      [options[0], { block: "nearest" }],
    ]);
  } finally {
    delete (Element.prototype as Partial<Element>).scrollIntoView;
  }
});

it("says so when a finished search found no NSE share, and not before", async () => {
  let answer: (found: InstrumentMatch[]) => void = () => {};
  const search = vi.mocked(api.searchInstruments).mockImplementation(() => new Promise((resolve) => (answer = resolve)));
  render(bar());
  fireEvent.change(screen.getByRole("combobox", { name: "Search stocks" }), { target: { value: "zzz" } });
  await waitFor(() => expect(search).toHaveBeenCalled());
  expect(screen.queryByText("No NSE stock found")).toBeNull();
  await act(async () => answer([stock("BSE:ZZZ")]));
  expect(screen.getByText("No NSE stock found")).toHaveAttribute("role", "status");
});

it("highlights the first result again when the search field was left", async () => {
  vi.mocked(api.searchInstruments).mockResolvedValue([stock("NSE:TCS"), stock("NSE:TATASTEEL")]);
  render(bar());
  const box = screen.getByRole("combobox", { name: "Search stocks" });
  fireEvent.focus(box);
  fireEvent.change(box, { target: { value: "t" } });
  await screen.findByRole("listbox");
  fireEvent.keyDown(box, { key: "ArrowDown" });
  expect(screen.getByRole("option", { name: "TATASTEEL" })).toHaveAttribute("aria-selected", "true");
  fireEvent.blur(box);
  fireEvent.focus(box);
  expect(screen.getByRole("option", { name: "TCS" })).toHaveAttribute("aria-selected", "true");
});
