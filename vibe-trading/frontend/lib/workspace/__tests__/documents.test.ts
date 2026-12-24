import { stripView, type WidgetState } from "openalgo-charts/widget";
import { describe, expect, it } from "vitest";
import { drawingsId, parseLayout, parseWatchlist, sameLayout, type LayoutDoc } from "../documents";

describe("parseWatchlist", () => {
  it("keeps at most 50 stocks, without repeats, and rejects a watchlist that is not a list of strings", () => {
    const many = Array.from({ length: 60 }, (_, i) => `NSE:S${i}`);
    expect(parseWatchlist({ v: 1, symbols: ["NSE:S0", ...many] })).toEqual({ v: 1, symbols: many.slice(0, 50) });
    for (const bad of [null, "NSE:S0", {}, { v: 2, symbols: [] }, { v: 1, symbols: "NSE:S0" }, { v: 1, symbols: [1] }]) {
      expect(parseWatchlist(bad)).toBeNull();
    }
  });
});

describe("parseLayout", () => {
  const layout = {
    v: 1,
    symbol: "NSE:M&M",
    interval: "5m",
    listWidth: 240,
    widget: { version: 1 },
    shownAgainst: { symbol: "NSE:M&M", interval: "5m", lastTime: 1700000000 },
  };

  it("reads a saved layout, with or without chart state, and rejects anything else", () => {
    expect(parseLayout(layout)).toEqual(layout);
    const bare = { ...layout, widget: null, shownAgainst: null };
    expect(parseLayout(bare)).toEqual(bare);
    const bad = [
      { v: 2 },
      { symbol: "BSE:INFY" },
      { symbol: 1 },
      { interval: "2m" },
      { interval: null },
      { interval: undefined },
      { interval: 5 },
      { listWidth: "240" },
      { widget: "x" },
      { widget: undefined },
      { shownAgainst: { symbol: "NSE:M&M", interval: "5m" } },
    ];
    for (const change of bad) expect(parseLayout({ ...layout, ...change })).toBeNull();
    expect(parseLayout(null)).toBeNull();
  });

  it("names a stock's drawings document", () => {
    expect(drawingsId("NSE:M%26M")).toBe("workspace:drawings:NSE:M%26M");
  });
});

describe("sameLayout", () => {
  const scale = { marginTop: 0.1, marginBottom: 0.1, minMove: 0.05, mode: "normal", inverted: false, autoScale: true };
  const pinned = { ...scale, autoScale: false, range: { min: 1, max: 2 }, ratioLock: { barSpacing: 8, height: 300 } };
  const chart = {
    version: 2,
    viewport: { from: 10, to: 90 },
    barSpacing: 8,
    grid: { vertLines: true, horzLines: true },
    panes: [{ weight: 3, priceScale: pinned, scales: { left: pinned } }],
    indicators: [{ indicatorId: "sma", settings: { length: 9 }, paneIndex: 0 }],
  };
  const widget = { version: 1, symbol: "INFY", exchange: "NSE", interval: "5m", chartType: "candles", theme: "light", chart, rail: null };
  const layout = { v: 1, symbol: "NSE:INFY", interval: "5m", listWidth: 240, widget, shownAgainst: null } as unknown as LayoutDoc;
  const withWidget = (change: object) => ({ ...layout, widget: { ...widget, ...change } as unknown as WidgetState });
  const withChart = (change: object) => withWidget({ chart: { ...chart, ...change } });

  it("ignores the stock, the interval, the theme and the part of the chart being looked at", () => {
    const shown = { symbol: "NSE:TCS", interval: "1h", lastTime: 1700000000 } as const;
    expect(sameLayout(layout, { ...layout, symbol: "NSE:TCS", interval: "1h", shownAgainst: shown })).toBe(true);
    expect(sameLayout(layout, withWidget({ symbol: "TCS", exchange: "BSE", interval: "1h", theme: "dark" }))).toBe(true);
    // The library's own idea of the view, so that an upgrade which changes it fails here.
    expect(sameLayout(layout, withChart(stripView(layout.widget!.chart)))).toBe(true);
    // The library writes this copy of `grid` after a restore.
    expect(sameLayout(layout, withChart({ canvas: { grid: chart.grid } }))).toBe(true);
  });

  it("counts anything a person drew, added or arranged as different", () => {
    const pane = chart.panes[0];
    const changed = [
      { ...layout, listWidth: 300 },
      { ...layout, widget: null },
      withWidget({ chartType: "line" }),
      withWidget({ rail: { hidden: ["fib"] } }),
      withChart({ drawings: [{ id: "a" }] }),
      withChart({ alerts: { version: 1, alerts: [{ id: "a" }] } }),
      withChart({ indicators: [] }),
      withChart({ indicators: [{ ...chart.indicators[0], settings: { length: 20 } }] }),
      withChart({ panes: [{ ...pane, weight: 2 }] }),
      withChart({ panes: [{ ...pane, priceScale: { ...pinned, mode: "log" } }] }),
      withChart({ panes: [{ ...pane, scales: { left: { ...pinned, inverted: true } } }] }),
      withChart({ grid: { vertLines: false, horzLines: true } }),
      withChart({ canvas: { grid: { vertLines: false, horzLines: true } } }),
      withChart({ canvas: { crosshair: { color: "red" } } }),
    ];
    changed.forEach((other, i) => expect(sameLayout(layout, other), `change ${i}`).toBe(false));
  });
});
