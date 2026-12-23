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
