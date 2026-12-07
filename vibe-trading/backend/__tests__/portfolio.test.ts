/**
 * Part 2 — the Portfolio page's real broker snapshot.
 *
 * The gateway `/v1/portfolio` contract from the app brief is mocked at the
 * fetch layer (same stub style as gateway.test.ts); nothing here calls the
 * live gateway.
 */
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { configuredBrokers, getBrokerPortfolio, resetPortfolioCache } from "../services/portfolio.ts";

const realFetch = globalThis.fetch;
const realBrokersEnv = process.env.GATEWAY_BROKERS;
let calls: string[] = [];

function stubFetch(handler: (url: string) => unknown) {
  calls = [];
  globalThis.fetch = (async (url: unknown) => {
    const u = String(url);
    calls.push(u);
    return handler(u) as Response;
  }) as typeof fetch;
}

function jsonResponse(body: unknown, ok = true, status = ok ? 200 : 503) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );
}

/** The brief's contract example, plus an unpriced holding with a null instrument. */
const PORTFOLIO_BODY = {
  ts: 1733290000000,
  brokers: [
    {
      broker: "upstox",
      currency: "INR",
      account: { balance: 123456.75, equity: 150000.0, margin: 26000.25 },
      holdings: [
        {
          instrument: "NSE:RELIANCE",
          symbol: "RELIANCE",
          name: "Reliance Industries",
          quantity: 10,
          avg_price: 2412.5,
          ltp: 2450.0,
          market_value: 24500.0,
          unrealized_pnl: 375.0,
          pnl_pct: 1.55,
          priced: true,
        },
        {
          instrument: null,
          symbol: "UNPRICED",
          name: "Unpriced Name",
          quantity: 5,
          avg_price: 100.0,
          ltp: null,
          market_value: null,
          unrealized_pnl: null,
          pnl_pct: null,
          priced: false,
        },
      ],
      positions: [
        {
          instrument: "NFO:NIFTY:26DEC:2450:CE",
          symbol: "NIFTY",
          name: "NIFTY 2450 CE 26 DEC",
          quantity: -75,
          avg_price: 120.5,
          ltp: 110.0,
          market_value: -8250.0,
          unrealized_pnl: 787.5,
          pnl_pct: 8.67,
          priced: true,
        },
      ],
    },
    { broker: "dhan", error: "AuthenticationError" },
  ],
};

beforeEach(() => {
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.GATEWAY_API_KEY;
  process.env.GATEWAY_BROKERS = "upstox,dhan";
  resetGatewayCache();
  resetPortfolioCache();
});

afterEach(() => {
  globalThis.fetch = realFetch;
  if (realBrokersEnv === undefined) delete process.env.GATEWAY_BROKERS;
  else process.env.GATEWAY_BROKERS = realBrokersEnv;
});

test("maps the contract: holdings vs positions, signed quantity, unpriced rows, INR-only totals", async () => {
  stubFetch(() => jsonResponse(PORTFOLIO_BODY));
  const snap = await getBrokerPortfolio();

  assert.deepEqual(calls, ["http://gw.test/v1/portfolio"]);
  assert.equal(snap.display_currency, "INR");
  assert.equal(snap.fx, null);
  // Totals are INR; the legacy USD keys stay in the shape but are null.
  assert.equal(snap.totals.usd, null);
  assert.equal(snap.totals.cny, null);
  assert.equal(snap.totals.inr, 150000);
  assert.equal(snap.created_at, new Date(1733290000000).toISOString());
  // One account per broker; the failed broker makes the snapshot incomplete.
  assert.equal(snap.accounts.length, 2);
  assert.equal(snap.complete, false);

  const upstox = snap.accounts[0];
  assert.equal(upstox.status, "ok");
  assert.deepEqual(upstox.broker_account, { balance: 123456.75, equity: 150000, margin: 26000.25 });
  assert.equal(upstox.total_inr, 150000);
  assert.equal(upstox.position_count, 3);
  assert.equal(upstox.unpriced_position_count, 1);

  assert.equal(snap.positions.length, 3);
  const holding = snap.positions.find((p) => p.symbol === "RELIANCE");
  assert.equal(holding?.position_kind, "holding");
  assert.equal(holding?.market_value, 24500);
  assert.equal(holding?.unrealized_pnl, 375);
  assert.equal(holding?.pnl_pct, 1.55);
  assert.equal(holding?.market_value_usd, null);
  assert.equal(holding?.market_value_cny, null);
  assert.equal(holding?.instrument, "NSE:RELIANCE");
  assert.equal(holding?.market, "NSE");

  const fno = snap.positions.find((p) => p.symbol === "NIFTY");
  assert.equal(fno?.position_kind, "position");
  assert.equal(fno?.quantity, -75, "F&O quantity stays signed");
  assert.equal(fno?.market, "NFO");

  const unpriced = snap.positions.find((p) => p.symbol === "UNPRICED");
  assert.equal(unpriced?.priced, false);
  assert.equal(unpriced?.market_price, null);
  assert.equal(unpriced?.market_value, null);
  assert.equal(unpriced?.unrealized_pnl, null);
  assert.equal(unpriced?.pnl_pct, null);
  assert.equal(unpriced?.instrument, null);
});

