import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { instrumentDrawingsKey } from "openalgo-charts/draw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError, type PortfolioSnapshot, type SafetyStatus } from "@/lib/api";
import type { Interval } from "@/lib/workspace/address";
import type { LayoutDoc } from "@/lib/workspace/documents";
import type { WorkspaceDrawings } from "@/lib/workspace/drawings";
import { Workspace } from "../Workspace";

type ChartProps = {
  symbol: string;
  interval: Interval;
  layout: LayoutDoc;
  drawings: WorkspaceDrawings;
  onInterval(interval: Interval): void;
  onLayout(change: Pick<LayoutDoc, "widget" | "shownAgainst">): void;
};
const chart = vi.hoisted(() => ({ created: 0, props: null as unknown }));
const chartProps = () => chart.props as ChartProps;

vi.mock("@/components/workspace/PriceChart", () => ({
  PriceChart: (props: ChartProps) => {
    chart.props = props;
    useEffect(() => void (chart.created += 1), []);
    return <div data-testid="chart">{`${props.symbol} ${props.interval}`}</div>;
  },
}));
const stream = vi.hoisted(() => ({ quotes: {}, status: "idle", lastTickAt: null }));
vi.mock("@/hooks/useLiveQuotes", () => ({ useLiveQuotes: () => stream }));

const layout = (over: Partial<LayoutDoc> = {}): LayoutDoc => ({
  v: 1,
  symbol: "NSE:TCS",
  interval: "15m",
  listWidth: 300,
  widget: null,
  shownAgainst: null,
  ...over,
});

let stored: Record<string, unknown>;
let revision = 1;
let put: ReturnType<typeof vi.fn<typeof api.putSavedWorkspace>>;

function setWidth(px: number) {
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query) =>
      ({
        matches: px <= Number(/max-width: ([\d.]+)px/.exec(query)?.[1] ?? 0),
        addEventListener: () => {},
        removeEventListener: () => {},
      }) as unknown as MediaQueryList,
  );
}

function open(search = "") {
  const router = createMemoryRouter(
    [
      { path: "/workspace", element: <Workspace /> },
      { path: "/before", element: null },
    ],
    { initialEntries: ["/before", `/workspace${search}`], initialIndex: 1 },
  );
  const view = render(<RouterProvider router={router} />);
  return { router, ...view };
}

const setHidden = (state: "hidden" | "visible") => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
};

beforeEach(() => {
  vi.restoreAllMocks();
  chart.created = 0;
  chart.props = null;
  stored = { "workspace:layout": layout() };
  vi.spyOn(api, "getSavedWorkspace").mockImplementation(async (id) => {
    const data = stored[id];
    return data ? ({ data, revision } as Awaited<ReturnType<typeof api.getSavedWorkspace>>) : null;
  });
  put = vi.fn(async (id: string, body: { data: unknown }) => {
    stored[id] = body.data;
    return { revision: ++revision };
  }) as unknown as typeof put;
  vi.spyOn(api, "putSavedWorkspace").mockImplementation(put);
  vi.spyOn(api, "getSafety").mockResolvedValue({ orders_allowed: true } as SafetyStatus);
  vi.spyOn(api, "getMarketOverview").mockRejectedValue(new Error("not needed here"));
  vi.spyOn(api, "getPortfolio").mockResolvedValue({ status: "ok", snapshot: null });
  vi.spyOn(api, "getStockFacts").mockResolvedValue([]);
  vi.spyOn(api, "getBatchQuotes").mockResolvedValue({ quotes: {}, errors: {}, count: 0, ts: 0 });
  vi.spyOn(api, "searchInstruments").mockImplementation(async (q) => [
    { instrument_id: `NSE:${q.toUpperCase()}`, symbol: q.toUpperCase(), exchange: "NSE", asset_class: "equity" },
  ]);
});

// The saved documents live as long as the app, so nothing unsaved may reach the next test.
afterEach(async () => {
  await act(async () => setHidden("hidden"));
  setHidden("visible");
});

async function pick(symbol: string) {
  const box = screen.getByRole("combobox", { name: "Search stocks" });
  fireEvent.change(box, { target: { value: symbol } });
  await screen.findByRole("option", { name: symbol });
  fireEvent.keyDown(box, { key: "Enter" });
}

