import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { buildIndianCandidateFromMarket } from "../services/marketData.ts";

process.env.GATEWAY_URL = "http://gw.test";
const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

const GATEWAY_BARS = {
  bars: Array.from({ length: 12 }, (_, k) => ({
    t: Date.UTC(2026, 10, 3) + k * 86_400_000,
    o: 1380,
    h: 1390,
    l: 1375,
    c: 1381 + k * 0.1,
    v: 1_200_000,
  })),
};

function stub(mode: "book" | "bidonly" | "fail") {
  resetGatewayCache();
  const calls = { depth: 0, fundamentals: 0 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/depth")) {
      calls.depth += 1;
      if (mode === "fail") {
        return new Response(JSON.stringify({ error: { code: "no_healthy_broker" } }), { status: 503 });
      }
      return new Response(
        JSON.stringify({
          instrument: "NSE:GWDEPTH",
          requested_levels: 5,
          delivered_levels: 3,
          bids: [
            [1381.1, 70],
            [1381.0, 1297],
            [1380.9, 420],
          ],
          asks:
            mode === "bidonly"
              ? [
                  [0, 0],
                  [0, 0],
                  [0, 0],
                ]
              : [
                  [1381.2, 18],
                  [1381.4, 34],
                  [1381.5, 12],
                ],
          ts: Date.UTC(2026, 10, 26, 10),
          broker: "dhan",
          source: "rest",
          degraded: false,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    if (u.includes("gw.test/v1/fundamentals")) {
      calls.fundamentals += 1;
      return new Response(JSON.stringify({ instrument: "NSE:GWDEPTH", fields: { sector: "Energy" } }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (u.includes("gw.test")) {
      return new Response(JSON.stringify(GATEWAY_BARS), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;
  return calls;
}

test("candidate carries the real top-of-book when the gateway has depth", async () => {
  const calls = stub("book");
  const got = await buildIndianCandidateFromMarket("GWDEPTH.NS");
  assert.equal(calls.depth, 1);
  assert.equal(got.bidPrice, 1381.1);
  assert.equal(got.askPrice, 1381.2);
  assert.equal(got.spread, 0.1);
  assert.equal(got.bidDepthQty, 70);
});

test("a bid-only book keeps its size and drops the spread", async () => {
  // After hours the broker publishes one bid level and empty asks. The size is
  // still real; a spread computed against a zero ask would be a lie.
  const calls = stub("bidonly");
  const got = await buildIndianCandidateFromMarket("GWDEPTHB.NS");
  assert.equal(calls.depth, 1);
  assert.equal(got.bidPrice, 1381.1);
  assert.equal(got.askPrice, null);
  assert.equal(got.spread, null);
  assert.equal(got.bidDepthQty, 70);
});

test("a depth failure leaves the candidate without a book (synthetic spread downstream)", async () => {
  const calls = stub("fail");
  const got = await buildIndianCandidateFromMarket("GWDEPTHF.NS");
  assert.equal(calls.depth, 1);
  assert.equal(got.bidPrice, null);
  assert.equal(got.askPrice, null);
  assert.equal(got.spread, null);
  assert.ok(Number.isFinite(got.currentPrice));
});
