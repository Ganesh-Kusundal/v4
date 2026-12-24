import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { WidgetOptions } from "openalgo-charts/widget";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, type IndicatorCatalogueEntry } from "@/lib/api";
import type { LayoutDoc } from "@/lib/workspace/documents";
import { WorkspaceDrawings } from "@/lib/workspace/drawings";
import { PriceChart } from "../PriceChart";

type Listener = (payload: never) => void;
type Status = { state: string; error?: unknown };

function emitter() {
  const listeners = new Map<string, Set<Listener>>();
  return {
    on: (event: string, listener: Listener) => {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event)!.add(listener);
      return () => void listeners.get(event)!.delete(listener);
    },
    emit: (event: string, payload: unknown = {}) => listeners.get(event)?.forEach((listener) => listener(payload as never)),
  };
}

/** As much of the library's widget as the page uses. */
function fakeWidget(host: HTMLElement, options: WidgetOptions) {
  const widget = emitter();
  const chart = emitter();
  let { symbol = "", exchange = "", interval = "" } = options;
  let bars: { time: number }[] = [];
  const watchers = new Set<(state: { historyStatus: string }) => void>();
  const studies: { id: string; indicatorId: string; name: string; status: Status | null; dataStatus(): Status | null; retryData: () => void }[] = [];
  let next = 0;
  return {
    host,
    options,
    emit: widget.emit,
    emitChart: chart.emit,
    setBars: (to: typeof bars) => void (bars = to),
    history: (historyStatus: string) => watchers.forEach((watcher) => watcher({ historyStatus })),
    failStudy(at: number) {
      studies[at]!.status = { state: "error", error: new Error("down") };
      chart.emit("indicator:data-status");
    },
    studies,
    on: widget.on,
    symbol: () => symbol,
    exchange: () => exchange,
    interval: () => interval,
    setSymbol: vi.fn((s: string, e: string) => {
      symbol = s;
      exchange = e;
      bars = [];
      widget.emit("symbol", { symbol, exchange });
    }),
    setInterval: vi.fn((code: string) => {
      interval = code;
      widget.emit("interval", { interval });
    }),
    setTheme: vi.fn(),
    reload: vi.fn(),
    destroy: vi.fn(),
    restoreState: vi.fn(() => ({ applied: true })),
    getState: () => ({ version: 1, symbol, exchange, interval, chart: { version: 1, viewport: [1, 2], drawings: ["old"] } }),
    dataController: {
      bars: () => bars,
      subscribe: (watcher: (state: { historyStatus: string }) => void) => {
        watchers.add(watcher);
        return () => void watchers.delete(watcher);
      },
      loadMore: vi.fn(() => Promise.resolve([])),
    },
    draw: { setTool: vi.fn() },
    chart: {
      on: chart.on,
      indicators: () => studies,
      addIndicator: vi.fn((indicatorId: string) => {
        const study = {
          id: `study-${++next}`,
          indicatorId,
          name: indicatorId.replace("server:", "").toUpperCase(),
          status: null as Status | null,
          dataStatus: () => study.status,
          retryData: vi.fn(),
        };
        studies.push(study);
        chart.emit("objects:change");
      }),
      removeIndicator: vi.fn((id: string) => {
        studies.splice(studies.findIndex((study) => study.id === id), 1);
        chart.emit("indicatorRemoved");
      }),
    },
  };
}

const lib = vi.hoisted(() => ({
  widgets: [] as unknown[],
  firstLoad: undefined as unknown as (instrument: string, interval: string, bars: { time: number }[]) => void,
}));
const widgets = lib.widgets as ReturnType<typeof fakeWidget>[];

vi.mock("openalgo-charts/widget", async (original) => ({
  ...(await original<typeof import("openalgo-charts/widget")>()),
  createWidget: (host: HTMLElement, options: WidgetOptions) => {
    lib.widgets.push(fakeWidget(host, options));
    return lib.widgets.at(-1);
  },
}));
vi.mock("@/lib/workspace/feed", () => ({
  createFeed: (options: { onFirstLoad: typeof lib.firstLoad }) => {
    lib.firstLoad = options.onFirstLoad;
    return {};
  },
}));
vi.mock("@/lib/workspace/indicators", () => ({
  DEFAULT_INDICATORS: ["server:vwap", "server:rsi"],
  registerServerIndicators: vi.fn(),
}));

