/** Pure parts of the Order Flow page: merging polls and pixel maths. No market numbers are made here. */
import type { Schemas } from "./client";

export type OrderFlowSnapshot = Schemas["OrderFlowSnapshot"];
export type OrderFlowColumn = Schemas["OrderFlowColumn"];
export type OrderFlowTrade = Schemas["OrderFlowTrade"];

export interface OrderFlowData {
  latest: OrderFlowSnapshot | null;
  columns: OrderFlowColumn[];
  trades: OrderFlowTrade[];
}

export const EMPTY_ORDER_FLOW: OrderFlowData = { latest: null, columns: [], trades: [] };
/** The server's own window; the page shows a slice of it, so widening the view loses nothing. */
export const MAX_COLUMNS = 1800;
export const MAX_TRADES = 3000;

export function cursors(data: OrderFlowData): { since_t: number; since_trade: number } {
  return { since_t: data.columns.at(-1)?.t ?? 0, since_trade: data.trades.at(-1)?.seq ?? 0 };
}

/**
 * Columns are replaced by `t`, trades appended by `seq`. A live/demo switch restarts `seq`,
 * so everything is dropped and the next poll (cursors 0) loads afresh.
 * shortcut: another tab that stops and restarts the same watch in the same mode is not
 * noticed (tape pauses until `seq` catches up); needs a watch id from the server.
 */
export function mergeSnapshot(data: OrderFlowData, snap: OrderFlowSnapshot): OrderFlowData {
  if (data.latest && data.latest.demo !== snap.demo) return EMPTY_ORDER_FLOW;
  const first = snap.columns[0]?.t ?? Infinity;
  const { since_trade } = cursors(data);
  return {
    latest: snap,
    columns: [...data.columns.filter((c) => c.t < first), ...snap.columns].slice(-MAX_COLUMNS),
    trades: [...data.trades, ...snap.trades.filter((tr) => tr.seq > since_trade)].slice(-MAX_TRADES),
  };
}

/** The columns of the last *seconds*, and the time span the x axis covers. */
export function visibleWindow(columns: OrderFlowColumn[], seconds: number) {
  const end = (columns.at(-1)?.t ?? 0) + 1;
  const start = end - seconds;
  return { start, end, columns: columns.filter((c) => c.t >= start) };
}

export function scale(value: number, from: number, to: number, outFrom: number, outTo: number): number {
  return to === from ? (outFrom + outTo) / 2 : outFrom + ((value - from) / (to - from)) * (outTo - outFrom);
}

export function colorStrength(size: number, max: number, gamma: number, intensity: number): number {
  if (!(size > 0) || !(max > 0)) return 0;
  return Math.min(1, Math.min(1, size / max) ** gamma * intensity);
}

export function bubbleRadius(size: number, max: number, minPx = 2, maxPx = 14): number {
  if (!(size > 0) || !(max > 0)) return minPx;
  return minPx + (maxPx - minPx) * Math.sqrt(Math.min(1, size / max));
}

/** Price range of the last prices and the book, padded by 5% and at least two ticks. */
export function fitPriceRange(columns: OrderFlowColumn[], tick: number): [number, number] | null {
  let lo = Infinity;
  let hi = -Infinity;
  const take = (v: number | null) => {
    if (v === null) return;
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  };
  for (const c of columns) {
    take(c.last);
    take(c.best_bid);
    take(c.best_ask);
    for (const [p] of c.bids) take(p);
    for (const [p] of c.asks) take(p);
  }
  if (lo === Infinity) return null;
  const pad = Math.max((hi - lo) * 0.05, tick * 2);
  return [lo - pad, hi + pad];
}
