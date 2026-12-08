import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";
import { confirmOrderProposal, resetOrderProposalsForTests } from "../services/orderProposals.ts";
import { executeAgentTool, getPendingOrderProposal } from "../services/toolRegistry.ts";

// Spec 0007 P4: chat proposals and Intraday Edge proposals share ONE store
// and ONE confirm path. The chat tool's old private pending map diverged:
// a confirmed proposal still read as pending, and pending state vanished
// on restart while the shared store survived.

const realFetch = globalThis.fetch;
const tempDirs: string[] = [];
const coreCalls: Array<{ path: string; idempotencyKey: string | null }> = [];

function installMocks() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-p4-"));
  tempDirs.push(dir);
  process.env.ORDER_PROPOSAL_PATH = path.join(dir, "proposals.json");
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  resetOrderProposalsForTests();
  coreCalls.length = 0;

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    if (u.includes("/v1/instruments/resolve")) {
      return json({ instrument_id: "NSE:TCS" });
    }
    if (u.includes("/orders")) {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      coreCalls.push({ path: u, idempotencyKey: headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? null });
      return json({ order_id: "ord-p4-1", status: "OPEN" });
    }
    return json({}, 404);
  }) as typeof fetch;
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.ORDER_PROPOSAL_PATH;
  delete process.env.GATEWAY_URL;
  delete process.env.CORE_API_URL;
  resetOrderProposalsForTests();
  for (const dir of tempDirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

test("chat proposal is pending in the shared store and clears on confirm", async () => {
  installMocks();
  const prop = await executeAgentTool("propose_order", {
    symbol: "TCS",
    side: "BUY",
    quantity: 10,
    order_type: "LIMIT",
    price: 2500,
  });
  assert.equal(prop.ok, true);
  const data = prop.data as { proposal_id: string; confirmation_token: string };
  assert.ok(getPendingOrderProposal(data.confirmation_token), "pending by token");
  assert.ok(getPendingOrderProposal(data.proposal_id), "pending by proposal id");

  const confirmed = await confirmOrderProposal(data.confirmation_token);
  assert.equal(confirmed.ok, true);
  assert.equal(coreCalls.length, 1);
  assert.ok(coreCalls[0].idempotencyKey, "idempotency key minted at propose time");

  assert.equal(
    getPendingOrderProposal(data.confirmation_token),
    null,
    "confirmed proposal must no longer read as pending",
  );

  const reuse = await confirmOrderProposal(data.confirmation_token);
  assert.equal(reuse.ok, false);
  assert.equal(coreCalls.length, 1, "reused token must not reach core again");
});

test("a pending chat proposal survives a restart via the shared store file", async () => {
  installMocks();
  const prop = await executeAgentTool("propose_order", {
    symbol: "TCS",
    side: "SELL",
    quantity: 5,
    order_type: "MARKET",
  });
  assert.equal(prop.ok, true);
  const data = prop.data as { confirmation_token: string };
  assert.ok(getPendingOrderProposal(data.confirmation_token));

  // Memory-only restart: the shared store reloads from ORDER_PROPOSAL_PATH.
  resetOrderProposalsForTests();
  assert.ok(
    getPendingOrderProposal(data.confirmation_token),
    "pending lookup must survive restart through the shared store",
  );
});
