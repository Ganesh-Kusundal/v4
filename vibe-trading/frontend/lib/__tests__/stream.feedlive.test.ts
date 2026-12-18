import { afterEach, describe, expect, it, vi } from "vitest";
import { StreamClient } from "../stream";

class FakeSocket {
  static OPEN = 1;
  static last: FakeSocket;
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeSocket.last = this;
  }
  send() {}
  close() {}
}

afterEach(() => vi.unstubAllGlobals());

describe("StreamClient feed status", () => {
  it("reports delayed, not live, when the server has no tick feed", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("window", {});
    const client = new StreamClient(() => "ws://x/stream");
    const seen: string[] = [];
    client.onStatus((s) => seen.push(s));
    client.on(() => {});
    FakeSocket.last.onopen?.();
    expect(client.status).toBe("live");
    FakeSocket.last.onmessage?.({
      data: JSON.stringify({ type: "subscribed", instruments: ["NSE:X"], feed: { live: false } }),
    });
    expect(client.status).toBe("delayed");
    expect(seen).toEqual(["connecting", "live", "delayed"]);
  });
});
