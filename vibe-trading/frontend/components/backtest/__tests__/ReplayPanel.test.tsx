import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PriceBar, RunData } from "@/lib/api";
import type { TradeLevel } from "@/components/charts/CandlestickChart";
import { formatIstTime, formatMetricVal } from "@/lib/formatters";

// The real CandlestickChart over a mocked lightweight-charts, so "created once" is the chart's own count.
const h = vi.hoisted(() => ({
  charts: 0,
  series: [] as { setData: ReturnType<typeof vi.fn>; update: ReturnType<typeof vi.fn> }[],
  markers: [] as unknown[][],
}));
vi.mock("lightweight-charts", () => {
  const mkSeries = () => {
    const s = { setData: vi.fn(), update: vi.fn(), priceScale: () => ({ applyOptions: vi.fn() }), createPriceLine: vi.fn() };
    h.series.push(s);
    return s;
  };
  return {
    CandlestickSeries: "c", HistogramSeries: "h", LineSeries: "l",
    ColorType: { Solid: "solid" }, CrosshairMode: { Normal: 0 }, TickMarkType: {},
    createSeriesMarkers: (_s: unknown, initial: unknown[] = []) => {
      h.markers.push(initial);
      return { setMarkers: (m: unknown[]) => h.markers.push(m) };
    },
    createChart: () => {
      h.charts += 1;
      return {
        addSeries: mkSeries, remove: vi.fn(), panes: () => [], subscribeCrosshairMove: vi.fn(), unsubscribeCrosshairMove: vi.fn(),
        timeScale: () => ({ fitContent: vi.fn(), setVisibleLogicalRange: vi.fn() }),
      };
    },
  };
});

const apiMock = vi.hoisted(() => ({ getChartHistory: vi.fn() }));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

// The real stream client over a fake socket: what the panel sends is what would reach the server.
class FakeWS {
  static OPEN = 1;
  static made: FakeWS[] = [];
  readyState = 1;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeWS.made.push(this);
    queueMicrotask(() => this.onopen?.());
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {}
}
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("@/lib/stream", async () => {
  const actual = await vi.importActual<typeof import("@/lib/stream")>("@/lib/stream");
  return { ...actual, getStreamClient: () => holder.client };
});

import { StreamClient } from "@/lib/stream";
import { ReplayPanel } from "../ReplayPanel";

const T0 = 1790135100; // 23 Sep 2026 09:15 IST
const DAY2 = T0 + 86400; // 24 Sep 2026 09:15 IST
const bar = (t: number, close = 100): PriceBar => ({ time: String(t), open: 100, high: 101, low: 99, close, volume: 10 });
const BARS = [...[0, 1, 2, 3, 4, 5].map((i) => bar(T0 + i * 300, 100 + i)), bar(DAY2), bar(DAY2 + 300)];

const trips = [
  { instrument: "NSE:RELIANCE", entry_time: T0 + 300, exit_time: T0 + 900, side: "LONG" as const, qty: 10, entry_price: 101, exit_price: 113, gross_pnl: 120, return_pct: 1.2, holding_minutes: 10, exit_reason: "target" },
  { instrument: "NSE:RELIANCE", entry_time: T0 + 1200, exit_time: T0 + 1500, side: "LONG" as const, qty: 10, entry_price: 104, exit_price: 99, gross_pnl: -50, return_pct: -0.5, holding_minutes: 5, exit_reason: "stop" },
];
const RUN: RunData = {
  run_id: "run-1",
  status: "completed",
  round_trips: trips,
  trade_markers: [
    { time: String(T0 + 300), side: "BUY", price: 101, stop: 98, target: 113 },
    { time: String(T0 + 900), side: "SELL", price: 113, stop: 98, target: 113 },
    { time: String(T0 + 1200), side: "BUY", price: 104, stop: 99, target: 110 },
    { time: String(T0 + 1500), side: "SELL", price: 99, stop: 99, target: 110 },
  ],
};
const LEVELS: TradeLevel[] = [
  { time: T0 + 300, stop: 98, target: 113, until: T0 + 900 },
  { time: T0 + 1200, stop: 99, target: 110, until: T0 + 1500 },
];

