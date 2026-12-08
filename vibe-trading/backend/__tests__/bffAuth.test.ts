import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";
import { WebSocket } from "ws";
import { createBackendApp } from "../app.ts";
import { attachWsTickRelay } from "../services/wsTickRelay.ts";
import {
  assertBindAllowed,
  getBffToken,
  isLoopbackAddress,
  isLoopbackHost,
} from "../services/config.ts";

const TOKEN = "inc5-test-token";
let server: http.Server;
let base = "";
const savedEnv: Record<string, string | undefined> = {};

function setTokenEnv(value: string | undefined) {
  if (value === undefined) {
    delete process.env.BFF_TOKEN;
    delete process.env.TRADEX_BFF_TOKEN;
  } else {
    process.env.BFF_TOKEN = value;
    delete process.env.TRADEX_BFF_TOKEN;
  }
}

test.before(async () => {
  for (const k of ["BFF_TOKEN", "TRADEX_BFF_TOKEN", "GATEWAY_URL", "CORE_API_URL"]) {
    savedEnv[k] = process.env[k];
  }
  process.env.GATEWAY_URL = "http://127.0.0.1:9";
  process.env.CORE_API_URL = "http://127.0.0.1:9";
  setTokenEnv(TOKEN);
  const app = createBackendApp();
  server = http.createServer(app);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

test.after(() => {
  server.close();
  setTokenEnv(undefined);
  for (const k of Object.keys(savedEnv)) {
    if (savedEnv[k] === undefined) delete process.env[k];
    else process.env[k] = savedEnv[k];
  }
});

const auth = { Authorization: `Bearer ${TOKEN}` };

test("token env: BFF_TOKEN and TRADEX_BFF_TOKEN fallback", () => {
  setTokenEnv(TOKEN);
  assert.equal(getBffToken(), TOKEN);
  delete process.env.BFF_TOKEN;
  process.env.TRADEX_BFF_TOKEN = "alias-token";
  assert.equal(getBffToken(), "alias-token");
  delete process.env.TRADEX_BFF_TOKEN;
  assert.equal(getBffToken(), undefined);
  setTokenEnv(TOKEN);
});

test("loopback helpers classify hosts and remote addresses", () => {
  for (const h of ["127.0.0.1", "localhost", "::1", "[::1]", "127.5.0.1"]) {
    assert.equal(isLoopbackHost(h), true, h);
  }
  for (const h of ["0.0.0.0", "::", "192.168.1.5", "10.0.0.2", ""]) {
    assert.equal(isLoopbackHost(h), false, h);
  }
  assert.equal(isLoopbackAddress("::ffff:127.0.0.1"), true);
  assert.equal(isLoopbackAddress("203.0.113.9"), false);
  assert.equal(isLoopbackAddress(undefined), false);
});

test("fail-fast: non-loopback bind without token throws, loopback/token pass", () => {
  setTokenEnv(undefined);
  assert.throws(() => assertBindAllowed("0.0.0.0"), /BFF_TOKEN|refusing/i);
  assert.throws(() => assertBindAllowed("192.168.1.5"), /BFF_TOKEN|refusing/i);
  assert.doesNotThrow(() => assertBindAllowed("127.0.0.1"));
  assert.doesNotThrow(() => assertBindAllowed("localhost"));
  setTokenEnv(TOKEN);
  assert.doesNotThrow(() => assertBindAllowed("0.0.0.0"));
});

test("401 when token set: propose, session create, upload, settings PUT (no/wrong token)", async () => {
  const cases: Array<[string, RequestInit]> = [
    ["/api/intraday/orders/propose", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" }],
    ["/sessions", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" }],
    ["/settings/llm", { method: "PUT", headers: { "content-type": "application/json" }, body: "{}" }],
  ];
  for (const [path, init] of cases) {
    const noTok = await fetch(`${base}${path}`, init);
    assert.equal(noTok.status, 401, `${path} without token`);
    const wrong = await fetch(`${base}${path}`, {
      ...init,
      headers: { ...(init.headers as Record<string, string>), Authorization: "Bearer wrong" },
    });
    assert.equal(wrong.status, 401, `${path} with wrong token`);
  }
  // Upload refused before multer/handler when unauthenticated.
  const form = new FormData();
  form.append("file", new Blob(["x"], { type: "text/plain" }), "x.txt");
  const up = await fetch(`${base}/upload`, { method: "POST", body: form });
  assert.equal(up.status, 401, "/upload without token");
});

test("correct token passes auth gate (handler reached, not 401)", async () => {
  const propose = await fetch(`${base}/api/intraday/orders/propose`, {
    method: "POST",
    headers: { ...auth, "content-type": "application/json" },
    body: "{}",
  });
  assert.equal(propose.status, 400, "empty candidateId reaches handler");

  const sess = await fetch(`${base}/sessions`, {
    method: "POST",
    headers: { ...auth, "content-type": "application/json" },
    body: JSON.stringify({ title: "inc5" }),
  });
  assert.equal(sess.status, 200);

  const settings = await fetch(`${base}/settings/llm`, {
    method: "PUT",
    headers: { ...auth, "content-type": "application/json" },
    body: "{}",
  });
  assert.equal(settings.status, 200);

  const form = new FormData();
  form.append("file", new Blob(["hello"], { type: "text/plain" }), "hello.txt");
  const up = await fetch(`${base}/upload`, { method: "POST", headers: auth, body: form });
  assert.equal(up.status, 200);
});

test("configurable reads need token when set; health stays open", async () => {
  const sessions = await fetch(`${base}/sessions`);
  assert.equal(sessions.status, 401);
  const sessionsOk = await fetch(`${base}/sessions`, { headers: auth });
  assert.equal(sessionsOk.status, 200);

  const health = await fetch(`${base}/api/health`);
  assert.equal(health.status, 200, "/api/health unauthenticated");
});

test("SSE: no ticket refused with token set; minted ticket single-use; Bearer also works", async () => {
  const sid = "sess_inc5_sse";
  const noTicket = await fetch(`${base}/sessions/${sid}/events`);
  assert.equal(noTicket.status, 401);

  const mintNoAuth = await fetch(`${base}/auth/sse-ticket`, { method: "POST" });
  assert.equal(mintNoAuth.status, 401, "minting requires auth when token set");

  const mint = await fetch(`${base}/auth/sse-ticket`, { method: "POST", headers: auth });
  assert.equal(mint.status, 200);
  const { ticket } = (await mint.json()) as { ticket: string };
  assert.ok(ticket);

  const first = await fetch(`${base}/sessions/${sid}/events?ticket=${ticket}`);
  assert.equal(first.status, 200);
  assert.match(first.headers.get("content-type") ?? "", /text\/event-stream/);
  await first.body?.cancel();

  const reuse = await fetch(`${base}/sessions/${sid}/events?ticket=${ticket}`);
  assert.equal(reuse.status, 401, "ticket is single-use");

  const bearer = await fetch(`${base}/sessions/${sid}/events`, { headers: auth });
  assert.equal(bearer.status, 200, "Bearer header accepted on SSE");
  await bearer.body?.cancel();
});

test("SSE ticket expires (short-lived)", async () => {
  // Mint then tamper-time via env-sensitive short TTL is covered by unit store;
  // here an unknown/forged ticket must refuse.
  const forged = await fetch(`${base}/sessions/sess_inc5_sse/events?ticket=forgedticket`);
  assert.equal(forged.status, 401);
});

test("loopback-no-token dev path works (no 401 from loopback remote)", async () => {
  setTokenEnv(undefined);
  try {
    const propose = await fetch(`${base}/api/intraday/orders/propose`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{}",
    });
    assert.equal(propose.status, 400, "loopback dev: handler reached, not 401");
    const sess = await fetch(`${base}/sessions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ title: "inc5-dev" }),
    });
    assert.equal(sess.status, 200);
  } finally {
    setTokenEnv(TOKEN);
  }
});

function tryWsConnect(url: string, headers?: Record<string, string>): Promise<{ ok: boolean; status?: number }> {
  return new Promise((resolve) => {
    const ws = new WebSocket(url, headers ? { headers } : undefined);
    const done = (ok: boolean, status?: number) => {
      try { ws.terminate(); } catch { /* noop */ }
      resolve({ ok, status });
    };
    ws.on("open", () => done(true));
    ws.on("error", (err) => {
      const status = (err as { status?: number }).status;
      done(false, status);
    });
    setTimeout(() => done(false), 2000).unref?.();
  });
}

test("WS relay upgrade refused without auth when token set; passes with Bearer/ticket", async () => {
  setTokenEnv(TOKEN);
  const relayServer = http.createServer();
  const handle = attachWsTickRelay(relayServer, {
    upstreamUrl: "ws://127.0.0.1:9/v1/stream",
    idleCloseGraceMs: 50,
  });
  await new Promise<void>((resolve) => relayServer.listen(0, "127.0.0.1", resolve));
  const port = (relayServer.address() as { port: number }).port;
  const wsBase = `ws://127.0.0.1:${port}/ws/ticks`;
  try {
    const noAuth = await tryWsConnect(wsBase);
    assert.equal(noAuth.ok, false, "WS without token refused");

    const wrong = await tryWsConnect(`${wsBase}?ticket=wrong`);
    assert.equal(wrong.ok, false, "WS with wrong ticket refused");

    const bearer = await tryWsConnect(wsBase, { Authorization: `Bearer ${TOKEN}` });
    assert.equal(bearer.ok, true, "WS with Bearer passes");

    // Query-string auth is a single-use SSE ticket, never the raw token:
    // URLs land in logs/proxies, so a reusable query credential must refuse.
    const rawQuery = await tryWsConnect(`${wsBase}?ticket=${TOKEN}`);
    assert.equal(rawQuery.ok, false, "WS with raw token in query refused");

    const ticketMint = await fetch(`${base}/auth/sse-ticket`, { method: "POST", headers: auth });
    assert.equal(ticketMint.status, 200);
    const { ticket } = (await ticketMint.json()) as { ticket: string };
    const query = await tryWsConnect(`${wsBase}?ticket=${ticket}`);
    assert.equal(query.ok, true, "WS with minted SSE ticket passes");

    // Origin present from a foreign host refused even with valid token.
    const badOrigin = await tryWsConnect(wsBase, {
      Authorization: `Bearer ${TOKEN}`,
      Origin: "https://evil.example.com",
    });
    assert.equal(badOrigin.ok, false, "WS foreign Origin refused");

    const goodOrigin = await tryWsConnect(wsBase, {
      Authorization: `Bearer ${TOKEN}`,
      Origin: `http://127.0.0.1:${port}`,
    });
    assert.equal(goodOrigin.ok, true, "WS same-host Origin passes");
  } finally {
    handle.close();
    relayServer.close();
  }
});

test("WS relay loopback-no-token upgrade allowed (dev path)", async () => {
  setTokenEnv(undefined);
  const relayServer = http.createServer();
  const handle = attachWsTickRelay(relayServer, {
    upstreamUrl: "ws://127.0.0.1:9/v1/stream",
    idleCloseGraceMs: 50,
  });
  await new Promise<void>((resolve) => relayServer.listen(0, "127.0.0.1", resolve));
  const port = (relayServer.address() as { port: number }).port;
  try {
    const res = await tryWsConnect(`ws://127.0.0.1:${port}/ws/ticks`);
    assert.equal(res.ok, true);
  } finally {
    handle.close();
    relayServer.close();
    setTokenEnv(TOKEN);
  }
});