it("opens NSE:RELIANCE at 5m with no saved layout and no address, and draws nothing before the answer", async () => {
  stored = {};
  let answer: (value: null) => void = () => {};
  vi.mocked(api.getSavedWorkspace).mockImplementation((id) =>
    id === "workspace:layout" ? new Promise((resolve) => (answer = resolve)) : Promise.resolve(null),
  );
  open();
  await act(async () => {});
  expect(screen.queryByTestId("chart")).toBeNull();
  expect(screen.queryByText("RELIANCE")).toBeNull();
  await act(async () => answer(null));
  expect(await screen.findByTestId("chart")).toHaveTextContent("NSE:RELIANCE 5m");
});

it("opens the stock in the address over the saved one, and creates the chart once", async () => {
  const { router } = open("?mode=research&symbol=NSE:INFY&tf=1h");
  expect(await screen.findByTestId("chart")).toHaveTextContent("NSE:INFY 1h");
  expect(chartProps().layout.listWidth).toBe(300);
  await pick("WIPRO");
  await waitFor(() => expect(screen.getByTestId("chart")).toHaveTextContent("NSE:WIPRO 1h"));
  act(() => chartProps().onInterval("1d"));
  await waitFor(() => expect(screen.getByTestId("chart")).toHaveTextContent("NSE:WIPRO 1d"));
  expect(chart.created).toBe(1);
  expect(router.state.location.search).toContain("mode=trade");
});

it("puts the chosen stock and interval in the address, and Back returns to the previous stock", async () => {
  const { router } = open();
  expect(await screen.findByTestId("chart")).toHaveTextContent("NSE:TCS 15m");
  await waitFor(() => expect(router.state.location.search).toBe("?mode=trade&symbol=NSE%3ATCS&tf=15m"));
  await pick("INFY");
  await waitFor(() => expect(router.state.location.search).toBe("?mode=trade&symbol=NSE%3AINFY&tf=15m"));
  act(() => chartProps().onInterval("5m"));
  await waitFor(() => expect(router.state.location.search).toBe("?mode=trade&symbol=NSE%3AINFY&tf=5m"));
  await act(() => router.navigate(-1));
  await act(() => router.navigate(-1));
  await waitFor(() => expect(screen.getByTestId("chart")).toHaveTextContent("NSE:TCS 15m"));
  // Filling in a bare address is not a step of its own.
  await act(() => router.navigate(-1));
  expect(router.state.location.pathname).toBe("/before");
});

it("says 'NSE shares only' for a rejected address and opens the saved stock", async () => {
  open("?symbol=BSE:INFY&tf=5m");
  expect(await screen.findByTestId("chart")).toHaveTextContent("NSE:TCS 5m");
  expect(screen.getByText("BSE:INFY can't be shown. The workspace covers NSE shares only.")).toBeInTheDocument();
  await pick("INFY");
  await waitFor(() => expect(screen.queryByText(/NSE shares only/)).toBeNull());
});

it("saves the stock, the interval and what the chart reports into one layout", async () => {
  open("?symbol=NSE:INFY&tf=1h");
  await screen.findByTestId("chart");
  const shownAgainst = { symbol: "NSE:INFY", interval: "1h" as const, lastTime: 5 };
  act(() => chartProps().onLayout({ widget: null, shownAgainst }));
  await waitFor(() => expect(put).toHaveBeenCalled(), { timeout: 3_000 });
  expect(stored["workspace:layout"]).toEqual(layout({ symbol: "NSE:INFY", interval: "1h", shownAgainst }));
});

