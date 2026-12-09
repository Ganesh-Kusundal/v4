/**
 * Dashboard live-index overlay (spec 0007 P5).
 *
 * Headline benchmark cards render from the REST market overview (Yahoo
 * symbols). When the gateway tick socket is live, their last/%d values are
 * overlaid from `IDX:` quotes; when it is not, the REST overview is polled
 * as the fallback. The mapping mirrors the backend gateway index table
 * (`GATEWAY_INDEX_IDS` in backend/services/gateway.ts).
 */

export const GATEWAY_LIVE_INDEX_IDS: Record<string, string> = {
  "^NSEI": "IDX:NIFTY",
  "^NSEBANK": "IDX:BANKNIFTY",
  "^BSESN": "IDX:SENSEX",
  "^INDIAVIX": "IDX:INDIA VIX",
  "^CNXIT": "IDX:NIFTY IT",
  NIFTY: "IDX:NIFTY",
  BANKNIFTY: "IDX:BANKNIFTY",
  SENSEX: "IDX:SENSEX",
  INDIAVIX: "IDX:INDIA VIX",
  "NIFTY IT": "IDX:NIFTY IT",
};

export function gatewayLiveIndexId(symbol: string): string | null {
  return GATEWAY_LIVE_INDEX_IDS[symbol] ?? null;
}

export interface LiveIndexItem {
  symbol: string;
  last: number;
  prev_close: number;
  change_1d_pct: number;
}

export interface LiveIndexQuote {
  ltp: number;
  changePct?: number;
  prevClose?: number;
}

export function overlayLiveIndex<T extends LiveIndexItem>(
  item: T,
  quote: LiveIndexQuote | undefined,
): T {
  if (!quote) return item;
  const change =
    quote.changePct ??
    (quote.prevClose !== undefined && quote.prevClose > 0
      ? ((quote.ltp - quote.prevClose) / quote.prevClose) * 100
      : item.prev_close > 0
        ? ((quote.ltp - item.prev_close) / item.prev_close) * 100
        : item.change_1d_pct);
  return { ...item, last: quote.ltp, change_1d_pct: change };
}

/** REST overview polling cadence while the live socket is not `live`. */
export function dashboardOverviewPollMs(status: string): number | null {
  return status === "live" ? null : 30_000;
}
