import type { Bar } from "openalgo-charts";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { StreamClient } from "@/lib/stream";
import { createFeed, historyWindow } from "../feed";

const DAY = 86_400;
/** Thursday 2026-12-24, 10:00 IST. */
const TEN = Date.UTC(2026, 11, 24, 4, 30) / 1000;
const STOCK = { symbol: "RELIANCE", exchange: "NSE", interval: "5m" };

class FakeWS {
  static OPEN = 1;
  static made: FakeWS[] = [];
  readyState = 0;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor() {
    FakeWS.made.push(this);
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {}
}

const bar = (time: number, close = 100): Bar => ({ time, open: 100, high: 110, low: 90, close, volume: 5 });
const wire = (bars: Bar[]) =>
  bars.map((b) => ({ t: b.time * 1000, o: b.open, h: b.high, l: b.low, c: b.close, v: b.volume }));

const requests: URL[] = [];
let answers: Bar[][];
const onFirstLoad = vi.fn();

beforeEach(() => {
  vi.useFakeTimers({ now: TEN * 1000 });
  FakeWS.made = [];
  requests.length = 0;
  answers = [];
  onFirstLoad.mockReset();
  vi.stubGlobal("WebSocket", FakeWS);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
    requests.push(new URL(String(input), "http://x"));
    return new Response(JSON.stringify({ source: "datalake", bars: wire(answers.shift() ?? []) }), {
      headers: { "Content-Type": "application/json" },
    });
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function feed() {
  return createFeed({ client: new StreamClient(() => "ws://x/stream"), onFirstLoad });
}
const socket = () => FakeWS.made[0];
function open() {
  socket().readyState = 1;
  socket().onopen?.();
}
let seq = 0;
const receive = (type: string, payload: Record<string, unknown> = {}) =>
  socket().onmessage?.({ data: JSON.stringify({ v: 1, stream: "s1", seq: ++seq, type, payload: { type, stream: "s1", ...payload } }) });
const live = (over: Record<string, unknown> = {}) =>
  receive("bar", { instrument: "NSE:RELIANCE", ...STOCK, ...bar(TEN, 101), closed: false, provisional: false, ...over });
const frames = (type: string) => socket().sent.filter((frame) => frame.type === type);
const windowOf = (url: URL) => ({
  from: Number(url.searchParams.get("from")) / 1000,
  to: Number(url.searchParams.get("to")) / 1000,
});

it("asks for enough calendar days", async () => {
  expect(historyWindow("5m", TEN, 375)).toEqual({ from: TEN - 12 * DAY, to: TEN - 1 });
  // One trading day a bar.
  expect(historyWindow("1d", TEN, 10)).toEqual({ from: TEN - 19 * DAY, to: TEN - 1 });

  // The library's first request counts clock time: 500 five-minute bars are 42 hours of it, but 7 trading days.
  answers = [[bar(TEN - 300)]];
  await feed().getBars({ ...STOCK, from: TEN - 500 * 300, to: TEN });
  expect(windowOf(requests[0])).toEqual({ from: TEN + 1 - 15 * DAY, to: TEN });
  expect(requests[0].searchParams.get("timeframe")).toBe("5m");
});

it("pages back past a holiday gap", async () => {
  const page = feed().getBarsPage!;
  const request = { ...STOCK, before: TEN, countBack: 375 };
  const from = TEN - 12 * DAY;
  expect(await page(request)).toEqual({ bars: [], hasMore: true, nextBefore: from });
  answers = [[bar(from - 600)]];
  expect(await page({ ...request, before: from })).toMatchObject({ hasMore: true, nextBefore: from - 600 });
  expect(await page(request)).toMatchObject({ hasMore: true });
  expect(await page(request)).toMatchObject({ bars: [], hasMore: false });
});

it("counts empty pages for each stock and interval on its own", async () => {
  const page = feed().getBarsPage!;
  const request = { ...STOCK, before: TEN, countBack: 375 };
  expect(await page(request)).toMatchObject({ hasMore: true });
  expect(await page({ ...request, symbol: "TCS" })).toMatchObject({ hasMore: true });
  expect(await page({ ...request, symbol: "TCS", interval: "15m" })).toMatchObject({ hasMore: true });
  expect(await page({ ...request, symbol: "TCS", interval: "15m" })).toMatchObject({ hasMore: false });
});

it("never returns bars at or after `before`, or a repeated time", async () => {
  answers = [[bar(TEN - 600), bar(TEN - 300, 101), bar(TEN - 300, 102), bar(TEN), bar(TEN + 300)]];
  const { bars } = await feed().getBarsPage!({ ...STOCK, before: TEN, countBack: 10 });
  expect(bars.map((b) => b.time)).toEqual([TEN - 600, TEN - 300]);
});

it("tells the page once about the first bars of each stock and interval", async () => {
  const f = feed();
  answers = [[], [bar(1)], [bar(2)], [bar(3)], [bar(4)]];
  await f.getBars(STOCK); // nothing yet: a retry is still the first load
  await f.getBars(STOCK);
  await f.getBars(STOCK);
  await f.getBars({ ...STOCK, interval: "15m" });
  await f.getBars(STOCK);
  expect(onFirstLoad.mock.calls).toEqual([
    ["NSE:RELIANCE", "5m", []],
    ["NSE:RELIANCE", "5m", [bar(1)]],
    ["NSE:RELIANCE", "15m", [bar(3)]],
    ["NSE:RELIANCE", "5m", [bar(4)]],
  ]);
});

it("seeds the forming bar from the last history bar", () => {
  const f = feed();
  f.subscribeBars!(STOCK, vi.fn(), { seedFrom: bar(TEN - 60) });
  f.subscribeBars!({ ...STOCK, symbol: "TCS" }, vi.fn(), { seedFrom: bar(TEN - 300) });
  open();
  expect(frames("subscribe_bars").flatMap((frame) => frame.bars)).toEqual([
    { instrument: "NSE:RELIANCE", interval: "5m", seed: { currentBucket: bar(TEN - 60) } },
    { instrument: "NSE:TCS", interval: "5m", seed: { lastClosed: bar(TEN - 300) } },
  ]);

  // A new server stream gets the newest bar, not the one the chart started with.
  live({ volume: 9 });
  receive("stream_opened", { resumed: false });
  expect(frames("subscribe_bars").at(-1)!.bars).toContainEqual({
    instrument: "NSE:RELIANCE",
    interval: "5m",
    seed: { currentBucket: { ...bar(TEN, 101), volume: 9 } },
  });
});

it("does not send a bar that started partway back as a whole one, unless it has closed", () => {
  feed().subscribeBars!(STOCK, vi.fn(), { seedFrom: bar(TEN - 300) });
  open();
  live({ provisional: true });
  receive("stream_opened", { resumed: false });
  const seeds = () => frames("subscribe_bars").at(-1)!.bars as { seed?: unknown }[];
  expect(seeds()).toEqual([{ instrument: "NSE:RELIANCE", interval: "5m" }]);

  live({ provisional: true, closed: true });
  receive("stream_opened", { resumed: false });
  expect(seeds()[0]!.seed).toEqual({ lastClosed: bar(TEN, 101) });
});

it("ignores bar frames for another stock or interval", () => {
  const onBar = vi.fn();
  feed().subscribeBars!(STOCK, onBar);
  open();
  live({ instrument: "NSE:TCS" });
  live({ interval: "1m" });
  expect(onBar).not.toHaveBeenCalled();
  live();
  expect(onBar).toHaveBeenCalledTimes(1);
});

it("passes provisional through to onBar", () => {
  const onBar = vi.fn();
  feed().subscribeBars!(STOCK, onBar);
  open();
  live({ provisional: true });
  live();
  expect(onBar.mock.calls).toEqual([
    [bar(TEN, 101), { provisional: true }],
    [bar(TEN, 101), { provisional: false }],
  ]);
});

it("calls onResync after stream_opened resumed:false and after resync_required", () => {
  const onResync = vi.fn();
  feed().subscribeBars!(STOCK, vi.fn(), { onResync });
  open();
  receive("stream_opened", { resumed: true });
  expect(onResync).not.toHaveBeenCalled();
  receive("stream_opened", { resumed: false });
  expect(onResync).toHaveBeenCalledTimes(1);
  receive("resync_required");
  expect(onResync).toHaveBeenCalledTimes(2);
});

it("unsubscribes when the library lets go", () => {
  const onBar = vi.fn();
  const stop = feed().subscribeBars!(STOCK, onBar);
  open();
  stop();
  live();
  expect(onBar).not.toHaveBeenCalled();
  expect(frames("unsubscribe_bars").flatMap((frame) => frame.bars)).toEqual([
    { instrument: "NSE:RELIANCE", interval: "5m" },
  ]);
});

it("asks for M&M as NSE:M%26M and subscribes to it as NSE:M&M", async () => {
  const f = feed();
  const stock = { ...STOCK, symbol: "M&M" };
  await f.getBars(stock);
  f.subscribeBars!(stock, vi.fn());
  open();
  expect(requests[0].pathname).toBe("/api/market/history/NSE:M%26M");
  expect(frames("subscribe_bars")[0].bars).toMatchObject([{ instrument: "NSE:M&M" }]);
});