it("shows 'Changed in another tab' with both choices when a save gets a 409", async () => {
  open();
  await screen.findByTestId("chart");
  put.mockRejectedValueOnce(new ApiError("changed", 409));
  await pick("INFY");
  expect(await screen.findByText("Changed in another tab", undefined, { timeout: 3_000 })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Keep mine" })).toBeInTheDocument();

  // Theirs shows another stock: the page goes there and the chart starts again from it.
  stored["workspace:layout"] = layout({ symbol: "NSE:SBIN", interval: "1d" });
  const replaced = chartProps();
  fireEvent.click(screen.getByRole("button", { name: "Load theirs" }));
  await waitFor(() => expect(chart.created).toBe(2));
  expect(screen.getByTestId("chart")).toHaveTextContent("NSE:SBIN 1d");
  // A last word from the old chart is not put into their layout.
  act(() => replaced.onLayout({ widget: null, shownAgainst: { symbol: "NSE:INFY", interval: "15m", lastTime: 5 } }));
  expect(chartProps().layout.shownAgainst).toBeNull();
  expect(screen.queryByText("Changed in another tab")).toBeNull();
});

it("names the stock whose drawings could not be saved, also after leaving it", async () => {
  open("?symbol=NSE:M%26M&tf=5m");
  await screen.findByTestId("chart");
  const key = instrumentDrawingsKey({ symbol: "M&M", exchange: "NSE" })!;
  put.mockImplementation(async (id) => {
    if (id.startsWith("workspace:drawings:")) throw new ApiError("changed", 409);
    return { revision: ++revision } as Awaited<ReturnType<typeof api.putSavedWorkspace>>;
  });
  const { drawings } = chartProps();
  await act(async () => {
    await drawings.prime(key);
    drawings.set(key, { version: 2, drawings: [] });
  });
  await pick("INFY");
  await act(() => drawings.document(key).flush());
  expect(await screen.findByText("Changed in another tab")).toBeInTheDocument();
  expect(screen.getByText("M&M", { selector: "strong" })).toBeInTheDocument();
  await act(() => drawings.document(key).loadTheirs());
  expect(screen.queryByText("M&M", { selector: "strong" })).toBeNull();
});

it("changes the list's width from the keyboard, within limits, and marks a held stock", async () => {
  stored["workspace:watchlist"] = { v: 1, symbols: ["NSE:TCS", "NSE:INFY"] };
  vi.mocked(api.getPortfolio).mockResolvedValue({
    status: "ok",
    snapshot: {
      mode: "paper",
      accounts: [],
      positions: [
        { market: "NSE", symbol: "TCS", quantity: 3 },
        { market: "NSE", symbol: "INFY", quantity: 0 },
      ],
    } as unknown as PortfolioSnapshot,
  });
  open();
  const divider = await screen.findByRole("separator", { name: "Stock list" });
  expect(divider).toHaveAttribute("aria-valuenow", "300");
  fireEvent.keyDown(divider, { key: "ArrowRight" });
  expect(divider).toHaveAttribute("aria-valuenow", "316");
  fireEvent.keyDown(divider, { key: "Home" });
  fireEvent.keyDown(divider, { key: "ArrowLeft" });
  expect(divider).toHaveAttribute("aria-valuenow", divider.getAttribute("aria-valuemin"));
  expect(await screen.findAllByText("Held")).toHaveLength(1);
});

it("hides the market strip at 1180 px, turns the list into a Stocks button at 1000 px, and shows only the message and two links under 760 px", async () => {
  const market = vi.mocked(api.getMarketOverview);
  setWidth(1181);
  let view = open();
  await screen.findByTestId("chart");
  expect(market).toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Stocks" })).toBeNull();
  view.unmount();

  market.mockClear();
  setWidth(1180);
  view = open();
  await screen.findByTestId("chart");
  expect(market).not.toHaveBeenCalled();
  expect(screen.getByRole("region", { name: "Stock list" })).toBeInTheDocument();
  view.unmount();

  setWidth(1000);
  view = open();
  await screen.findByTestId("chart");
  expect(screen.queryByRole("region", { name: "Stock list" })).toBeNull();
  const button = screen.getByRole("button", { name: "Stocks" });
  fireEvent.click(button);
  const list = screen.getByRole("region", { name: "Stock list" });
  fireEvent.keyDown(list, { key: "Escape" });
  expect(screen.queryByRole("region", { name: "Stock list" })).toBeNull();
  expect(button).toHaveFocus();
  view.unmount();

  chart.created = 0;
  vi.mocked(api.getSavedWorkspace).mockClear();
  setWidth(759);
  open();
  expect(screen.getByText("The workspace needs a wider screen.")).toBeInTheDocument();
  expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/portfolio", "/dashboard"]);
  expect(api.getSavedWorkspace).not.toHaveBeenCalled();
  expect(chart.created).toBe(0);
});