test("a row whose instrument maps to no listing renders as an em dash, not a crash", async () => {
  // `gateway/src/tradex_gateway/portfolio.py` writes
  // `"symbol": getattr(instrument, "symbol", None)` for a position whose
  // instrument does not map, so both `symbol` and `instrument` can arrive null.
  // `mapRow`'s `row.symbol || row.instrument || "—"` fallback is the only thing
  // standing between that response and a TypeError on the page.
  stubFetch(() =>
    jsonResponse({
      ts: 1733290000000,
      brokers: [
        {
          broker: "upstox",
          currency: "INR",
          account: { balance: 100000, equity: 100000, margin: null },
          holdings: [
            {
              instrument: null,
              symbol: null,
              name: null,
              quantity: 1,
              avg_price: null,
              ltp: null,
              market_value: null,
              unrealized_pnl: null,
              pnl_pct: null,
              priced: false,
            },
          ],
          positions: [],
        },
      ],
    }),
  );
  const snap = await getBrokerPortfolio();

  assert.equal(snap.positions.length, 1);
  assert.equal(snap.positions[0]?.symbol, "—");
  assert.equal(snap.positions[0]?.name, "—", "the name falls back to the same dash");
  assert.equal(snap.positions[0]?.instrument, null);
});

test("a negative HOLDING quantity survives the mapping with its sign", async () => {
  // The Holdings table (signed=false) must render the minus the broker sent —
  // the CSV export already writes it verbatim, so the snapshot has to carry it.
  stubFetch(() =>
    jsonResponse({
      ts: 1733290000000,
      brokers: [
        {
          broker: "upstox",
          currency: "INR",
          account: { balance: 100000, equity: 100000, margin: null },
          holdings: [
            {
              instrument: "NSE:BANKBARODA",
              symbol: "BANKBARODA",
              name: "Bank of Baroda",
              quantity: -10,
              avg_price: 240,
              ltp: 250,
              market_value: -2500,
              unrealized_pnl: -100,
              pnl_pct: -4.17,
              priced: true,
            },
          ],
          positions: [],
        },
      ],
    }),
  );
  const snap = await getBrokerPortfolio();
  assert.equal(snap.positions.length, 1);
  assert.equal(snap.positions[0]?.position_kind, "holding");
  assert.equal(snap.positions[0]?.quantity, -10, "a short holding keeps its minus sign");
});

test("a broker error entry becomes an error account carrying the class name", async () => {
  stubFetch(() => jsonResponse(PORTFOLIO_BODY));
  const snap = await getBrokerPortfolio();
  const dhan = snap.accounts.find((a) => a.broker === "dhan");
  assert.equal(dhan?.status, "error");
  assert.equal(dhan?.error_code, "AuthenticationError");
  assert.equal(dhan?.total_inr, null);
  assert.equal(dhan?.position_count, 0);
  // The failed broker contributes no rows anywhere in the snapshot.
  assert.equal(snap.positions.filter((p) => p.broker === "dhan").length, 0);
});

test("gateway down: every configured broker is an error account with no rows, never sample data", async () => {
  stubFetch(() => Promise.reject(new Error("ECONNREFUSED")));
  const snap = await getBrokerPortfolio();
  assert.deepEqual(
    snap.accounts.map((a) => a.broker).sort(),
    configuredBrokers().slice().sort(),
  );
  assert.ok(snap.accounts.length > 0);
  assert.ok(snap.accounts.every((a) => a.status === "error"));
  assert.equal(snap.accounts[0]?.error_code, "gateway_unreachable");
  assert.match(snap.accounts[0]?.error ?? "", /could not be reached/);
  assert.equal(snap.positions.length, 0);
  // Nothing is known, so nothing is totalled: 0 here would print "₹0" as a real
  // net worth next to the error accounts.
  assert.equal(snap.totals.inr, null);
  assert.equal(snap.totals.display, null);
  assert.equal(snap.complete, false);
  assert.ok(snap.warnings.length > 0);
});

test("a 404 from a reachable gateway is labelled a missing endpoint, not an outage", async () => {
  // Live-found before the portfolio endpoint merged: the gateway answered
  // 404 and the page still said "could not be reached".
  stubFetch(() => jsonResponse({ detail: "Not Found" }, false, 404));
  const snap = await getBrokerPortfolio();
  assert.ok(snap.accounts.length > 0);
  assert.ok(snap.accounts.every((a) => a.status === "error"));
  assert.ok(snap.accounts.every((a) => a.error_code === "gateway_endpoint_missing"));
  assert.match(snap.accounts[0]?.error ?? "", /reachable but does not serve \/v1\/portfolio/);
  assert.ok(!/could not be reached/.test(snap.accounts[0]?.error ?? ""), "no false outage claim");
  assert.ok(snap.warnings.some((w) => /does not serve \/v1\/portfolio/.test(w)));
});

