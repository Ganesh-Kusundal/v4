import {
  bubbleRadius, colorStrength, cursors, EMPTY_ORDER_FLOW, fitPriceRange, MAX_TRADES, mergeSnapshot, scale, visibleWindow,
  type OrderFlowColumn, type OrderFlowSnapshot,
} from "../orderflow";

const col = (t: number, extra: Partial<OrderFlowColumn> = {}): OrderFlowColumn =>
  ({ t, last: 100, best_bid: 99, best_ask: 101, vwap: 100, cvd: 0, vol: 0, bids: [], asks: [], ...extra });
const trade = (seq: number) => ({ seq, t: seq, price: 100, size: 1, side: "buy" as const });
const snap = (extra: Partial<OrderFlowSnapshot>) => ({ demo: false, columns: [], trades: [], ...extra }) as OrderFlowSnapshot;

it("replaces the forming second, appends new trades and moves the cursors", () => {
  const first = mergeSnapshot(EMPTY_ORDER_FLOW, snap({ columns: [col(1), col(2)], trades: [trade(1)] }));
  const next = mergeSnapshot(first, snap({ columns: [col(2, { cvd: 7 }), col(3)], trades: [trade(1), trade(2)] }));
  expect(next.columns.map((c) => [c.t, c.cvd])).toEqual([[1, 0], [2, 7], [3, 0]]);
  expect(next.trades.map((t) => t.seq)).toEqual([1, 2]);
  expect(cursors(next)).toEqual({ since_t: 3, since_trade: 2 });
});

it("caps the trades and drops everything on a live/demo switch", () => {
  const many = Array.from({ length: MAX_TRADES + 5 }, (_, i) => trade(i + 1));
  const full = mergeSnapshot(EMPTY_ORDER_FLOW, snap({ trades: many }));
  expect(full.trades).toHaveLength(MAX_TRADES);
  expect(full.trades[0].seq).toBe(6);
  expect(mergeSnapshot(full, snap({ demo: true }))).toBe(EMPTY_ORDER_FLOW);
});

it("shows only the chosen window", () => {
  const w = visibleWindow([col(10), col(11), col(12)], 2);
  expect([w.start, w.end, w.columns.map((c) => c.t)]).toEqual([11, 13, [11, 12]]);
});

it("scales pixels, colour strength and bubble radius within bounds", () => {
  expect(scale(5, 0, 10, 100, 0)).toBe(50);
  expect(scale(5, 5, 5, 0, 10)).toBe(5);
  expect(colorStrength(25, 100, 0.5, 1)).toBe(0.5);
  expect(colorStrength(100, 100, 0.5, 3)).toBe(1);
  expect(colorStrength(0, 100, 0.5, 1)).toBe(0);
  expect(bubbleRadius(25, 100, 2, 14)).toBe(8);
  expect(bubbleRadius(500, 100, 2, 14)).toBe(14);
  expect(bubbleRadius(0, 0, 2, 14)).toBe(2);
});

it("fits the price range to prices and book, with padding", () => {
  expect(fitPriceRange([], 0.05)).toBeNull();
  expect(fitPriceRange([col(1, { last: null, best_bid: null, best_ask: null })], 0.05)).toBeNull();
  expect(fitPriceRange([col(1, { bids: [[90, 1]], asks: [[110, 1]] })], 0.05)).toEqual([89, 111]);
});
