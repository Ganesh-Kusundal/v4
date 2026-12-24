import { getIndicator, indicatorDefaults, type Bar, type IndicatorDataStatus } from "openalgo-charts";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type IndicatorCatalogueEntry } from "@/lib/api";
import type { Envelope } from "@/lib/stream";
import { DEFAULT_INDICATORS, registerServerIndicators } from "../indicators";

const listeners = vi.hoisted(() => new Set<(envelope: Envelope) => void>());
vi.mock("@/lib/stream", () => ({
  getStreamClient: () => ({
    on(listener: (envelope: Envelope) => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  }),
}));

const band = (key: string) => ({ key, kind: "line" as const, title: key });
const CATALOGUE: IndicatorCatalogueEntry[] = [
  {
    id: "vwap",
    name: "VWAP (session)",
    category: "Volume",
    placement: "overlay",
    params: [
      { name: "anchor", type: "select", default: "session" },
      { name: "source", type: "source", default: "hlc3" },
      { name: "showBand1", type: "bool", default: true },
      { name: "bandMult1", type: "float", default: 1 },
    ],
    plots: ["value", "vwap", "upper1", "lower1"].map(band),
    levels: [],
  },
  {
    id: "rsi",
    name: "RSI",
    category: "Momentum",
    placement: "pane",
    params: [
      { name: "length", type: "int", default: 14 },
      { name: "source", type: "source", default: "close" },
    ],
    plots: [{ key: "value", kind: "line", title: "RSI" }],
    levels: [{ value: 70 }, { value: 30 }],
  },
];

/** Thursday 2026-12-24, 10:00 IST: the bar that is still forming. */
const TEN = Date.UTC(2026, 11, 24, 4, 30) / 1000;
const BARS: Bar[] = [-3, -2, -1, 0].map((n) => ({ time: TEN + n * 300, open: 1, high: 2, low: 0, close: 1, volume: 1 }));
const points = (values: Record<number, number>) =>
  Object.entries(values).map(([time, value]) => ({ time, value }));

const compute = vi.spyOn(api, "computeIndicator");

beforeEach(() => {
  vi.useFakeTimers({ now: (TEN + 60) * 1000 });
  compute.mockReset();
  listeners.clear();
  registerServerIndicators(CATALOGUE);
  registerServerIndicators(CATALOGUE);
});
afterEach(() => {
  vi.useRealTimers();
});

/** Runs one indicator through the library's own fetch, subscribe and align steps. */
function attach(id: string, over: { stock?: object; bars?: Bar[]; settings?: object } = {}) {
  const dataContext = { symbol: "M&M", exchange: "NSE", interval: "5m", ...over.stock };
  const bars = over.bars ?? BARS;
  const indicator = getIndicator(id);
  const store = {};
  const settings = { ...indicatorDefaults(indicator), ...over.settings };
  const status = vi.fn<(status: IndicatorDataStatus) => void>();
  const recompute = vi.fn();
  let retry: (() => void) | null = null;
  const stop = indicator.attach!({
    dataContext: () => dataContext,
    settings: () => settings,
    bars: () => bars,
    store,
    requestRecompute: recompute,
    setDataStatus: status,
    setDataRetry: (next) => (retry = next),
  }) as () => void;
  return { values: () => indicator.calc(bars, settings, store), status, recompute, retry: () => retry!(), stop };
}
const barFrame = (over: Record<string, unknown> = {}) => {
  const payload = { instrument: "NSE:M&M", interval: "5m", ...BARS[2], closed: true, ...over };
  listeners.forEach((listener) => listener({ v: 1, stream: "s", seq: 1, type: "bar", payload } as unknown as Envelope));
};
const settled = () => vi.advanceTimersByTimeAsync(15_000);

it("maps overlay to onchart and pane to pane", () => {
  const [vwap, rsi] = DEFAULT_INDICATORS.map((id) => getIndicator(id));
  expect(vwap).toMatchObject({ id: "server:vwap", name: "VWAP (session)", category: "Volume", placement: "onchart" });
  expect(rsi).toMatchObject({ id: "server:rsi", name: "RSI", category: "Momentum", placement: "pane" });
});

it("drops vwap's `value` plot, which repeats `vwap`, and starts VWAP without bands", () => {
  const vwap = getIndicator("server:vwap");
  expect(vwap.plots.map((plot) => plot.key)).toEqual(["vwap", "upper1", "lower1"]);
  expect(new Set(vwap.plots.map((plot) => plot.style?.color)).size).toBe(3);
  expect(indicatorDefaults(vwap).showBand1).toBe(false);
  expect(getIndicator("server:rsi").plots.map((plot) => plot.key)).toEqual(["value"]);
});

it("shows RSI levels at 70 and 30", () => {
  expect(getIndicator("server:rsi").levels!({}).map((level) => level.price)).toEqual([70, 30]);
});

it("starts the request at IST midnight, 300 bars earlier than the first bar, and drops the extra points", async () => {
  compute.mockResolvedValue({
    "rsi.value": points({ [BARS[0].time - 300]: 99, [BARS[0].time]: 40, [BARS[2].time]: 42 }),
  });
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);

  const [body] = compute.mock.calls[0];
  expect(body).toMatchObject({
    exchange: "NSE",
    symbol: "M&M",
    interval: "5m",
    id: "rsi",
    params: { length: 14, source: "close" },
    to: TEN + 299, // the last bar's own minutes are part of the answer
  });
  // 300 five-minute bars are 4 trading days: 11 calendar days before 09:45, then back to midnight.
  expect(body.from).toBe(Date.UTC(2026, 11, 12, 18, 30) / 1000);
  // No value for the second bar: a gap, not the value before it. The forming bar keeps the last one.
  expect(rsi.values().value).toEqual([40, null, 42, 42]);
});