test("a reachable gateway with an unreadable portfolio body is not called an outage either", async () => {
  stubFetch(() => jsonResponse({ ts: 1, not_brokers: true }));
  const snap = await getBrokerPortfolio();
  assert.ok(snap.accounts.length > 0);
  assert.ok(snap.accounts.every((a) => a.error_code === "gateway_no_portfolio"));
  assert.match(snap.accounts[0]?.error ?? "", /did not return a readable portfolio/);
});

test("gateway down after a successful read reports that response's brokers", async () => {
  stubFetch(() => jsonResponse({ ts: 1, brokers: [{ broker: "kite", error: "TokenExpired" }] }));
  await getBrokerPortfolio();
  stubFetch(() => Promise.reject(new Error("ECONNREFUSED")));
  const snap = await getBrokerPortfolio({ forceRefresh: true });
  assert.deepEqual(snap.accounts.map((a) => a.broker), ["kite"]);
  assert.ok(snap.accounts.every((a) => a.status === "error"));
  assert.equal(snap.positions.length, 0);
});

test("the loader caches for 60 s and forceRefresh reaches the gateway again", async () => {
  stubFetch(() => jsonResponse(PORTFOLIO_BODY));
  await getBrokerPortfolio();
  await getBrokerPortfolio();
  assert.equal(calls.length, 1, "second call within the window is served from the cache");
  await getBrokerPortfolio({ forceRefresh: true });
  assert.equal(calls.length, 2, "forceRefresh bypasses the cache");
});

test("concurrent callers share a single gateway read", async () => {
  stubFetch(() => jsonResponse(PORTFOLIO_BODY));
  const [a, b] = await Promise.all([getBrokerPortfolio(), getBrokerPortfolio()]);
  assert.equal(calls.length, 1);
  assert.equal(a.snapshot_id, b.snapshot_id);
});

test("a snapshot with no priced row and no account figures has no total, not a ₹0 one", async () => {
  stubFetch(() =>
    jsonResponse({
      ts: 1733290000000,
      brokers: [
        {
          broker: "upstox",
          currency: "INR",
          // Contract-legal: the account line exists but carries no numbers.
          account: { balance: null, equity: null, margin: null },
          holdings: [
            {
              instrument: "NSE:UNPRICED",
              symbol: "UNPRICED",
              name: "Unpriced Name",
              quantity: 5,
              avg_price: 100,
              ltp: null,
              market_value: null,
              unrealized_pnl: null,
              pnl_pct: null,
              priced: false,
            },
          ],
          positions: [],
        },
      ],
    }),
  );
  const snap = await getBrokerPortfolio();

  assert.equal(snap.accounts[0]?.status, "ok", "the read itself succeeded");
  assert.equal(snap.accounts[0]?.total_inr, null);
  assert.equal(snap.accounts[0]?.total_display, null);
  assert.equal(snap.accounts[0]?.unpriced_position_count, 1);
  assert.equal(snap.totals.inr, null, "the page renders — instead of Total assets (INR) ₹0");
  assert.equal(snap.totals.display, null);
  assert.equal(snap.positions.length, 1, "the holding is still listed, just unpriced");
});

test("with no equity the total is balance plus priced value, and priced rows alone when balance is missing", async () => {
  const priced = {
    instrument: "NSE:RELIANCE",
    symbol: "RELIANCE",
    name: "Reliance Industries",
    quantity: 10,
    avg_price: 2412.5,
    ltp: 2450,
    market_value: 24500,
    unrealized_pnl: 375,
    pnl_pct: 1.55,
    priced: true,
  };
  stubFetch(() =>
    jsonResponse({
      ts: 1733290000000,
      brokers: [
        {
          broker: "upstox",
          currency: "INR",
          account: { balance: 100000, equity: null, margin: null },
          holdings: [priced],
          positions: [],
        },
      ],
    }),
  );
  const withBalance = await getBrokerPortfolio();
  assert.equal(withBalance.accounts[0]?.total_inr, 124500, "cash + priced holdings");
  assert.equal(withBalance.totals.inr, 124500);

  stubFetch(() =>
    jsonResponse({
      ts: 1733290000000,
      brokers: [
        {
          broker: "upstox",
          currency: "INR",
          account: { balance: null, equity: null, margin: null },
          holdings: [priced],
          positions: [],
        },
      ],
    }),
  );
  const pricedOnly = await getBrokerPortfolio({ forceRefresh: true });
  assert.equal(pricedOnly.accounts[0]?.total_inr, 24500, "the holdings alone are still a known total");
  assert.equal(pricedOnly.totals.inr, 24500);
});
