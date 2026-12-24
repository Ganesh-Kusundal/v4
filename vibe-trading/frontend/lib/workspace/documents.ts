import type { WidgetState } from "openalgo-charts/widget";
import { INTERVALS, parseAddress, type Interval } from "./address";

export type LayoutDoc = {
  v: 1;
  symbol: string;
  interval: Interval;
  listWidth: number;
  widget: WidgetState | null;
  shownAgainst: { symbol: string; interval: Interval; lastTime: number } | null;
};
export type WatchlistDoc = { v: 1; symbols: string[] }; // "NSE:RELIANCE"

export const LAYOUT_ID = "workspace:layout";
export const WATCHLIST_ID = "workspace:watchlist";

export const drawingsId = (key: string): string => `workspace:drawings:${key}`;

const WATCHLIST_LIMIT = 50;

export function parseWatchlist(raw: unknown): WatchlistDoc | null {
  const doc = raw as Partial<WatchlistDoc> | null;
  if (doc?.v !== 1 || !Array.isArray(doc.symbols) || !doc.symbols.every((s) => typeof s === "string")) return null;
  return { v: 1, symbols: [...new Set(doc.symbols)].slice(0, WATCHLIST_LIMIT) };
}

export function parseLayout(raw: unknown): LayoutDoc | null {
  const doc = raw as Partial<LayoutDoc> | null;
  if (doc?.v !== 1 || typeof doc.symbol !== "string" || !Number.isFinite(doc.listWidth)) return null;
  const address = parseAddress(new URLSearchParams({ symbol: doc.symbol, tf: String(doc.interval) }));
  if (address.symbol !== doc.symbol || !address.interval || address.interval !== doc.interval) return null;
  const { widget, shownAgainst: shown } = doc;
  if (typeof widget !== "object" || Array.isArray(widget)) return null;
  const shownOk =
    shown === null ||
    (typeof shown?.symbol === "string" && INTERVALS.includes(shown.interval) && Number.isFinite(shown.lastTime));
  return shownOk ? (doc as LayoutDoc) : null;
}

/** Whether two layouts differ only in what is being looked at: stock, interval, theme and view. */
export function sameLayout(a: LayoutDoc, b: LayoutDoc): boolean {
  return JSON.stringify(withoutView(a)) === JSON.stringify(withoutView(b));
}

// JSON leaves undefined fields out. This is the library's `stripView`, which must not load before the page opens.
function withoutView({ widget, ...layout }: LayoutDoc) {
  const own = { ...layout, symbol: undefined, interval: undefined, shownAgainst: undefined };
  if (!widget) return own;
  const { chart } = widget;
  const scaleOf = (scale: object | undefined) => scale && { ...scale, autoScale: true, range: undefined, ratioLock: undefined };
  const panes = chart.panes?.map((pane) => ({
    ...pane,
    priceScale: scaleOf(pane.priceScale),
    scales: pane.scales && Object.entries(pane.scales).map(([id, scale]) => [id, scaleOf(scale)]),
  }));
  return {
    ...own,
    widget: { ...widget, symbol: undefined, exchange: undefined, interval: undefined, theme: undefined, chart: undefined },
    chart: { ...chart, viewport: undefined, barSpacing: undefined, panes, canvas: { ...chart.canvas, grid: undefined } },
    // After a restore the library also writes `grid` here, so a missing one is not a change.
    canvasGrid: chart.canvas?.grid ?? chart.grid,
  };
}