it("sends only the settings the backend can be asked for", async () => {
  compute.mockResolvedValue({});
  attach("server:vwap");
  expect(compute.mock.calls[0][0].params).toEqual({ source: "hlc3", showBand1: false, bandMult1: 1 });
});

it("fetches again when a bar closes, and pushes only new or changed points", async () => {
  const [a, b, c, d] = BARS.map((bar) => bar.time);
  compute.mockResolvedValueOnce({ "rsi.value": points({ [a]: 40, [b]: 41, [c]: 42 }) });
  const rsi = attach("server:rsi");
  await settled();
  expect(compute).toHaveBeenCalledTimes(1);

  barFrame({ closed: false });
  barFrame({ instrument: "NSE:TCS" });
  barFrame({ interval: "1m" });
  await settled();
  expect(compute).toHaveBeenCalledTimes(1);

  rsi.recompute.mockClear();
  compute.mockResolvedValueOnce({ "rsi.value": points({ [a]: 40, [b]: 41, [c]: 43, [d]: 44 }) });
  barFrame({ time: d });
  await settled();
  expect(compute).toHaveBeenCalledTimes(2);
  const [first, second] = compute.mock.calls.map(([body]) => body);
  expect(second).toEqual({ ...first, to: d + 299 });
  expect(rsi.recompute).toHaveBeenCalledTimes(2);
  expect(rsi.values().value).toEqual([40, 41, 43, 44]);

  // One failed update leaves the line as it is, and the next close repairs it.
  compute.mockRejectedValueOnce(new Error("down"));
  barFrame({ time: d });
  await settled();
  expect(rsi.values().value).toEqual([40, 41, 43, 44]);

  barFrame({ time: d });
  rsi.stop();
  await settled();
  expect(compute).toHaveBeenCalledTimes(3);
});