function Harness(props: { interval?: string; bars?: PriceBar[]; run?: RunData; day?: string | null }) {
  const [selectedDay, setSelectedDay] = useState<string | null>(props.day ?? null);
  return (
    <ReplayPanel
      run={props.run ?? RUN}
      bars={props.bars ?? BARS}
      indicatorSeries={{}}
      selectedDay={selectedDay}
      onSelectDay={setSelectedDay}
      instrument="NSE:RELIANCE"
      interval={props.interval ?? "5m"}
      levels={LEVELS}
    />
  );
}

let client: StreamClient;
const ws = () => FakeWS.made[FakeWS.made.length - 1];
const sent = () => FakeWS.made.flatMap((w) => w.sent);
const lastSent = () => sent()[sent().length - 1];
const frame = (payload: Record<string, unknown>) => act(() => { ws().onmessage?.({ data: JSON.stringify(payload) }); });
// The server's answer to a start: it echoes the instrument, interval, first bar and speed.
const started = (run_id: string, start_time = T0, speed = 10) =>
  frame({ type: "replay-started", run_id, instrument: "NSE:RELIANCE", interval: "5m", start_time, total_bars: 6, simulated: true, wall_seconds_per_bar: 1 / speed });
// A replay bar as the server sends it; by default it closes where the drawn bar does.
const closeOf = (time: number) => Number(BARS.find((b) => Number(b.time) === time)?.close ?? 100);
const barFrame = (run_id: string, time: number, close = closeOf(time)) =>
  frame({ type: "bar", run_id, instrument: "NSE:RELIANCE", interval: "5m", time, open: 100, high: 101, low: 99, close, volume: 10, closed: true, source: "sim" });
// Level line series: the chart draws each one with setData from its entry bar.
const levelSeries = (value: number) => h.series.filter((s) => s.setData.mock.calls.some(([pts]) => pts?.[0]?.value === value && pts[0].time === T0 + 300));
const settle = () => new Promise((r) => setTimeout(r, 400));

async function mount(props: Parameters<typeof Harness>[0] = {}) {
  const view = render(<Harness {...props} />);
  await act(async () => {}); // socket open
  return view;
}

const scrubber = () => screen.getByRole("slider", { name: /Bar position/ });

beforeEach(() => {
  FakeWS.made = [];
  vi.stubGlobal("WebSocket", FakeWS);
  client = new StreamClient(() => "ws://test/api/stream");
  holder.client = client;
  h.charts = 0;
  h.series.length = 0;
  h.markers.length = 0;
  apiMock.getChartHistory.mockReset();
});

afterEach(() => {
  // The panel never trades: everything it sent over the socket is a replay command.
  expect(sent().every((m) => typeof m.type === "string" && m.type.startsWith("replay-"))).toBe(true);
  client.dispose();
  vi.unstubAllGlobals();
});