const chartState = { version: 1, viewport: [5, 9], barSpacing: 7, indicators: [{ indicatorId: "server:vwap" }], drawings: ["deleted since"] };
const saved = { version: 1, symbol: "RELIANCE", exchange: "NSE", interval: "5m", theme: "light", chart: chartState } as unknown as LayoutDoc["widget"];
const layout = (over: Partial<LayoutDoc> = {}): LayoutDoc => ({
  v: 1,
  symbol: "NSE:RELIANCE",
  interval: "5m",
  listWidth: 256,
  widget: null,
  shownAgainst: null,
  ...over,
});

type Props = ComponentProps<typeof PriceChart>;
async function show(over: Partial<Props> = {}) {
  const props: Props = {
    symbol: "NSE:RELIANCE",
    interval: "5m",
    layout: layout(),
    drawings: new WorkspaceDrawings(),
    dark: true,
    onInterval: vi.fn(),
    onLayout: vi.fn(),
    ...over,
  };
  const view = render(<PriceChart {...props} />);
  await settle();
  return {
    ...view,
    props,
    update: async (change: Partial<Props>) => {
      Object.assign(props, change);
      view.rerender(<PriceChart {...props} />);
      await settle();
    },
  };
}
// The library's modules load with a dynamic import, which takes real time the first time.
const settle = () => act(() => new Promise((done) => setTimeout(done, 20)));
const load = (bars: number[], instrument = "NSE:RELIANCE", interval = "5m") =>
  act(async () => {
    const list = bars.map((time) => ({ time }));
    widgets.at(-1)!.setBars(list);
    lib.firstLoad(instrument, interval, list);
    widgets.at(-1)!.emit("data", { symbol: instrument.split(":")[1], interval, bars: bars.length });
  });

beforeEach(async () => {
  // Warm the module cache, so that settle() only has to wait for promises.
  await Promise.all([import("openalgo-charts/widget"), import("openalgo-charts/draw")]);
  widgets.length = 0;
  vi.spyOn(api, "getSavedWorkspace").mockResolvedValue(null);
  vi.spyOn(api, "putSavedWorkspace").mockResolvedValue({ revision: 1 });
  vi.spyOn(api, "getIndicatorCatalogue").mockResolvedValue([
    { id: "vwap", name: "VWAP", placement: "overlay" },
    { id: "rsi", name: "RSI", placement: "pane" },
  ] as IndicatorCatalogueEntry[]);
});

