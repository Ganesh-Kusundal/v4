import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import {
  confirmOrderProposal,
  getStoredOrderProposal,
  registerOrderProposal,
  resetOrderProposalsForTests,
} from "../services/orderProposals.ts";
import { coreSubmitOrder } from "../services/coreClient.ts";
import type { CorePlainDto } from "../services/coreClient.ts";

const realFetch = globalThis.fetch;
const dto: CorePlainDto = {
  instrument_id: "NSE:TCS",
  side: "BUY",
  order_type: "LIMIT",
  quantity: 10,
  price: "2500.00",
  product: "CNC",
};

/** Core stand-in with stable-key dedup: one venue order per idempotency key. */
function installDedupCore(opts: { dropFirstResponse?: boolean } = {}) {
  process.env.CORE_API_URL = "http://core.test";
  const byKey = new Map<string, string>();
  const calls: Array<{ key: string | null; body: string }> = [];
  let orderSeq = 0;
  let dropped = false;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    if (!u.includes("/orders")) return new Response("{}", { status: 404 });
    const headers = (init?.headers ?? {}) as Record<string, string>;
    const key = headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? null;
    calls.push({ key, body: String(init?.body ?? "") });
    if (!key || !byKey.has(key)) {
      orderSeq += 1;
      byKey.set(key ?? "", `ord-${orderSeq}`);
    }
    if (opts.dropFirstResponse && !dropped) {
      dropped = true;
      throw new TypeError("fetch failed");
    }
    return new Response(JSON.stringify({ order_id: byKey.get(key ?? ""), status: "OPEN" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return { byKey, calls, venueOrders: () => orderSeq };
}

function restore() {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  delete process.env.ORDER_PROPOSAL_PATH;
  resetOrderProposalsForTests();
}

function register(token = "unc_tok1") {
  return registerOrderProposal({
    token,
    proposalId: `prop_${token}`,
    kind: "plain",
    source: "chat",
    expiresAtMs: Date.now() + 5 * 60_000,
    dto,
  });
}

test("lost response after core accept: uncertain, retry reuses key, single venue order", async () => {
  const core = installDedupCore({ dropFirstResponse: true });
  try {
    const stored = register();
    const first = await confirmOrderProposal("unc_tok1");
    assert.equal(first.ok, false);
    if (first.ok) return;
    assert.equal(first.state, "uncertain");
    assert.equal(first.idempotencyKey, stored.idempotencyKey);
    // Proposal survives the uncertain outcome so the same intent can retry.
    assert.equal(getStoredOrderProposal("unc_tok1")?.state, "uncertain");
    assert.equal(core.venueOrders(), 1);

    const second = await confirmOrderProposal("unc_tok1");
    assert.equal(second.ok, true);
    if (!second.ok) return;
    assert.equal(second.orderId, "ord-1");
    assert.equal(core.calls.length, 2);
    assert.equal(core.calls[0].key, stored.idempotencyKey);
    assert.equal(core.calls[1].key, stored.idempotencyKey);
    assert.equal(core.venueOrders(), 1);
    assert.equal(getStoredOrderProposal("unc_tok1"), null);
  } finally {
    restore();
  }
});

test("timeout and no-id responses surface as uncertain, not a generic rejection", async () => {
  process.env.CORE_API_URL = "http://core.test";
  try {
    globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      const signal = (init?.signal ?? null) as AbortSignal | null;
      await new Promise((resolve) => {
        if (signal?.aborted) resolve(undefined);
        else signal?.addEventListener("abort", () => resolve(undefined), { once: true });
        setTimeout(resolve, 1000).unref?.();
      });
      throw Object.assign(new Error("The operation was aborted"), { name: "AbortError" });
    }) as typeof fetch;
    const timed = await coreSubmitOrder(dto, "key-timeout", 20);
    assert.equal(timed.ok, false);
    if (timed.ok) return;
    assert.equal(timed.outcome, "uncertain");

    globalThis.fetch = (async () =>
      new Response(JSON.stringify({ status: "OPEN" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      })) as typeof fetch;
    const noId = await coreSubmitOrder(dto, "key-noid", 1000);
    assert.equal(noId.ok, false);
    if (noId.ok) return;
    assert.equal(noId.outcome, "uncertain");

    globalThis.fetch = (async () =>
      new Response(JSON.stringify({ detail: "idempotency key is being processed" }), {
        status: 409,
        headers: { "content-type": "application/json" },
      })) as typeof fetch;
    const inflight = await coreSubmitOrder(dto, "key-inflight", 1000);
    assert.equal(inflight.ok, false);
    if (inflight.ok) return;
    assert.equal(inflight.outcome, "uncertain");
  } finally {
    restore();
  }
});

test("explicit 422 rejection releases the intent for a genuinely new proposal", async () => {
  process.env.CORE_API_URL = "http://core.test";
  let status = 422;
  globalThis.fetch = (async () => {
    if (status === 422) {
      return new Response(JSON.stringify({ detail: "quantity exceeds limit" }), {
        status: 422,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ order_id: "ord-new", status: "OPEN" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  try {
    register("unc_reject1");
    const rejected = await confirmOrderProposal("unc_reject1");
    assert.equal(rejected.ok, false);
    if (rejected.ok) return;
    assert.equal(rejected.status, 422);
    assert.equal(rejected.state, "rejected");
    assert.equal(getStoredOrderProposal("unc_reject1"), null);

    status = 200;
    const fresh = register("unc_reject2");
    const confirmed = await confirmOrderProposal("unc_reject2");
    assert.equal(confirmed.ok, true);
    assert.notEqual(fresh.idempotencyKey, "");
  } finally {
    restore();
  }
});

test("restart between propose and confirm survives when the store path is configured", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "inc2a-proposals-"));
  const storePath = path.join(dir, "proposals.json");
  process.env.ORDER_PROPOSAL_PATH = storePath;
  const core = installDedupCore();
  try {
    const stored = register("unc_restart1");
    // Simulate a process restart: drop in-memory state, keep the store file.
    resetOrderProposalsForTests();
    const restored = getStoredOrderProposal("unc_restart1");
    assert.ok(restored, "proposal must survive restart with a store path");
    assert.equal(restored.idempotencyKey, stored.idempotencyKey);

    const confirmed = await confirmOrderProposal("unc_restart1");
    assert.equal(confirmed.ok, true);
    assert.equal(core.calls[0].key, stored.idempotencyKey);
    assert.equal(fs.existsSync(storePath), true);
  } finally {
    restore();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("success path is unchanged: one call, proposal consumed", async () => {
  const core = installDedupCore();
  try {
    register("unc_ok1");
    const confirmed = await confirmOrderProposal("unc_ok1");
    assert.equal(confirmed.ok, true);
    if (!confirmed.ok) return;
    assert.equal(confirmed.orderId, "ord-1");
    assert.equal(core.calls.length, 1);
    assert.equal(getStoredOrderProposal("unc_ok1"), null);

    const reuse = await confirmOrderProposal("unc_ok1");
    assert.equal(reuse.ok, false);
    assert.equal(core.calls.length, 1);
  } finally {
    restore();
  }
});
