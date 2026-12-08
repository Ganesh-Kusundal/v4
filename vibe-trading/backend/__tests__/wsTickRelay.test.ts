import assert from "node:assert/strict";
import http from "node:http";
import { after, before, test } from "node:test";
import { WebSocket, WebSocketServer } from "ws";
import { attachWsTickRelay, type WsTickRelayHandle } from "../services/wsTickRelay.ts";

let upstreamServer: http.Server;
let upstreamWss: WebSocketServer;
let upstreamClient: WebSocket | null = null;
const upstreamMessages: Array<Record<string, unknown>> = [];

let relayServer: http.Server;
let relayHandle: WsTickRelayHandle;
let relayWsUrl = "";

function waitForMessage(ws: WebSocket, predicate: (msg: Record<string, unknown>) => boolean, timeoutMs = 3000): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      ws.off("message", onMsg);
      reject(new Error("Timed out waiting for WebSocket message"));
    }, timeoutMs);
    const onMsg = (raw: Buffer) => {
      const msg = JSON.parse(String(raw)) as Record<string, unknown>;
      if (predicate(msg)) {
        clearTimeout(timer);
        ws.off("message", onMsg);
        resolve(msg);
      }
    };
    ws.on("message", onMsg);
  });
}

before(async () => {
  upstreamServer = http.createServer();
  upstreamWss = new WebSocketServer({ server: upstreamServer, path: "/v1/stream" });
  upstreamWss.on("connection", (ws) => {
    upstreamClient = ws;
    ws.on("message", (raw) => {
      upstreamMessages.push(JSON.parse(String(raw)) as Record<string, unknown>);
    });
  });
  await new Promise<void>((resolve) => upstreamServer.listen(0, "127.0.0.1", resolve));
  const upPort = (upstreamServer.address() as { port: number }).port;

  relayServer = http.createServer();
  relayHandle = attachWsTickRelay(relayServer, {
    upstreamUrl: `ws://127.0.0.1:${upPort}/v1/stream`,
    idleCloseGraceMs: 50,
  });
  await new Promise<void>((resolve) => relayServer.listen(0, "127.0.0.1", resolve));
  const relayPort = (relayServer.address() as { port: number }).port;
  relayWsUrl = `ws://127.0.0.1:${relayPort}/ws/ticks`;
});

after(() => {
  relayHandle.close();
  relayServer.close();
  upstreamWss.close();
  upstreamServer.close();
});

test("wsTickRelay multiplexes ref-counted subscriptions and fans out quote frames", async () => {
  const c1 = new WebSocket(relayWsUrl);
  const c2 = new WebSocket(relayWsUrl);

  await Promise.all([
    new Promise<void>((resolve) => c1.on("open", resolve)),
    new Promise<void>((resolve) => c2.on("open", resolve)),
  ]);

  const ack1P = waitForMessage(c1, (m) => m.op === "ack");
  c1.send(JSON.stringify({ op: "subscribe", instruments: ["IDX:NIFTY", "NSE:RELIANCE"] }));
  await ack1P;

  // Wait briefly for upstream connection & initial subscribe
  await new Promise((r) => setTimeout(r, 80));

  const ack2P = waitForMessage(c2, (m) => m.op === "ack");
  c2.send(JSON.stringify({ op: "subscribe", instruments: ["IDX:NIFTY"] }));
  await ack2P;

  await new Promise((r) => setTimeout(r, 40));
  assert.ok(upstreamClient, "upstream connection should be established");

  // Only one upstream subscribe for IDX:NIFTY across both clients
  const subMsgs = upstreamMessages.filter((m) => m.op === "subscribe");
  const niftySubs = subMsgs.flatMap((m) => (Array.isArray(m.instruments) ? m.instruments : [])).filter((s) => s === "IDX:NIFTY");
  assert.equal(niftySubs.length, 1);

  // Fan out quote frame: both clients get IDX:NIFTY, only c1 gets NSE:RELIANCE
  const q1Nifty = waitForMessage(c1, (m) => m.op === "quote" && m.instrument === "IDX:NIFTY");
  const q2Nifty = waitForMessage(c2, (m) => m.op === "quote" && m.instrument === "IDX:NIFTY");
  const q1Rel = waitForMessage(c1, (m) => m.op === "quote" && m.instrument === "NSE:RELIANCE");

  let c2GotReliance = false;
  c2.on("message", (raw) => {
    const m = JSON.parse(String(raw)) as Record<string, unknown>;
    if (m.op === "quote" && m.instrument === "NSE:RELIANCE") c2GotReliance = true;
  });

  upstreamClient.send(JSON.stringify({ op: "quote", instrument: "IDX:NIFTY", ltp: "25780.5", prev_close: "25700.0" }));
  upstreamClient.send(JSON.stringify({ op: "quote", instrument: "NSE:RELIANCE", ltp: "1450.2", prev_close: "1440.0" }));

  const [m1, m2, mRel] = await Promise.all([q1Nifty, q2Nifty, q1Rel]);
  assert.equal(m1.ltp, "25780.5");
  assert.equal(m2.ltp, "25780.5");
  assert.equal(mRel.ltp, "1450.2");
  assert.equal(c2GotReliance, false);

  // Ping/pong check
  const pongP = waitForMessage(c1, (m) => m.op === "pong");
  c1.send(JSON.stringify({ op: "ping" }));
  await pongP;

  // Closing c1 keeps IDX:NIFTY subscribed upstream (refCount=1) and unsubscribes NSE:RELIANCE
  c1.close();
  await new Promise((r) => setTimeout(r, 60));
  const unsubMsgs = upstreamMessages.filter((m) => m.op === "unsubscribe");
  const unsubbed = unsubMsgs.flatMap((m) => (Array.isArray(m.instruments) ? m.instruments : []));
  assert.ok(unsubbed.includes("NSE:RELIANCE"));
  assert.ok(!unsubbed.includes("IDX:NIFTY"));

  c2.close();
  await new Promise((r) => setTimeout(r, 80));
  assert.equal(relayHandle.getStats().subscribedInstruments, 0);
});

test("a late subscriber receives the cached last quote; idle upstream closes", async () => {
  const c = new WebSocket(relayWsUrl);
  await new Promise<void>((resolve) => c.on("open", resolve));

  const cachedP = waitForMessage(c, (m) => m.op === "quote" && m.instrument === "NSE:RELIANCE");
  c.send(JSON.stringify({ op: "subscribe", instruments: ["NSE:RELIANCE"] }));
  const cached = await cachedP;
  assert.equal(cached.ltp, "1450.2", "cached quote from the earlier fan-out");

  c.close();
  await new Promise((r) => setTimeout(r, 150));
  const stats = relayHandle.getStats();
  assert.equal(stats.subscribedInstruments, 0);
  assert.equal(stats.upstreamConnected, false, "idle upstream closes after the grace window");
});
