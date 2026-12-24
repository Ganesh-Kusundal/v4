import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { StreamClient } from "../stream";

class FakeWS {
  static OPEN = 1;
  static made: FakeWS[] = [];
  readyState = 0;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeWS.made.push(this);
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {}
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  drop() {
    this.readyState = 3;
    this.onclose?.();
  }
  receive(frame: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

const subscribed = (ws: FakeWS) =>
  ws.sent.filter((m) => m.type === "subscribe").flatMap((m) => m.instruments as string[]);

beforeEach(() => {
  FakeWS.made = [];
  vi.stubGlobal("WebSocket", FakeWS);
  vi.stubGlobal("window", {});
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function client(): StreamClient {
  const c = new StreamClient(() => "ws://x/stream");
  c.on(() => {});
  return c;
}

it("sends a subscription made before the socket opened", () => {
  const c = client();
  c.subscribe(["IDX:NIFTY"]);
  c.subscribeOrders();
  expect(FakeWS.made[0].sent).toEqual([]);
  FakeWS.made[0].open();
  expect(subscribed(FakeWS.made[0])).toEqual(["IDX:NIFTY"]);
  expect(FakeWS.made[0].sent.some((m) => m.type === "subscribe_orders")).toBe(true);
});

it("subscribes again only when the server no longer knows the stream", () => {
  const c = client();
  FakeWS.made[0].open();
  c.subscribe(["IDX:NIFTY"]);
  FakeWS.made[0].receive({ v: 1, stream: "s1", seq: 1, type: "subscribed", payload: { type: "subscribed" } });

  FakeWS.made[0].drop();
  vi.advanceTimersByTime(1000);
  const resumed = FakeWS.made[1];
  expect(resumed.url).toContain("stream=s1");
  resumed.open();
  resumed.receive({ type: "stream_opened", stream: "s1", payload: { type: "stream_opened", stream: "s1", resumed: true } });
  expect(subscribed(resumed)).toEqual([]); // the server kept them

  resumed.drop();
  vi.advanceTimersByTime(1000);
  const fresh = FakeWS.made[2];
  fresh.open();
  fresh.receive({ type: "stream_opened", stream: "s1", payload: { type: "stream_opened", stream: "s1", resumed: false } });
  expect(subscribed(fresh)).toEqual(["IDX:NIFTY"]);
});

it("keeps a symbol until its last holder lets go", () => {
  const c = client();
  const ws = FakeWS.made[0];
  ws.open();
  c.subscribe(["NSE:RELIANCE"]); // the page
  c.subscribe(["NSE:RELIANCE"]); // its side panel
  expect(subscribed(ws)).toEqual(["NSE:RELIANCE"]);
  c.unsubscribe(["NSE:RELIANCE"]);
  expect(ws.sent.some((m) => m.type === "unsubscribe")).toBe(false);
  c.unsubscribe(["NSE:RELIANCE"]);
  expect(ws.sent.filter((m) => m.type === "unsubscribe")).toHaveLength(1);
});

it("a subscribe during backoff does not open a second socket", () => {
  const c = client();
  FakeWS.made[0].open();
  FakeWS.made[0].drop();
  c.on(() => {}); // a component mounting while the timer waits
  c.subscribe(["IDX:NIFTY"]);
  expect(FakeWS.made.length).toBe(1);
  vi.advanceTimersByTime(1000);
  expect(FakeWS.made.length).toBe(2);
});

it("a replaced socket does not reconnect when it closes", () => {
  client();
  FakeWS.made[0].open();
  FakeWS.made[0].drop();
  vi.advanceTimersByTime(1000);
  FakeWS.made[1].open();
  FakeWS.made[0].drop(); // late second close from the old socket
  vi.advanceTimersByTime(60_000);
  expect(FakeWS.made.length).toBe(2);
});

it("backoff grows until a message arrives", () => {
  client();
  // Drop the newest socket and measure how long the next one takes.
  const delayAfterDrop = () => {
    const before = FakeWS.made.length;
    FakeWS.made[before - 1].drop();
    let ms = 0;
    while (FakeWS.made.length === before && ms < 60_000) {
      vi.advanceTimersByTime(1000);
      ms += 1000;
    }
    return ms;
  };
  const silent = [0, 1, 2].map(() => {
    FakeWS.made[FakeWS.made.length - 1].open();
    return delayAfterDrop();
  });
  expect(silent).toEqual([1000, 2000, 4000]);
  const ws = FakeWS.made[FakeWS.made.length - 1];
  ws.open();
  ws.receive({ type: "heartbeat" });
  expect(delayAfterDrop()).toBe(1000);
});

const barFrames = (ws: FakeWS, type = "subscribe_bars") => ws.sent.filter((m) => m.type === type);
const RELIANCE = { instrument: "NSE:RELIANCE", interval: "5m" };
const seedBar = (close: number) => ({ time: 1_766_000_000, open: 1, high: 3, low: 1, close, volume: 10 });
const opened = (resumed: boolean) => ({
  type: "stream_opened",
  stream: "s1",
  payload: { type: "stream_opened", stream: "s1", resumed },
});
/** Drop the newest socket and open the one that replaces it. */
function reconnect(): FakeWS {
  FakeWS.made[FakeWS.made.length - 1].drop();
  vi.advanceTimersByTime(1000);
  const ws = FakeWS.made[FakeWS.made.length - 1];
  ws.open();
  return ws;
}

it("sends one subscribe_bars when asked before the socket opens", () => {
  const c = client();
  c.subscribeBars([RELIANCE]);
  FakeWS.made[0].open();
  expect(barFrames(FakeWS.made[0])).toEqual([{ type: "subscribe_bars", bars: [RELIANCE] }]);
});

it("keeps a bar stream until its last holder leaves, then sends unsubscribe_bars", () => {
  const c = client();
  const ws = FakeWS.made[0];
  ws.open();
  c.subscribeBars([RELIANCE]);
  c.subscribeBars([RELIANCE]);
  expect(barFrames(ws)).toHaveLength(1);
  c.unsubscribeBars([RELIANCE]);
  expect(barFrames(ws, "unsubscribe_bars")).toEqual([]);
  c.unsubscribeBars([RELIANCE]);
  c.unsubscribeBars([RELIANCE]); // nothing left to release
  expect(barFrames(ws, "unsubscribe_bars")).toEqual([{ type: "unsubscribe_bars", bars: [RELIANCE] }]);
});

it("re-sends bar streams with a fresh seed after stream_opened resumed:false", () => {
  const c = client();
  const ws = FakeWS.made[0];
  ws.open();
  ws.receive(opened(false));
  let close = 2;
  c.subscribeBars([{ ...RELIANCE, seed: () => ({ currentBucket: seedBar(close++) }) }]);
  expect(barFrames(ws)).toEqual([
    { type: "subscribe_bars", bars: [{ ...RELIANCE, seed: { currentBucket: seedBar(2) } }] },
  ]);

  const fresh = reconnect();
  fresh.receive(opened(false));
  expect(barFrames(fresh)).toEqual([
    { type: "subscribe_bars", bars: [{ ...RELIANCE, seed: { currentBucket: seedBar(3) } }] },
  ]);
});

it("does not re-send bar streams after stream_opened resumed:true", () => {
  const c = client();
  FakeWS.made[0].open();
  FakeWS.made[0].receive(opened(false));
  c.subscribeBars([RELIANCE]);
  const resumed = reconnect();
  resumed.receive(opened(true));
  expect(barFrames(resumed)).toEqual([]);
});

it("tells a resumed stream what changed while the socket was down", () => {
  const c = client();
  FakeWS.made[0].open();
  FakeWS.made[0].receive(opened(false));
  c.subscribeBars([RELIANCE]);
  FakeWS.made[0].drop();
  const tcs = { instrument: "NSE:TCS", interval: "5m" };
  c.unsubscribeBars([RELIANCE]);
  c.subscribeBars([tcs]);
  vi.advanceTimersByTime(1000);
  FakeWS.made[1].open();
  FakeWS.made[1].receive(opened(true));
  expect(FakeWS.made[1].sent).toEqual([
    { type: "unsubscribe_bars", bars: [RELIANCE] },
    { type: "subscribe_bars", bars: [tcs] },
  ]);
});

it("ends up subscribed after subscribe, unsubscribe, subscribe before the socket opens", () => {
  const c = client();
  c.subscribeBars([RELIANCE]);
  c.unsubscribeBars([RELIANCE]);
  c.subscribeBars([RELIANCE]);
  FakeWS.made[0].open();
  expect(FakeWS.made[0].sent.map((m) => m.type)).toEqual(["unsubscribe_bars", "subscribe_bars"]);
});

/** A stream the server knows as s1, holding RELIANCE quotes and bars. */
function established(): StreamClient {
  const c = client();
  FakeWS.made[0].open();
  FakeWS.made[0].receive({ type: "subscribed", stream: "s1", payload: { type: "subscribed" } });
  c.subscribe(["NSE:RELIANCE"]);
  c.subscribeBars([RELIANCE]);
  return c;
}
const TCS = { instrument: "NSE:TCS", interval: "5m" };

it("sends each bar stream once when a change made while down meets resumed:false", () => {
  const c = established();
  FakeWS.made[0].drop();
  c.subscribeBars([TCS]);
  vi.advanceTimersByTime(1000);
  const ws = FakeWS.made[1];
  ws.open();
  ws.receive(opened(false));
  expect(barFrames(ws)).toEqual([{ type: "subscribe_bars", bars: [RELIANCE, TCS] }]);
});

it.each([false, true])("sends a bar stream asked for before stream_opened once (resumed:%s)", (answer) => {
  const c = established();
  const ws = reconnect();
  c.subscribeBars([TCS]);
  c.subscribe(["NSE:TCS"]);
  expect(barFrames(ws)).toEqual([]);
  ws.receive(opened(answer));
  expect(barFrames(ws)).toEqual([
    { type: "subscribe_bars", bars: answer ? [TCS] : [RELIANCE, TCS] },
  ]);
  expect(subscribed(ws)).toEqual(answer ? ["NSE:TCS"] : ["NSE:RELIANCE", "NSE:TCS"]);
});

it("tells a resumed stream which quotes changed while the socket was down", () => {
  const c = established();
  FakeWS.made[0].drop();
  c.unsubscribe(["NSE:RELIANCE"]);
  c.subscribe(["NSE:TCS"]);
  vi.advanceTimersByTime(1000);
  const ws = FakeWS.made[1];
  ws.open();
  ws.receive(opened(true));
  expect(ws.sent.filter((m) => m.type === "unsubscribe")).toEqual([
    { type: "unsubscribe", instruments: ["NSE:RELIANCE"] },
  ]);
  expect(subscribed(ws)).toEqual(["NSE:TCS"]);
});