describe("ReplayPanel", () => {
  it("offers only the run's trading days", async () => {
    await mount();
    const options = within(screen.getByLabelText("Day")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["2026-09-23", "2026-09-24"]);
  });

  it("Play starts the replay at the day's 09:15 on the run interval and current speed", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(sent()).toEqual([{ type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: T0, speed: 10 }]);
  });

  it("three bar frames show three bars, only the fills at or before the third, on one chart", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0);
    await barFrame("r1", T0 + 300);
    await barFrame("r1", T0 + 600);
    expect(scrubber()).toHaveValue("3");
    expect(h.charts).toBe(1);
    const candle = h.series[0];
    expect(candle.setData).toHaveBeenCalledTimes(1);
    expect(candle.update.mock.calls.map(([b]) => b.time)).toEqual([T0 + 300, T0 + 600]);
    // markers: only the 09:20 BUY; levels: only its bracket (a stop line and a target line)
    expect(h.markers[h.markers.length - 1]).toEqual([expect.objectContaining({ time: T0 + 300 })]);
    const events = screen.getByRole("table", { name: "Replay events" });
    expect(within(events).getAllByRole("row")).toHaveLength(2); // header + the entry
    expect(within(events).getByText("101")).toBeInTheDocument();
    expect(within(events).getByText("Entry long")).toBeInTheDocument();
    // levels: the BUY's stop and target lines start at its bar and took the third bar in place
    for (const value of [98, 113]) {
      const [line] = levelSeries(value);
      expect(line.setData).toHaveBeenCalledWith([{ time: T0 + 300, value }]);
      expect(line.update).toHaveBeenCalledWith({ time: T0 + 600, value });
    }
    expect(levelSeries(99)).toEqual([]);
  });

  it("a level stops at its trip's exit while the replay plays on", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    for (let i = 0; i < 5; i++) await barFrame("r1", T0 + i * 300);
    const [stop] = levelSeries(98);
    expect(stop.update.mock.calls.map(([p]) => p.time)).toEqual([T0 + 600, T0 + 900]); // until = T0 + 900
    expect(h.charts).toBe(1);
  });

  it("a scrub backwards rebuilds the chart once, with the bars up to the new position", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    for (let i = 0; i < 4; i++) await barFrame("r1", T0 + i * 300);
    expect(h.charts).toBe(1);
    fireEvent.change(scrubber(), { target: { value: "2" } });
    expect(h.charts).toBe(2);
    const candles = h.series.filter((s) => s.setData.mock.calls.some(([d]) => d?.[0]?.open !== undefined));
    expect(candles[candles.length - 1].setData).toHaveBeenLastCalledWith([
      expect.objectContaining({ time: T0 }), expect.objectContaining({ time: T0 + 300 }),
    ]);
  });

  it("the arrays handed to the chart only grow, so later frames update it in place", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    for (let i = 0; i < 5; i++) await barFrame("r1", T0 + i * 300); // through the second entry
    expect(h.charts).toBe(1);
  });

  it("the day's running P&L is the sum of the server's round trips closed so far", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    for (let i = 0; i < 4; i++) await barFrame("r1", T0 + i * 300);
    expect(screen.getByTestId("replay-day-pnl")).toHaveTextContent(formatMetricVal("net_profit", 120));
    await barFrame("r1", T0 + 1200);
    expect(screen.getByTestId("replay-day-pnl")).toHaveTextContent(formatMetricVal("net_profit", 120));
    await barFrame("r1", T0 + 1500);
    expect(screen.getByTestId("replay-day-pnl")).toHaveTextContent(formatMetricVal("net_profit", 70));
    expect(screen.getByText("P&L is net of fees")).toBeInTheDocument();
  });

  it("renders net_pnl instead of gross_pnl when fees flip a trip negative", async () => {
    const feeFlippedRun: RunData = {
      ...RUN,
      round_trips: [
        {
          instrument: "NSE:RELIANCE", entry_time: T0 + 300, exit_time: T0 + 900, side: "LONG",
          qty: 10, entry_price: 100, exit_price: 102, gross_pnl: 20, costs: 30, net_pnl: -10,
          return_pct: -1, holding_minutes: 10, exit_reason: "target",
        },
      ],
    };
    await mount({ run: feeFlippedRun });
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    for (let i = 0; i < 4; i++) await barFrame("r1", T0 + i * 300);
    expect(screen.getByTestId("replay-day-pnl")).toHaveTextContent("-₹10.00");
    expect(screen.getByTestId("replay-day-pnl")).not.toHaveTextContent("₹20.00");
    const events = screen.getByRole("table", { name: "Replay events" });
    expect(within(events).getByText("-₹10.00")).toBeInTheDocument();
    expect(within(events).queryByText("₹20.00")).not.toBeInTheDocument();
  });

  it("stops the server replay once the day's last bar has arrived", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0 + 1500);
    expect(lastSent()).toEqual({ type: "replay-stop" });
    await barFrame("r1", DAY2); // the next day's bars, already on the wire, do not land
    expect(scrubber()).toHaveValue("6");
  });

  it("a replay bar that is not one of the day's bars stops the replay with an error naming it", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", DAY2); // e.g. the lake had nothing that day and the server played the next one
    expect(lastSent()).toEqual({ type: "replay-stop" });
    expect(screen.getByRole("alert")).toHaveTextContent(formatIstTime(DAY2));
    expect(screen.getByRole("alert")).toHaveTextContent("not one of this day's bars");
    expect(scrubber()).toHaveValue("0");
    expect(screen.queryByText("End of day reached.")).not.toBeInTheDocument();
  });

  it("a replay bar whose close differs from the drawn bar stops the replay and says so", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0);
    await barFrame("r1", T0 + 300, 250);
    expect(lastSent()).toEqual({ type: "replay-stop" });
    expect(screen.getByRole("alert")).toHaveTextContent("closed at 250, but the chart's bar closed at 101");
    expect(scrubber()).toHaveValue("1");
  });

  it("ignores frames from any other replay run", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await barFrame("old", T0); // before our run is named
    started("r1");
    await barFrame("old", T0 + 300);
    expect(scrubber()).toHaveValue("0");
    await barFrame("r1", T0);
    expect(scrubber()).toHaveValue("1");
  });

  it("a day change stops the replay, then starts the new day, and the old run's late frames are dropped", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0);
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2026-09-24" } });
    expect(sent().slice(1)).toEqual([
      { type: "replay-stop" },
      { type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: DAY2, speed: 10 },
    ]);
    await barFrame("r1", T0 + 300); // late frame of the stopped run
    await started("r2", DAY2);
    await barFrame("r1", DAY2);
    expect(scrubber()).toHaveValue("0");
    await barFrame("r2", DAY2);
    expect(scrubber()).toHaveValue("1");
  });

  it("a day change while live pairs the new day's first bar, not one of the old day's", async () => {
    // The new day's first bar is 09:20, so the server's answer echoes 09:20, not the 09:15 that was asked for.
    await mount({ bars: [...BARS.slice(0, 6), bar(DAY2 + 300), bar(DAY2 + 600)] });
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0);
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2026-09-24" } });
    await started("r2", DAY2 + 300);
    await barFrame("r2", DAY2 + 300);
    expect(scrubber()).toHaveValue("1");
  });

  it("pause, resume, step, speed and scrub send the right replay messages", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(lastSent()).toEqual({ type: "replay-pause" });
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(lastSent()).toEqual({ type: "replay-resume" });
    fireEvent.change(screen.getByLabelText("Speed"), { target: { value: "5" } });
    expect(lastSent()).toEqual({ type: "replay-speed", speed: 5 });
    fireEvent.click(screen.getByRole("button", { name: "Step" }));
    expect(lastSent()).toEqual({ type: "replay-step" });
    // Scrub to bar 3 while paused: the server run is replaced by one starting at that bar, paused, at 5x.
    const before = sent().length;
    fireEvent.change(scrubber(), { target: { value: "3" } });
    expect(scrubber()).toHaveValue("3");
    await waitFor(() => expect(sent().length).toBe(before + 2));
    expect(sent().slice(before)).toEqual([
      { type: "replay-stop" },
      { type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: T0 + 900, speed: 5, paused: true },
    ]);
  });

  it("a scrub's pending start uses the speed and play state current when it fires", async () => {
    await mount();
    fireEvent.change(scrubber(), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Speed"), { target: { value: "10" } });
    await settle();
    expect(sent()).toEqual([{ type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: T0 + 600, speed: 10, paused: true }]);
  });

  it("Stop right after a scrub cancels the scrub's pending start", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    fireEvent.change(scrubber(), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await settle();
    expect(sent().map((m) => m.type)).toEqual(["replay-start", "replay-stop"]);
  });

  it("a day change right after a scrub starts only the new day", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    fireEvent.change(scrubber(), { target: { value: "3" } });
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2026-09-24" } });
    await settle();
    expect(sent().slice(1)).toEqual([
      { type: "replay-stop" },
      { type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: DAY2, speed: 10 },
    ]);
  });

  it("Step with no replay running starts one paused, then steps", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Step" }));
    expect(sent()).toEqual([
      { type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: T0, speed: 10, paused: true },
      { type: "replay-step" },
    ]);
  });

  it("unmounting stops the replay", async () => {
    const view = await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    view.unmount();
    expect(lastSent()).toEqual({ type: "replay-stop" });
  });

  it("a remounted panel still names its run when the old mount's start is answered late", async () => {
    const first = await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    first.unmount(); // stop sent before the start was answered
    await mount();
    await started("r-old"); // the late answer to the first mount's start
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(lastSent()).toMatchObject({ type: "replay-start", start_time: T0 });
    await started("r2");
    await barFrame("r2", T0);
    expect(scrubber()).toHaveValue("1");
  });

  it("an answer that arrives while no panel is mounted does not shift later answers", async () => {
    const first = await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    first.unmount(); // left the tab before the server answered
    await started("r-old"); // answered with no panel mounted
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await started("r2");
    await barFrame("r2", T0);
    expect(scrubber()).toHaveValue("1");
  });

  it("a start refused with two error frames, then a good start right after, shows the good start's bars", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    // A RuntimeError refusal: the controller's frame, then the route's, both run-less.
    await frame({ type: "replay-error", message: "cannot start replay: guard busy" });
    await frame({ type: "replay-error", message: "guard busy" });
    await started("r2");
    await barFrame("r2", T0);
    expect(scrubber()).toHaveValue("1");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("an answer that echoes another start is not taken as ours", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" })); // 09:15
    fireEvent.change(scrubber(), { target: { value: "3" } }); // replaced by a start at 09:30
    await settle();
    await started("r-0915", T0);
    await barFrame("r-0915", T0);
    expect(scrubber()).toHaveValue("3");
    await started("r-0930", T0 + 900);
    await barFrame("r-0930", T0 + 900);
    expect(scrubber()).toHaveValue("4");
  });

  it("of two identical starts, the later answer takes over from the earlier, stopped one", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await started("r1"); // the first start, which the server then stopped
    await frame({ type: "replay-stopped", run_id: "r1" });
    await started("r2");
    await barFrame("r2", T0);
    expect(scrubber()).toHaveValue("1");
  });

  it("Play while the stream is down says so and sends nothing; after reconnecting Play works", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" })); // answered never: the socket drops
    await act(() => { ws().readyState = 3; ws().onclose?.(); });
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Stream offline");
    expect(sent()).toHaveLength(1);
    await waitFor(() => expect(FakeWS.made).toHaveLength(2), { timeout: 3000 }); // the client reconnects
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(ws().sent).toEqual([{ type: "replay-start", instrument: "NSE:RELIANCE", interval: "5m", start_time: T0, speed: 10 }]);
    await started("r2");
    await barFrame("r2", T0);
    expect(scrubber()).toHaveValue("1");
  });

  it("shows a replay error in plain words", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    await frame({ type: "replay-error", message: "no datalake history for RELIANCE" }); // the answer to our start
    expect(screen.getByRole("alert")).toHaveTextContent("The replay stopped: no datalake history for RELIANCE");
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r2");
    await frame({ type: "replay-error", run_id: "r2", message: "boom" });
    expect(screen.getByRole("alert")).toHaveTextContent("The replay stopped: boom");
  });

  it("says so when the stream connection closes", async () => {
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await act(() => { ws().onclose?.(); });
    expect(screen.getByRole("alert")).toHaveTextContent("The stream connection closed, so the replay stopped.");
  });

  it("a daily run replays the day on 5m bars and draws no daily indicators", async () => {
    apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [0, 1, 2].map((i) => ({ ...bar(T0 + i * 300), time: T0 + i * 300 })) });
    const daily = [bar(T0 - 33300), bar(DAY2 - 33300)]; // 00:00 IST daily stamps
    await mount({ interval: "D", bars: daily });
    await waitFor(() => expect(apiMock.getChartHistory).toHaveBeenCalledWith(
      "NSE:RELIANCE", { interval: "5m", from: T0 - 33300, to: T0 - 33300 + 86399 }, expect.anything(),
    ));
    expect(screen.getByText(/daily indicators are not drawn/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Play" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(sent()[0]).toMatchObject({ type: "replay-start", interval: "5m", start_time: T0 });
  });

  it("a daily run's fills, stamped 00:00 IST, appear only when the day's last 5m bar has closed", async () => {
    apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [0, 1, 2].map((i) => ({ ...bar(T0 + i * 300), time: T0 + i * 300 })) });
    const MID = T0 - 33300;
    const dailyRun: RunData = {
      run_id: "run-d", status: "completed",
      round_trips: [{ ...trips[0], entry_time: MID, exit_time: MID + 86400 }],
      trade_markers: [{ time: String(MID), side: "BUY", price: 101, stop: 98, target: 113 }],
    };
    await mount({ interval: "D", bars: [bar(MID), bar(MID + 86400)], run: dailyRun });
    await waitFor(() => expect(screen.getByRole("button", { name: "Play" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    started("r1");
    await barFrame("r1", T0, 100);
    await barFrame("r1", T0 + 300, 100);
    expect(screen.queryByRole("table", { name: "Replay events" })).not.toBeInTheDocument();
    expect(h.markers[h.markers.length - 1]).toEqual([]);
    await barFrame("r1", T0 + 600, 100);
    expect(within(screen.getByRole("table", { name: "Replay events" })).getByText("Entry long")).toBeInTheDocument();
    expect(h.markers[h.markers.length - 1]).toEqual([expect.objectContaining({ time: T0 + 600 })]);
    expect(screen.getByText(/appear when the day's last bar closes/)).toBeInTheDocument();
  });

  it("says the day has no bars and offers no Play", async () => {
    apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [] });
    await mount({ interval: "D", bars: [bar(T0 - 33300)] });
    expect(await screen.findByText("No bars for this day.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled();
  });
});
