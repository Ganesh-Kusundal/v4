import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { coreSubmitBracket, coreSubmitOrder } from "../services/coreClient.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

function mockReceipt(body: Record<string, unknown>) {
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async () =>
    new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } })) as typeof fetch;
}

const rejected = { order_id: "O-1", status: "REJECTED", message: "kill switch engaged" };

test("coreSubmitOrder: 2xx REJECTED receipt is outcome rejected with message", async () => {
  mockReceipt(rejected);
  const r = await coreSubmitOrder({} as never, "k1");
  assert.equal(r.ok, false);
  assert.equal(r.outcome, "rejected");
  assert.equal(r.status, 422);
  if (!r.ok) assert.equal(r.detail, "kill switch engaged");
});

test("coreSubmitBracket: 2xx REJECTED receipt is outcome rejected with message", async () => {
  mockReceipt(rejected);
  const r = await coreSubmitBracket({} as never, "k2");
  assert.equal(r.ok, false);
  assert.equal(r.outcome, "rejected");
  assert.equal(r.status, 422);
  if (!r.ok) assert.equal(r.detail, "kill switch engaged");
});

test("2xx non-rejected receipt stays accepted", async () => {
  mockReceipt({ order_id: "O-2", status: "ACK", message: "" });
  const r = await coreSubmitOrder({} as never, "k3");
  assert.equal(r.outcome, "accepted");
});
