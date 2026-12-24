export const INTERVALS = ["1m", "5m", "15m", "1h", "1d"] as const;
export type Interval = (typeof INTERVALS)[number];

const NSE_SHARE = /^NSE:[A-Z0-9&-]+$/;

export function parseAddress(search: URLSearchParams): { symbol: string | null; interval: Interval | null; rejected: string | null } {
  const raw = search.get("symbol");
  const upper = raw?.toUpperCase() ?? "";
  const symbol = NSE_SHARE.test(upper) ? upper : null;
  return {
    symbol,
    interval: INTERVALS.find((interval) => interval === search.get("tf")) ?? null,
    rejected: symbol ? null : raw || null,
  };
}

export function toSearch(symbol: string, interval: Interval): string {
  return `?${new URLSearchParams({ mode: "trade", symbol, tf: interval })}`;
}
