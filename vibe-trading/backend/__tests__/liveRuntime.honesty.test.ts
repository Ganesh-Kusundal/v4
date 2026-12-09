import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { resetGatewayCache } from "../services/gateway.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
  globalThis.fetch = realFetch;
});

// The Node layer has no mandate store, broker-live account list, connector
// verification, or OAuth authorize implementation. These endpoints used to
// return fabricated data (a hardcoded "PA-849201" paper account, a random
// mandate id, a canned "connected" verify, a fake alpaca auth). Honest absence
// means 404 — the same as any route that does not exist.

const STUBBED_ENDPOINTS: Array<{ method: string; path: string }> = [
  { method: "GET", path: "/live/accounts?broker=alpaca" },
  { method: "POST", path: "/mandate/commit" },
  { method: "POST", path: "/live/connectors/longbridge%2Flive/verify?force=true" },
  { method: "POST", path: "/live/authorize" },
  // Runner control endpoints mutated an in-memory entry list that is always
  // empty and claimed started/stopped unconditionally — fabricated responses.
  { method: "POST", path: "/live/runner/start" },
  { method: "POST", path: "/live/runner/stop" },
  { method: "PUT", path: "/live/runner/settings?broker=alpaca" },
];

for (const { method, path } of STUBBED_ENDPOINTS) {
  test(`${method} ${path} returns 404 (stub removed)`, async () => {
    const res = await fetch(`${base}${path}`, { method });
    assert.equal(res.status, 404);
  });
}

test("GET /live/status still answers with an honest (possibly empty) broker list", async () => {
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.startsWith(base)) return realFetch(input, init);
    return new Response(JSON.stringify({ status: "ok", brokers: [] }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  resetGatewayCache();

  const res = await fetch(`${base}/live/status`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { brokers?: unknown[]; global_halted?: boolean };
  assert.ok(Array.isArray(body.brokers));
  assert.equal(typeof body.global_halted, "boolean");
});

// /live/halt + /live/resume stay: they flip liveRuntimeState.global_halted,
// which GET /live/status reads back — a real (if minimal) kill switch.
test("POST /live/halt and /live/resume still toggle the global halt flag", async () => {
  const halt = await fetch(`${base}/live/halt`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ reason: "test" }),
  });
  assert.equal(halt.status, 200);
  const haltBody = (await halt.json()) as { halted?: boolean };
  assert.equal(haltBody.halted, true);

  const statusHalted = await fetch(`${base}/live/status`);
  const statusBody = (await statusHalted.json()) as { global_halted?: boolean };
  assert.equal(statusBody.global_halted, true);

  const resume = await fetch(`${base}/live/resume`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({}),
  });
  assert.equal(resume.status, 200);
});