it("reads a bar again that closed just before the chart started following it", async () => {
  vi.setSystemTime((TEN + 3) * 1000);
  const [a, b, c] = BARS.map((bar) => bar.time);
  compute.mockResolvedValueOnce({ "rsi.value": points({ [a]: 40, [b]: 41, [c]: 42 }) });
  compute.mockResolvedValueOnce({ "rsi.value": points({ [a]: 40, [b]: 41, [c]: 45 }) });
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.values().value).toEqual([40, 41, 42, 42]);
  await settled();
  expect(compute).toHaveBeenCalledTimes(2);
  expect(rsi.values().value).toEqual([40, 41, 45, 45]);
});

// A refresh makes the library drop every point and ask again, as a new attach does here.
const [A, B, C, D] = BARS.map(({ time }) => time);
const NEXT: Bar[] = [...BARS, { ...BARS[3], time: D + 300 }];
/** One finished answer for M&M, five minutes, default settings. */
async function answered() {
  compute.mockResolvedValueOnce({ "rsi.value": points({ [A]: 40, [B]: 41, [C]: 42, [D]: 43 }) });
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);
  rsi.stop();
  compute.mockClear();
  compute.mockReturnValue(new Promise(() => {}));
}

it("keeps the values on screen when the chart loads again after a close, and still updates them", async () => {
  await answered();
  vi.setSystemTime((D + 302) * 1000);
  const rsi = attach("server:rsi", { bars: NEXT });
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.values().value).toEqual([40, 41, 42, 43, 43]);
  expect(compute).not.toHaveBeenCalled();

  compute.mockResolvedValue({ "rsi.value": points({ [A]: 40, [B]: 41, [C]: 42, [D]: 44, [D + 300]: 45 }) });
  await vi.advanceTimersByTimeAsync(13_000);
  expect(compute).toHaveBeenCalledOnce();
  expect(rsi.values().value).toEqual([40, 41, 42, 44, 45]);
});

it("waits for the backend to store the last minute when the next bar has not opened yet", async () => {
  await answered();
  vi.setSystemTime((D + 302) * 1000);
  attach("server:rsi");
  await vi.advanceTimersByTimeAsync(12_000);
  expect(compute).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1_000);
  expect(compute).toHaveBeenCalledOnce();
});

it("updates kept values at once when no bar has just closed", async () => {
  await answered();
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.values().value).toEqual([40, 41, 42, 43]);
  expect(compute).toHaveBeenCalledOnce();
});

it("never shows kept values for another stock, interval or setting, and fetches older pages and long gaps", async () => {
  await answered();
  const older = [{ ...BARS[0], time: A - 300 }, ...BARS];
  const later = [...NEXT, { ...BARS[3], time: D + 600 }, { ...BARS[3], time: D + 900 }];
  for (const over of [
    { stock: { symbol: "TCS" } },
    { stock: { interval: "15m" } },
    { settings: { length: 9 } },
    { bars: older },
    { bars: later },
  ]) {
    compute.mockClear();
    const rsi = attach("server:rsi", over);
    await vi.advanceTimersByTimeAsync(0);
    expect(rsi.values().value).toEqual((over.bars ?? BARS).map(() => null));
    expect(compute).toHaveBeenCalledOnce();
    rsi.stop();
  }
});

it("keeps the values of the last few stocks only", async () => {
  await answered();
  compute.mockResolvedValue({ "rsi.value": points({ [A]: 1 }) });
  for (let n = 0; n < 8; n++) {
    attach("server:rsi", { stock: { symbol: `S${n}` } }).stop();
    await vi.advanceTimersByTimeAsync(0);
  }
  compute.mockReturnValue(new Promise(() => {}));
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.values().value).toEqual([null, null, null, null]);
});

it("rejects when the backend rejects, so the chart can offer a retry", async () => {
  const error = new Error("down");
  compute.mockRejectedValueOnce(error);
  const rsi = attach("server:rsi");
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.status).toHaveBeenLastCalledWith({ state: "error", error });

  compute.mockResolvedValueOnce({ "rsi.value": points({ [BARS[0].time]: 40 }) });
  rsi.retry();
  await vi.advanceTimersByTimeAsync(0);
  expect(rsi.status).toHaveBeenLastCalledWith({ state: "ready" });
});
