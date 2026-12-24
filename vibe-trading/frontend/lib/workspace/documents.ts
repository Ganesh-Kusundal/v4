export type WatchlistDoc = { v: 1; symbols: string[] }; // "NSE:RELIANCE"

export const LAYOUT_ID = "workspace:layout";
export const WATCHLIST_ID = "workspace:watchlist";

const WATCHLIST_LIMIT = 50;

export function parseWatchlist(raw: unknown): WatchlistDoc | null {
  const doc = raw as Partial<WatchlistDoc> | null;
  if (doc?.v !== 1 || !Array.isArray(doc.symbols) || !doc.symbols.every((s) => typeof s === "string")) return null;
  return { v: 1, symbols: [...new Set(doc.symbols)].slice(0, WATCHLIST_LIMIT) };
}
