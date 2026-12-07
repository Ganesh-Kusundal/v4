import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, afterEach, before, test } from "node:test";
import express from "express";
import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import {
  confirmOrderProposal,
  registerOrderProposal,
  resetOrderProposalsForTests,
} from "../services/orderProposals.ts";

const realFetch = globalThis.fetch;
const coreCalls: Array<{ path: string; body: Record<string, unknown>; idempotencyKey: string | null }> = [];

let server: Server;
let base = "";

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  coreCalls.length = 0;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    if (u.startsWith(base)) {
      return realFetch(input, init);
    }
    const headers = (init?.headers ?? {}) as Record<string, string>;
    coreCalls.push({
      path: u,
      body: JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>,
      idempotencyKey: headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? null,
    });
    if (u.includes("/orders/bracket") || u.includes("/orders")) {
      return new Response(JSON.stringify({ order_id: "ord-shared-1", status: "OPEN" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
}

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  resetOrderProposalsForTests();
});

function registerPlainChatProposal(token = "confirm_testtoken1") {
  return registerOrderProposal({
    token,
    proposalId: "prop_test1",
    kind: "plain",
    source: "chat",
    expiresAtMs: Date.now() + 5 * 60_000,
    dto: {
      instrument_id: "NSE:TCS",
      side: "BUY",
      order_type: "LIMIT",
      quantity: 10,
      price: "2500.00",
      product: "CNC",
    },
  });
}

test("shared confirm submits a plain chat proposal once through core orders", async () => {
  installCoreMock();
  registerPlainChatProposal();

  const confirmed = await confirmOrderProposal("confirm_testtoken1");
  assert.equal(confirmed.ok, true);
  if (!confirmed.ok) return;
  assert.equal(confirmed.orderId, "ord-shared-1");
  assert.equal(coreCalls.length, 1);
  assert.ok(coreCalls[0].path.endsWith("/orders"));
  assert.equal(coreCalls[0].body["instrument_id"], "NSE:TCS");
  assert.equal(coreCalls[0].body["quantity"], 10);
  assert.ok(coreCalls[0].idempotencyKey);

  const reuse = await confirmOrderProposal("confirm_testtoken1");
  assert.equal(reuse.ok, false);
  if (reuse.ok) return;
  assert.equal(reuse.status, 403);
  assert.equal(coreCalls.length, 1);
});

test("expired shared token is refused without a core call", async () => {
  installCoreMock();
  registerOrderProposal({
    token: "confirm_expired1",
    proposalId: "prop_expired",
    kind: "plain",
    source: "chat",
    expiresAtMs: Date.now() - 1000,
    dto: { instrument_id: "NSE:TCS", side: "BUY", order_type: "MARKET", quantity: 1, product: "CNC" },
  });

  const confirmed = await confirmOrderProposal("confirm_expired1");
  assert.equal(confirmed.ok, false);
  assert.equal(coreCalls.length, 0);
});

test("POST /api/orders/confirm confirms a registered chat proposal", async () => {
  installCoreMock();
  registerPlainChatProposal("confirm_routetok1");

  const res = await fetch(`${base}/api/orders/confirm`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ token: "confirm_routetok1" }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body["order_id"], "ord-shared-1");
  assert.equal(body["proposal_id"], "prop_test1");
  assert.equal(coreCalls.length, 1);
});
