import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { generateOptionsChain } from "../services/optionsMath.ts";

process.env.GATEWAY_URL = "http://gw.test";
const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function leg(instrumentId: string, over: Record<string, unknown> = {}) {
  return {
    instrument_id: instrumentId,
    lot_size: 500,
    leg: { ltp: 45.5, bid: 45, ask: 46, oi: 12_000, volume: 3_400, iv: 18.5, ...over },
  };
}

function gatewayChainBody(strikeCount: number) {
  const strikes = [];
  for (let i = 0; i < strikeCount; i++) {
    const strike = 1200 + i * 10;
    strikes.push({
      strike: String(strike),
      ce: leg(`NSE:CE${strike}`),
      pe: leg(`NSE:PE${strike}`, { ltp: 30 + i, iv: 20.5 }),
    });
  }
  return {
    underlying: "NSE:GWOPTX",
    expiry: "2026-12-25",
    expiries: ["2026-12-25", "2027-01-28"],
    reference_price: 1248.4,
    strikes,
    broker: "dhan",
    cached: false,
    live: true,
  };
}

type Mode = "ok" | "fail";

function stub(mode: Mode) {
  resetGatewayCache();
  const calls = { chain: 0, history: 0, direct: 0 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/option-chain")) {
      calls.chain += 1;
      if (mode === "fail") {
        return new Response(JSON.stringify({ error: { code: "broker_unavailable", message: "timed out" } }), {
          status: 503,
        });
      }
      return new Response(JSON.stringify(gatewayChainBody(30)), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (u.includes("gw.test")) {
      calls.history += 1;
      return new Response(JSON.stringify({ error: { code: "no_healthy_broker" } }), { status: 503 });
    }
    // The app has no direct feed read left; anything off the gateway is a bug.
    calls.direct += 1;
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;
  return calls;
}

test("broker chain replaces the synthetic ladder for Indian underlyings", async () => {
  const calls = stub("ok");
  const got = await generateOptionsChain("GWOPTX.NS", undefined, 8);
  assert.equal(calls.chain, 1);
  assert.match(got.source, /^gateway/);
  assert.equal(got.market, "in_equity");
  assert.equal(got.data.underlying_price, 1248.4);
  assert.equal(got.data.calls.length, 8);
  assert.equal(got.data.puts.length, 8);
  const atm = got.data.calls.find((c: { strike: number }) => c.strike === 1250);
  assert.ok(atm, "ATM strike present in the near-spot window");
  assert.equal(atm.last_price, 45.5);
  assert.equal(atm.bid, 45);
  assert.equal(atm.ask, 46);
  assert.equal(atm.open_interest, 12_000);
  assert.equal(atm.contract_symbol, "NSE:CE1250");
  // broker serves IV in percent; the UI contract is a fraction
  assert.equal(atm.implied_volatility ?? -1, 0.185);
  // expiries arrive as ISO dates and must go out as epoch seconds
  assert.ok(got.data.expirations.every((e: number) => Number.isFinite(e) && e > 1_700_000_000));
  assert.equal(got.data.expirations.length, 2);
});

test("rows stay ordered by strike and hug the money", async () => {
  stub("ok");
  const got = await generateOptionsChain("GWOPTXB.NS", undefined, 6);
  const strikes = got.data.calls.map((c: { strike: number }) => c.strike);
  assert.deepEqual(strikes, [...strikes].sort((a, b) => a - b));
  assert.equal(strikes.length, 6);
  const spread = Math.max(...strikes.map((s: number) => Math.abs(s - 1248.4)));
  assert.ok(spread <= 40, `near-spot window expected, got ${spread}`);
});

test("strikes with no quoted legs are dropped, not published as empty rows", async () => {
  resetGatewayCache();
  const body = gatewayChainBody(10);
  const bareStrike = { strike: "1230", ce: { instrument_id: "NSE:CE1230", lot_size: 500 }, pe: {} };
  body.strikes[3] = bareStrike as unknown as (typeof body.strikes)[number];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("v1/option-chain")) {
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (u.includes("gw.test")) {
      return new Response(JSON.stringify({ error: {} }), { status: 503 });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;
  const got = await generateOptionsChain("GWOPTXC.NS", undefined, 12);
  const strikes = got.data.calls.map((c: { strike: number }) => c.strike);
  assert.ok(!strikes.includes(1230));
});

test("a gateway chain failure falls back to the BSM ladder", async () => {
  const calls = stub("fail");
  const got = await generateOptionsChain("GWOPTXD.NS");
  assert.equal(calls.chain, 1);
  assert.ok(!String(got.source).startsWith("gateway"));
  assert.ok(got.data.calls.length > 0);
  assert.ok(got.data.calls.every((c: { last_price: number }) => Number.isFinite(c.last_price)));
});

test("index symbols like NIFTY route through IDX:NIFTY instead of falling back to synthetic US equity", async () => {
  resetGatewayCache();
  let seenUrl = "";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("v1/option-chain")) {
      seenUrl = u;
      return new Response(
        JSON.stringify({ ...gatewayChainBody(10), underlying: "IDX:NIFTY", broker: "dhan" }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  const got = await generateOptionsChain("NIFTY", undefined, 8);
  assert.ok(seenUrl.includes("/v1/option-chain/IDX%3ANIFTY"), `expected IDX:NIFTY url, got ${seenUrl}`);
  assert.equal(got.source, "gateway_dhan");
  assert.equal(got.market, "in_equity");
  assert.equal(got.data.calls.length, 8);
});

test("zero-filled quotes read as no market, not as a free option", async () => {
  resetGatewayCache();
  const body = gatewayChainBody(10);
  const dead = {
    strike: "1240",
    ce: { instrument_id: "NSE:CE1240", lot_size: 500, leg: { ltp: 0, bid: 0, ask: 0, oi: 900, volume: 0, iv: 0 } },
    pe: leg("NSE:PE1240"),
  };
  body.strikes = body.strikes.map((s) => (s.strike === "1240" ? (dead as unknown as typeof s) : s));
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("v1/option-chain")) {
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (u.includes("gw.test")) return new Response(JSON.stringify({ error: {} }), { status: 503 });
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;
  const got = await generateOptionsChain("GWOPTXE.NS", undefined, 12);
  const strikes = got.data.calls.map((c: { strike: number }) => c.strike);
  assert.ok(!strikes.includes(1240), "the unquoted call side drops the strike");
});

test("non-Indian tokens never probe the broker chain", async () => {
  const calls = stub("ok");
  const got = await generateOptionsChain("BTC-USD");
  assert.equal(calls.chain, 0);
  assert.equal(got.market, "us_equity");
});

function chainStub(body: (expiry: string | null) => unknown) {
  resetGatewayCache();
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("v1/option-chain")) {
      calls.push(u);
      const expiry = new URL(u).searchParams.get("expiry");
      return new Response(JSON.stringify(body(expiry)), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (u.includes("gw.test")) return new Response(JSON.stringify({ error: {} }), { status: 503 });
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;
  return calls;
}

const JAN_2027 = Math.floor(Date.parse("2027-01-28") / 1000);

test("the expiry the caller picked is requested from the gateway", async () => {
  const calls = chainStub((expiry) => ({ ...gatewayChainBody(30), expiry: expiry ?? "2026-12-25" }));
  const got = await generateOptionsChain("GWOPTXF.NS", JAN_2027, 8);
  assert.ok(calls[0].includes("expiry=2027-01-28"), calls[0]);
  assert.match(got.source, /^gateway/);
  assert.equal(got.data.expiration, JAN_2027);
});

test("a ladder for some other expiry is not relabelled as the requested one", async () => {
  chainStub(() => ({ ...gatewayChainBody(30), expiry: "2026-12-25" }));
  const got = await generateOptionsChain("GWOPTXG.NS", JAN_2027, 8);
  assert.ok(!String(got.source).startsWith("gateway"), "must fall through to the BSM ladder");
});

test("an off-midnight expiry epoch still labels the ladder it asked for", async () => {
  // A caller may hold the same expiry day as a mid-day epoch (a demo list, a
  // stored draft). The gateway ladder is that date, so the rows must carry
  // that date — not the first expiry the broker happens to list.
  const calls = chainStub((expiry) => ({ ...gatewayChainBody(30), expiry: expiry ?? "2026-12-25" }));
  const got = await generateOptionsChain("GWOPTXI.NS", JAN_2027 + 43_200, 8);
  assert.ok(calls[0].includes("expiry=2027-01-28"), calls[0]);
  assert.match(got.source, /^gateway/);
  assert.equal(got.data.expiration, JAN_2027);
  assert.equal(got.data.calls[0].expiration, JAN_2027);
});

test("a one-sided quote prices at the side that exists", async () => {
  const body = gatewayChainBody(10);
  body.strikes = body.strikes.map((s) =>
    s.strike === "1240" ? { ...s, ce: { ...s.ce, leg: { ...leg("x").leg, ltp: 0, ask: 0, bid: 44 } } } : s,
  );
  chainStub(() => body);
  const got = await generateOptionsChain("GWOPTXH.NS", undefined, 12);
  const row = got.data.calls.find((c: { strike: number }) => c.strike === 1240);
  assert.ok(row, "a bid-only strike is still a quoted row");
  assert.equal(row.last_price, 44);
  assert.equal(row.bid, 44);
  assert.equal(row.ask, null);
});
