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
  if (address.symbol !== doc.symbol || address.interval !== doc.interval) return null;
  const { widget, shownAgainst: shown } = doc;
  if (typeof widget !== "object" || Array.isArray(widget)) return null;
  const shownOk =
    shown === null ||
    (typeof shown?.symbol === "string" && INTERVALS.includes(shown.interval) && Number.isFinite(shown.lastTime));
  return shownOk ? (doc as LayoutDoc) : null;
}