describe("PriceChart", () => {
  it("creates the chart once, with the saved stock, after its drawings are loaded", async () => {
    const drawings = new WorkspaceDrawings();
    let primed!: () => void;
    const prime = vi.spyOn(drawings, "prime").mockImplementation(() => new Promise((done) => (primed = done)));
    const { update } = await show({ drawings, symbol: "NSE:M&M" });
    expect(prime).toHaveBeenCalledExactlyOnceWith("NSE:M%26M");
    expect(widgets).toHaveLength(0);

    primed();
    await settle();
    await update({ dark: false });
    expect(widgets).toHaveLength(1);
    expect(widgets[0]!.setTheme).toHaveBeenLastCalledWith("light");
    expect(widgets[0]!.setSymbol).not.toHaveBeenCalled();
    expect(widgets[0]!.options).toMatchObject({
      symbol: "M&M",
      exchange: "NSE",
      interval: "5m",
      timezone: "Asia/Kolkata",
      theme: "dark",
      drawingScope: "instrument",
      indicators: false,
      persist: false,
      loading: { refreshOnBarClose: true, refreshOnGap: true, maxBars: 20000 },
    });
    expect(widgets[0]!.options.onOrder).toBeUndefined();
  });

  it("adds VWAP and RSI only when there is no saved layout", async () => {
    const first = await show();
    await load([100]);
    expect(widgets[0]!.chart.addIndicator.mock.calls).toEqual([["server:vwap"], ["server:rsi"]]);
    first.unmount();

    await show({ layout: layout({ widget: saved }) });
    await load([100]);
    expect(widgets[1]!.restoreState).toHaveBeenCalledOnce();
    expect(widgets[1]!.chart.addIndicator).not.toHaveBeenCalled();
  });

  it("restores the visible range only when stock, interval and last bar time match; otherwise restores the rest", async () => {
    const at = { symbol: "NSE:RELIANCE", interval: "5m" as const, lastTime: 200 };
    const restored = async (shownAgainst: LayoutDoc["shownAgainst"]) => {
      const view = await show({ layout: layout({ widget: saved, shownAgainst }) });
      await load([100, 200]);
      const [state] = widgets.at(-1)!.restoreState.mock.calls[0] as unknown as [{ theme: string; chart: Record<string, unknown> }];
      view.unmount();
      return state;
    };

    const same = await restored(at);
    expect(same.chart).toMatchObject({ viewport: [5, 9], barSpacing: 7 });
    // The app picks the theme, and the drawings live in their own document.
    expect(same.theme).toBe("dark");
    expect(same.chart).not.toHaveProperty("drawings");

    for (const other of [{ ...at, symbol: "NSE:TCS" }, { ...at, interval: "1h" as const }, { ...at, lastTime: 100 }, null]) {
      const { chart } = await restored(other);
      expect(chart.viewport).toBeUndefined();
      expect(chart.barSpacing).toBeUndefined();
      expect(chart.indicators).toEqual(chartState.indicators);
    }
  });

  it("shows the last stock clicked when an earlier one answers later", async () => {
    const drawings = new WorkspaceDrawings();
    const { update } = await show({ drawings });
    const answer: Record<string, () => void> = {};
    vi.spyOn(drawings, "prime").mockImplementation((key) => new Promise((done) => (answer[key] = done)));
    await update({ symbol: "NSE:TCS" });
    await update({ symbol: "NSE:INFY" });
    answer["NSE:INFY"]!();
    await settle();
    answer["NSE:TCS"]!();
    await settle();
    expect(widgets[0]!.setSymbol).toHaveBeenCalledExactlyOnceWith("INFY", "NSE");
    expect(widgets).toHaveLength(1);
  });

  it("restores the layout on the stock it has bars for while the next stock's drawings are still loading", async () => {
    const drawings = new WorkspaceDrawings();
    const { update } = await show({ drawings, layout: layout({ widget: saved }) });
    let primed = () => {};
    vi.spyOn(drawings, "prime").mockImplementation(() => new Promise((done) => (primed = done)));
    await update({ symbol: "NSE:TCS" });
    await load([100]);
    // Restoring onto TCS would switch the chart before its drawings are there, and they would never show.
    expect(widgets[0]!.restoreState).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ symbol: "RELIANCE", exchange: "NSE" }),
    );
    primed();
    await settle();
    expect(widgets[0]!.setSymbol).toHaveBeenCalledExactlyOnceWith("TCS", "NSE");
  });

  it("shows 'No price history for X' when there are no bars, and 'Couldn't load prices for X' with Try again when the request fails", async () => {
    await show();
    await load([]);
    screen.getByText("No price history for RELIANCE");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();

    act(() => widgets[0]!.emit("data", { symbol: "RELIANCE", interval: "5m", bars: 0, error: "down" }));
    screen.getByText("Couldn't load prices for RELIANCE");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(widgets[0]!.reload).toHaveBeenCalledOnce();

    await load([100]);
    expect(screen.queryByText(/RELIANCE/)).toBeNull();
  });

  it("does not say prices could not be loaded while there are bars on screen", async () => {
    await show();
    await load([100]);
    act(() => widgets[0]!.emit("data", { symbol: "RELIANCE", interval: "5m", bars: 0, error: "timed out" }));
    expect(screen.queryByText(/Couldn't load prices/)).toBeNull();
  });

  it("covers the old chart until the chart is on the stock picked, and drops the old stock's notices", async () => {
    const drawings = new WorkspaceDrawings();
    const { update } = await show({ drawings });
    await load([]);
    act(() => widgets[0]!.failStudy(0));
    const { host } = widgets[0]!;
    screen.getByText("No price history for RELIANCE");
    expect(host).toHaveAttribute("aria-busy", "false");
    expect(host).not.toHaveClass("invisible");

    let primed = () => {};
    vi.spyOn(drawings, "prime").mockImplementation(() => new Promise((done) => (primed = done)));
    await update({ symbol: "NSE:TCS" });
    expect(host).toHaveAttribute("aria-busy", "true");
    expect(host).toHaveClass("invisible");
    expect(screen.queryByRole("status")).toBeNull();

    // Back before the other stock was ready: its chart never left.
    await update({ symbol: "NSE:RELIANCE" });
    expect(host).not.toHaveClass("invisible");
    screen.getByText("No price history for RELIANCE");

    await update({ symbol: "NSE:TCS" });
    primed();
    await settle();
    expect(widgets[0]!.setSymbol).toHaveBeenCalledExactlyOnceWith("TCS", "NSE");
    expect(host).toHaveAttribute("aria-busy", "false");
    expect(host).not.toHaveClass("invisible");
    expect(screen.queryByText(/No price history/)).toBeNull();
  });

  it("offers Try again when older bars could not be loaded", async () => {
    await show();
    await load([100]);
    act(() => widgets[0]!.history("error"));
    const row = screen.getByText("Couldn't load older prices").parentElement!;
    fireEvent.click(within(row).getByRole("button", { name: "Try again" }));
    expect(widgets[0]!.dataController.loadMore).toHaveBeenCalledOnce();
    act(() => widgets[0]!.history("loading"));
    expect(screen.queryByText("Couldn't load older prices")).toBeNull();
  });

  it("offers Try again when the list of indicators cannot be loaded, and saves nothing over the layout", async () => {
    vi.mocked(api.getIndicatorCatalogue).mockRejectedValueOnce(new Error("down")).mockRejectedValueOnce(new Error("down"));
    const { props } = await show({ layout: layout({ widget: saved }) });
    for (const asked of [1, 2]) {
      expect(api.getIndicatorCatalogue).toHaveBeenCalledTimes(asked);
      expect(widgets).toHaveLength(0);
      expect(screen.queryByText(/prices/)).toBeNull();
      screen.getByText("Couldn't load the list of indicators");
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await settle();
    }
    expect(widgets).toHaveLength(1);
    expect(screen.queryByRole("status")).toBeNull();
    expect(props.onLayout).not.toHaveBeenCalled();
  });

  it("keeps saying that the chart could not be built when another stock is picked", async () => {
    vi.mocked(api.getIndicatorCatalogue).mockRejectedValueOnce(new Error("down"));
    const { update } = await show();
    await update({ symbol: "NSE:TCS" });
    expect(screen.getByText("Couldn't load the list of indicators")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await settle();
    expect(widgets).toHaveLength(1);
    expect(widgets[0]!.options.symbol).toBe("TCS");
    expect(screen.queryByText("Couldn't load the list of indicators")).toBeNull();
  });

  it("passes no anchored-vwap or fixed-range-volume-profile tool", async () => {
    await show();
    const { tools } = widgets[0]!.options.rail as { tools: string[] };
    expect(tools).toContain("trend-line");
    expect(tools).not.toContain("anchored-vwap");
    expect(tools).not.toContain("fixed-range-volume-profile");
  });

  it("shows '{{name}} couldn't be loaded' with Try again when an indicator fails", async () => {
    await show();
    await load([100]);
    act(() => widgets[0]!.failStudy(1));
    const row = screen.getByText("RSI couldn't be loaded").parentElement!;
    expect(screen.queryByText("VWAP couldn't be loaded")).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Try again" }));
    expect(widgets[0]!.studies[1]!.retryData).toHaveBeenCalledOnce();

    widgets[0]!.studies[1]!.status = { state: "ready" };
    act(() => widgets[0]!.emitChart("indicator:data-status"));
    expect(screen.queryByText("RSI couldn't be loaded")).toBeNull();
  });

  it("destroys the chart and its subscriptions on unmount", async () => {
    const drawings = new WorkspaceDrawings();
    const { unmount } = await show({ drawings });
    await load([100]);
    const stopped = vi.spyOn(Set.prototype, "delete");
    unmount();
    // The one subscription outside the chart: the stock's saved drawings.
    expect(stopped.mock.contexts).toContain((drawings.document("NSE:RELIANCE") as unknown as { listeners: Set<unknown> }).listeners);
    stopped.mockRestore();
    expect(widgets[0]!.destroy).toHaveBeenCalledOnce();
  });

  it("adds and removes an indicator with the keyboard alone", async () => {
    const user = userEvent.setup();
    await show();
    await load([100]);
    const open = screen.getByRole("button", { name: "Indicators" });
    open.focus();
    await user.keyboard("{Enter}");
    await user.keyboard("rsi{Tab}{Enter}");
    expect(widgets[0]!.chart.addIndicator).toHaveBeenLastCalledWith("server:rsi");
    expect(screen.getAllByRole("button", { name: "Remove RSI" })).toHaveLength(2);

    screen.getByRole("button", { name: "Remove VWAP" }).focus();
    await user.keyboard("{Enter}");
    expect(widgets[0]!.chart.removeIndicator).toHaveBeenCalledExactlyOnceWith("study-1");
    expect(screen.queryByRole("button", { name: "Remove VWAP" })).toBeNull();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(open).toHaveFocus();
  });

  it("opens our picker, not the library's, from the right-click row", async () => {
    await show();
    const row = document.createElement("button");
    row.dataset.act = "chart-indicators";
    const library = vi.fn();
    const closed = vi.fn();
    row.addEventListener("click", library);
    row.addEventListener("keydown", closed);
    widgets[0]!.host.append(row);
    act(() => row.click());
    expect(library).not.toHaveBeenCalled();
    expect(closed.mock.calls[0]![0]).toMatchObject({ key: "Escape" });
    screen.getByRole("searchbox", { name: "Add an indicator" });
    // It covers the interval buttons, so working in the chart puts it away.
    fireEvent.pointerDown(widgets[0]!.host);
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  it("saves the layout after the person changes it, without the drawings, and what is pending on unmount", async () => {
    const { props, unmount } = await show();
    await load([100, 200]);
    // Moves the chart makes itself must not make another open tab's copy out of date.
    widgets[0]!.emitChart("zoom");
    await act(() => new Promise((done) => setTimeout(done, 300)));
    expect(props.onLayout).not.toHaveBeenCalled();

    fireEvent.pointerDown(widgets[0]!.host);
    widgets[0]!.emitChart("pan");
    expect(props.onLayout).not.toHaveBeenCalled();
    unmount();
    expect(props.onLayout).toHaveBeenCalledExactlyOnceWith({
      widget: expect.objectContaining({ chart: { version: 1, viewport: [1, 2] } }),
      shownAgainst: { symbol: "NSE:RELIANCE", interval: "5m", lastTime: 200 },
    });
  });

  it("saves what is pending when the page is hidden, before the document itself is sent", async () => {
    const order: string[] = [];
    const sent = () => void order.push("document");
    document.addEventListener("visibilitychange", sent);
    const { props, unmount } = await show({ onLayout: vi.fn(() => void order.push("chart")) });
    await load([100]);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const hide = () => document.dispatchEvent(new Event("visibilitychange"));
    hide();
    expect(props.onLayout).not.toHaveBeenCalled();

    order.length = 0;
    fireEvent.pointerDown(widgets[0]!.host);
    widgets[0]!.emitChart("pan");
    hide();
    expect(order).toEqual(["chart", "document"]);
    // Saved already, so the timer must not save it a second time.
    await act(() => new Promise((done) => setTimeout(done, 300)));
    expect(props.onLayout).toHaveBeenCalledOnce();

    const removed = vi.spyOn(document, "removeEventListener");
    unmount();
    expect(removed).toHaveBeenCalledWith("visibilitychange", expect.any(Function), true);
    document.removeEventListener("visibilitychange", sent);
    removed.mockRestore();
    hidden.mockRestore();
  });

  it("hides the library's alert entries, and the arrow keys skip them", async () => {
    // The real library: the entries must stand inside the element that hides them. jsdom cannot draw.
    const pen = new Proxy({}, { get: () => () => ({ width: 0, addColorStop() {} }) });
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(pen as never);
    const { createWidget, mountContextMenu } =
      await vi.importActual<typeof import("openalgo-charts/widget")>("openalgo-charts/widget");
    await show();
    const { host } = widgets[0]!;
    const real = createWidget(host, { symbol: "RELIANCE", exchange: "NSE", interval: "5m", persist: false });
    mountContextMenu(real.context);
    const alerts = '.oac-topbar__alerts, [data-act="chart-alerts"], [data-act^="alert-"]';
    expect(document.querySelectorAll(alerts).length).toBeGreaterThan(1);
    expect(host.querySelectorAll(alerts)).toHaveLength(document.querySelectorAll(alerts).length);
    for (const entry of [String.raw`.oac-topbar\_\_alerts`, "[data-mobile-action=alerts]", "[data-act=chart-alerts]", "[data-act^=alert-]"])
      // Joined, as Tailwind reads this file too: a template would be a class to it, with CSS that breaks the build.
      expect(host.className).toContain("[&_" + entry + "]:!hidden");

    // The library puts the focus on the first row, and a hidden one cannot take it.
    act(() => widgets[0]!.emitChart("contextmenu"));
    const rows = [...host.querySelectorAll<HTMLElement>(".oac-ctx__row")];
    const usable = rows.filter((row) => row.getAttribute("aria-disabled") !== "true");
    expect(usable.length).toBeGreaterThan(1);
    expect(usable.some((row) => row.matches(alerts))).toBe(false);
    expect(usable[0]).toHaveFocus();
    // The library makes its rows again when one that stays open is picked.
    rows.filter((row) => row.matches(alerts)).forEach((row) => row.removeAttribute("aria-disabled"));
    for (const _ of usable) {
      fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
      expect(document.activeElement!.matches(alerts)).toBe(false);
    }
    expect(usable[0]).toHaveFocus();
    real.destroy();
    canvas.mockRestore();
  });

  it("keeps a saved layout the library refused or lost indicators from, until the person replaces it", async () => {
    const reports = [
      { applied: false, reason: "state version 3 is newer than 2" },
      // The saved VWAP is no longer in the catalogue.
      { applied: true, chart: { indicators: 0 } },
    ];
    for (const report of reports) {
      const { props, unmount } = await show({ layout: layout({ widget: saved }) });
      const widget = widgets.at(-1)!;
      widget.restoreState.mockReturnValue(report);
      await load([100]);
      screen.getByText(
        report.applied ? /^Some of the saved chart couldn't be shown/ : "The saved version couldn't be read, so this is the default.",
      );
      expect(widget.chart.addIndicator).toHaveBeenCalledTimes(report.applied ? 0 : 2);

      fireEvent.pointerDown(widget.host);
      widget.emitChart("pan");
      await act(() => new Promise((done) => setTimeout(done, 300)));
      expect(props.onLayout).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole("button", { name: "Replace it" }));
      expect(props.onLayout).toHaveBeenCalledOnce();
      expect(screen.queryByRole("button", { name: "Replace it" })).toBeNull();
      fireEvent.pointerDown(widget.host);
      widget.emitChart("pan");
      unmount();
      expect(props.onLayout).toHaveBeenCalledTimes(2);
    }
  });

  it("reports an interval picked in the chart, not one the page set", async () => {
    const { props, update } = await show();
    await update({ interval: "1h" });
    expect(widgets[0]!.setInterval).toHaveBeenCalledExactlyOnceWith("1h");
    expect(props.onInterval).not.toHaveBeenCalled();
    act(() => widgets[0]!.setInterval("1d"));
    expect(props.onInterval).toHaveBeenCalledExactlyOnceWith("1d");
  });

  it("builds the chart again for another layout or other drawings, but not for its own changes", async () => {
    const drawings = new WorkspaceDrawings();
    const { props, update } = await show({ drawings });
    await load([100]);
    fireEvent.pointerDown(widgets[0]!.host);
    widgets[0]!.emit("layout", { reason: "chartType" });
    await act(() => new Promise((done) => setTimeout(done, 300)));
    const [mine] = vi.mocked(props.onLayout).mock.calls[0]!;
    await update({ layout: layout(mine) });
    const store = widgets[0]!.options.drawingStore!;
    act(() => void store.set("NSE:RELIANCE", { version: 2, drawings: [] }));
    await settle();
    expect(widgets).toHaveLength(1);

    await update({ layout: layout({ widget: { ...saved! } }) });
    expect(widgets).toHaveLength(2);
    expect(widgets[0]!.destroy).toHaveBeenCalledOnce();

    vi.mocked(api.getSavedWorkspace).mockResolvedValue({ data: { version: 2, drawings: [] }, revision: 4 });
    await act(() => drawings.document("NSE:RELIANCE").loadTheirs());
    await settle();
    expect(widgets).toHaveLength(3);
  });

  it("does not start a drawing while the stock's saved ones could not be read", async () => {
    vi.mocked(api.getSavedWorkspace).mockRejectedValue(new Error("down"));
    const drawings = new WorkspaceDrawings();
    await show({ drawings });
    act(() => widgets[0]!.emitChart("draw:tool", { tool: "trend-line" }));
    expect(widgets[0]!.draw.setTool).toHaveBeenCalledExactlyOnceWith(null);
    // The library's tool buttons would show the refused tool as picked.
    expect(widgets[0]!.host.className).toContain(".oac-rail]:!hidden");

    vi.mocked(api.getSavedWorkspace).mockResolvedValue(null);
    await act(() => drawings.prime("NSE:RELIANCE"));
    act(() => widgets[0]!.emitChart("draw:tool", { tool: "trend-line" }));
    expect(widgets[0]!.draw.setTool).toHaveBeenCalledOnce();
    expect(widgets[0]!.host.className).not.toContain("oac-rail");
  });
});
