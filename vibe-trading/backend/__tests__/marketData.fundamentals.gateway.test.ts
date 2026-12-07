import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { buildIndianCandidateFromMarket } from "../services/marketData.ts";

process.env.GATEWAY_URL = "http://gw.test";
const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function gatewayHistoryBody() {
  const bars = [];
  let ts = Date.UTC(2026, 10, 3) / 1000;
  for (let i = 0; i < 12; i++) {
    bars.push({ t: (ts + i * 86_400) * 1000, o: 400 + i, h: 410 + i, l: 395 + i, c: 405 + i, v: 1000 + i });
  }
  return { bars };
}

function gatewayFundamentalsBody(sector: string, industry: string) {
  return {
    instrument: "NSE:GWFUND",
    as_of: "2026-11-25",
    source: "yahoo+nse",
    fields: {
      sector,
      industry,
      float_shares: 7_000_000_000,
      shares_outstanding: 7_800_000_000,
      face_value: 1,
      isin: "INE000A01036",
    },
    coverage: { requested: 6, returned: 6, complete: true },
    degraded: false,
    cached: false,
    derived: { market_cap: 3_159_000_000_000, free_float_pct: 89.7 },
  };
}

type Mode = "ok" | "missing" | "fail";

function stub(mode: Mode) {
  resetGatewayCache();
  const calls = { fundamentals: 0, history: 0, direct: 0 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/fundamentals")) {
      calls.fundamentals += 1;
      if (mode === "fail") {
        return new Response(JSON.stringify({ error: { code: "fundamentals_unavailable" } }), { status: 503 });
      }
      if (mode === "missing") {
        return new Response(JSON.stringify({ instrument: "NSE:GWFUND", fields: {} }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify(gatewayFundamentalsBody("Communication Services", "Integrated Telecom")), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (u.includes("gw.test")) {
      calls.history += 1;
      return new Response(JSON.stringify(gatewayHistoryBody()), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    // Anything that is not the gateway is a direct feed read, which the app no
    // longer makes.
    calls.direct += 1;
    return new Response(JSON.stringify({ error: { code: "no_direct_feed" } }), { status: 599 });
  }) as typeof fetch;
  return calls;
}

test("candidate sector comes from gateway fundamentals for symbols with no curated meta", async () => {
  const calls = stub("ok");
  const got = await buildIndianCandidateFromMarket("GWFUND.NS");
  assert.equal(calls.fundamentals, 1);
  assert.equal(got.sector, "Communication Services");
  assert.equal(got.industry, "Integrated Telecom");
  assert.equal(calls.direct, 0, "no request left the gateway");
});

test("an explicit sector override skips the fundamentals lookup", async () => {
  const calls = stub("ok");
  const got = await buildIndianCandidateFromMarket("GWFUNDO.NS", "Banking");
  assert.equal(calls.fundamentals, 0);
  assert.equal(got.sector, "Banking");
});

test("curated universe sectors stay ahead of the gateway labels", async () => {
  const calls = stub("ok");
  const got = await buildIndianCandidateFromMarket("RELIANCE.NS");
  assert.equal(calls.fundamentals, 0);
  assert.equal(got.sector, "Energy");
});

test("absent fundamentals fields fall back to the inferred sector", async () => {
  const calls = stub("missing");
  const got = await buildIndianCandidateFromMarket("GWFUNDM.NS");
  assert.equal(calls.fundamentals, 1);
  assert.equal(got.industry, undefined);
  assert.ok(typeof got.sector === "string" && got.sector.length > 0);
});

test("a fundamentals failure never blocks the candidate", async () => {
  const calls = stub("fail");
  const got = await buildIndianCandidateFromMarket("GWFUNDF.NS");
  assert.equal(calls.fundamentals, 1);
  assert.ok(Number.isFinite(got.currentPrice));
  assert.ok(typeof got.sector === "string" && got.sector.length > 0);
});

// The gateway's own store answers a first-ever symbol in 5-7s, so no
// interactive budget can catch it. The read that misses must still complete in
// the background and warm the next one.
test("a fundamentals fill slower than the budget warms the next read", async () => {
  resetGatewayCache();
  let fills = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/fundamentals")) {
      fills += 1;
      await new Promise((resolve) => setTimeout(resolve, 1800));
      return new Response(JSON.stringify(gatewayFundamentalsBody("Financial Services", "Credit Services")), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (u.includes("gw.test")) {
      return new Response(JSON.stringify(gatewayHistoryBody()), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  const first = await buildIndianCandidateFromMarket("GWFUNDSLOW.NS");
  assert.notEqual(first.sector, "Financial Services");
  await new Promise((resolve) => setTimeout(resolve, 800));
  const second = await buildIndianCandidateFromMarket("GWFUNDSLOW.NS");
  assert.equal(second.sector, "Financial Services");
  assert.equal(second.industry, "Credit Services");
  assert.equal(fills, 1, "the slow fill is issued once and the warm read reuses it");
});
