import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import {
  gatewayDepth,
  gatewayFailureMessage,
  gatewayFundamentals,
  gatewayHistory,
  gatewayNews,
  gatewayOptionChain,
  gatewayQuote,
  gatewayQuoteById,
  gatewaySymbol,
  NEGATIVE_MISS_TTL_MS,
  resetGatewayCache,
  YAHOO_UNAVAILABLE_MESSAGE,
  type GatewayCallOutcome,
} from "../services/gateway.ts";

type StubCall = { url: string; headers: Record<string, string> };

const realFetch = globalThis.fetch;

function stubFetch(
  handler: (
    url: string,
    init?: { headers?: Record<string, string>; signal?: AbortSignal },
  ) => Promise<unknown>,
): { calls: StubCall[] } {
  const calls: StubCall[] = [];
  globalThis.fetch = (async (url: unknown, init?: { headers?: Record<string, string>; signal?: AbortSignal }) => {
    const u = String(url);
    calls.push({ url: u, headers: init?.headers ?? {} });
    return (await handler(u, init)) as Response;
  }) as typeof fetch;
  return { calls };
}

afterEach(() => {
  globalThis.fetch = realFetch;
});

function jsonResponse(body: unknown, ok = true, status = ok ? 200 : 503) {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    }),
  );
}

const QUOTE_BODY = {
  instrument: "NSE:TCS",
  ltp: 4100.5,
  bid: 4100,
  ask: 4101,
  volume: 123456,
  oi: null,
  ohlc: { open: 4050, high: 4125, low: 4040, close: 4100.5 },
  ts: 1764_000_000_000,
  broker: "upstox",
};

test("gatewaySymbol maps Indian symbols and skips the rest", () => {
  assert.equal(gatewaySymbol("TCS"), "NSE:TCS");
  assert.equal(gatewaySymbol("tcs.ns"), "NSE:TCS");
  assert.equal(gatewaySymbol("INFY.BO"), "BSE:INFY");
  assert.equal(gatewaySymbol("NSE:RELIANCE"), "NSE:RELIANCE");
  assert.equal(gatewaySymbol("NIFTY26DEC25000CE"), "NSE:NIFTY26DEC25000CE");
  assert.equal(gatewaySymbol("^NSEI"), null);
  assert.equal(gatewaySymbol("BRK.B"), null);
  assert.equal(gatewaySymbol("BTC-USD"), null);
  assert.equal(gatewaySymbol(""), null);
});

test("gatewayQuote hits /v1/quote with encoded id and returns the payload", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.GATEWAY_API_KEY;
  resetGatewayCache();
  const stub = stubFetch(() => jsonResponse(QUOTE_BODY));
  const got = await gatewayQuote("TCS");
  assert.equal(got?.ltp, 4100.5);
  assert.equal(got?.broker, "upstox");
  assert.equal(stub.calls[0].url, "http://gw.test/v1/quote/NSE%3ATCS");
  assert.equal(stub.calls[0].headers["x-api-key"], undefined);
});

test("gatewayQuote sends x-api-key when GATEWAY_API_KEY is set", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.GATEWAY_API_KEY = "secret";
  resetGatewayCache();
  const stub = stubFetch(() => jsonResponse(QUOTE_BODY));
  await gatewayQuote("INFY");
  assert.equal(stub.calls[0].headers["x-api-key"], "secret");
});

test("gatewayQuote returns null on the gateway error envelope", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse({ error: { code: "no_healthy_broker", message: "cooling", retryable: true } }, false, 503),
  );
  assert.equal(await gatewayQuote("TCS"), null);
});

test("gatewayQuote returns null on network failure (timeout included)", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() => Promise.reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
  assert.equal(await gatewayQuote("TCS"), null);
});

test("gatewayQuote skips fetch for index-shaped tokens, probes and nulls for US tickers", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  let calls = 0;
  stubFetch(() => {
    calls += 1;
    return jsonResponse({ error: { code: "instrument_not_found", message: "unknown", retryable: false } }, false, 404);
  });
  // ^NSEI / BTC-USD never reach the gateway at all
  assert.equal(await gatewayQuote("^NSEI"), null);
  assert.equal(await gatewayQuote("BTC-USD"), null);
  assert.equal(calls, 0);
  // bare alpha tickers probe the gateway; a 404 envelope degrades to null (Yahoo fallback)
  assert.equal(await gatewayQuote("AAPL"), null);
  assert.equal(calls, 1);
});

test("gwFetch caches per TTL: second quote call within window is one fetch", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch(() => jsonResponse(QUOTE_BODY));
  await gatewayQuote("TCS");
  await gatewayQuote("TCS");
  assert.equal(stub.calls.length, 1);
});

test("gatewayHistory maps bars with epoch-ms t and coverage passthrough", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse({
      instrument: "NSE:TCS",
      timeframe: "1d",
      source: "upstox",
      broker: "upstox",
      bars: [
        { t: 1764000000000, o: 4000, h: 4100, l: 3990, c: 4050, v: 100 },
        { t: 1764086400000, o: 4050, h: 4120, l: 4040, c: 4100, v: 120 },
      ],
      coverage: { from: "x", to: "y", requested: 2, returned: 2, complete: true },
    }),
  );
  const got = await gatewayHistory("TCS", "1d");
  assert.equal(got?.bars.length, 2);
  assert.equal(got?.bars[0].t, 1764000000000);
  assert.equal(got?.coverage.complete, true);
  assert.equal(got?.coverage.returned, 2);
});

test("gatewayNews builds instruments csv and requires an items array", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch(() =>
    jsonResponse({ items: [{ heading: "h", summary: "s", article_link: "u", published_time: 1 }], broker: "upstox" }),
  );
  const got = await gatewayNews(["TCS", "INFY"]);
  assert.equal(got?.items[0].heading, "h");
  assert.ok(stub.calls[0].url.includes("instruments=NSE%3ATCS%2CNSE%3AINFY"));
});

test("gatewayNews maps a Yahoo-shaped symbol to a YH: id instead of dropping it", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch(() => jsonResponse({ items: [], broker: "yahoo" }));
  const got = await gatewayNews(["^GSPC", "BTC-USD"]);
  assert.deepEqual(got?.items, []);
  assert.ok(stub.calls[0].url.includes("instruments=YH%3A%5EGSPC%2CYH%3ABTC-USD"));
});

test("gatewayNews passes explicit YH: ids through, deduped, one page size", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch(() => jsonResponse({ items: [{ heading: "h", article_link: "https://n.test/1" }], broker: "yahoo" }));
  const got = await gatewayNews(["YH:^NSEI", "YH:RELIANCE.NS", "YH:RELIANCE.NS", "YH:CL=F"], 5);
  assert.equal(got?.items.length, 1);
  assert.ok(
    stub.calls[0].url.includes("instruments=YH%3A%5ENSEI%2CYH%3ARELIANCE.NS%2CYH%3ACL%3DF"),
    `unexpected instruments: ${stub.calls[0].url}`,
  );
  assert.ok(stub.calls[0].url.includes("page_size=5"));
});

test("gatewayFundamentals requires a fields object, drops error shapes", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse({ instrument: "NSE:TCS", as_of: "2026-11-27", source: "nse", fields: { sector: "Technology" }, coverage: {}, degraded: false, cached: false }),
  );
  const got = await gatewayFundamentals("TCS");
  assert.equal(got?.fields.sector, "Technology");
  assert.equal(got?.as_of, "2026-11-27");
});

test("gatewayOptionChain requires strikes array", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse({ underlying: "NSE:NIFTY", expiry: "2026-12-24", expiries: ["2026-12-24"], reference_price: 25800, strikes: [{ strike: "25800", ce: {}, pe: {} }], broker: "dhan", cached: false }),
  );
  const got = await gatewayOptionChain("NIFTY");
  assert.equal(got?.strikes.length, 1);
});

test("gatewayDepth passes the broker book levels through", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse({ instrument: "NSE:TCS", requested_levels: 5, delivered_levels: 5, bids: [[4100, 10]], asks: [[4101, 5]], ts: 1, broker: "upstox", source: "upstox", degraded: false }),
  );
  const got = await gatewayDepth("TCS");
  assert.deepEqual(got?.bids[0], [4100, 10]);
});

// The gateway cools a capability after a read and answers 503 with retry_after.
// Re-probing on every UI poll keeps it cooling, so the miss itself is cached.
test("a cooled-down gateway miss is cached instead of re-probed", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch(() =>
    jsonResponse(
      { error: { code: "no_healthy_broker", message: "all quotes brokers are cooling down", retryable: true, retry_after: 12 } },
      false,
      503,
    ),
  );
  assert.equal(await gatewayQuote("TCS"), null);
  assert.equal(await gatewayQuote("TCS"), null);
  assert.equal(stub.calls.length, 1, "the second read must come from the negative cache");
});

test("a long broker cooldown is clamped so the next read can retry", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  let mode = "cooldown";
  const stub = stubFetch(() =>
    mode === "cooldown"
      ? jsonResponse({ error: { code: "broker_unavailable", message: "request timed out", retryable: true, retry_after: 3600 } }, false, 503)
      : jsonResponse(QUOTE_BODY),
  );
  assert.equal(await gatewayQuote("HDFCBANK"), null);
  mode = "warm";
  await new Promise((resolve) => setTimeout(resolve, NEGATIVE_MISS_TTL_MS + 20));
  assert.equal((await gatewayQuote("HDFCBANK"))?.ltp, 4100.5);
  assert.equal(stub.calls.length, 2);
});

test("a gateway that headers then stalls the body is cut off by its timeout", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  const stub = stubFetch((_url, init) =>
    Promise.resolve({
      ok: true,
      status: 200,
      text: () =>
        new Promise<string>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
        }),
    }),
  );
  const started = Date.now();
  assert.equal(await gatewayFundamentals("HANGCO", 150), null);
  assert.ok(Date.now() - started < 1500, "the read must not outlive its budget");
  assert.equal(await gatewayFundamentals("HANGCO", 150), null);
  assert.equal(stub.calls.length, 1, "the timed-out read is cached as a miss");
});

// A `YH:` read that 503s is Yahoo refusing, not the brokers: the gateway's own
// wording ("all quotes brokers failed") describes the broker chain and sends a
// reader who pinned Yahoo hunting for a broker outage. The client keeps the
// error envelope so the caller can say which source actually failed.
test("a refused gateway read reports its error code and message on the outcome", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.GATEWAY_API_KEY;
  resetGatewayCache();
  stubFetch(() =>
    jsonResponse(
      { error: { code: "no_healthy_broker", message: "all quotes brokers failed", retryable: true, retry_after: 9 } },
      false,
      503,
    ),
  );
  const outcome: GatewayCallOutcome = { reached: false };
  assert.equal(await gatewayQuoteById("YH:^NSEI", outcome), null);
  assert.equal(outcome.reached, true);
  assert.equal(outcome.status, 503);
  assert.equal(outcome.code, "no_healthy_broker");
  assert.equal(outcome.message, "all quotes brokers failed");

  // The refusal is cached for the cooldown; the replayed miss must still say who
  // refused, or the wording would regress to "no answer" mid-cooldown.
  const replayed: GatewayCallOutcome = { reached: false };
  assert.equal(await gatewayQuoteById("YH:^NSEI", replayed), null);
  assert.equal(replayed.code, "no_healthy_broker", "the cached miss keeps its error code");
});

test("a 200 answer carrying an error envelope is a refusal, not data", async () => {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  stubFetch(() => jsonResponse({ error: { code: "no_healthy_broker", message: "all news brokers failed" } }));
  const outcome: GatewayCallOutcome = { reached: false };
  assert.equal(await gatewayNews(["YH:^NSEI"], 5, outcome), null);
  assert.equal(outcome.code, "no_healthy_broker");
  assert.equal(outcome.message, "all news brokers failed");
});

test("a YH: refusal is blamed on Yahoo, a broker refusal on the gateway's own words", () => {
  const refused: GatewayCallOutcome = { reached: true, status: 503, code: "no_healthy_broker", message: "all quotes brokers failed" };

  assert.equal(gatewayFailureMessage("YH:^NSEI", refused), YAHOO_UNAVAILABLE_MESSAGE);
  assert.equal(gatewayFailureMessage("YH:USDINR=X", refused), "Yahoo is unavailable");
  assert.ok(
    !gatewayFailureMessage("YH:RELIANCE.NS", refused).toLowerCase().includes("broker"),
    "a proxied Yahoo id must not be reported as a broker failure",
  );

  // Broker-family ids keep the gateway's wording verbatim: the app does not
  // rewrite what the gateway says about its own broker chain.
  assert.equal(gatewayFailureMessage("NSE:TCS", refused), "all quotes brokers failed");
  assert.equal(gatewayFailureMessage("IDX:NIFTY", refused), "all quotes brokers failed");

  // A gateway that never answered is the gateway's problem even for a `YH:` id.
  assert.equal(
    gatewayFailureMessage("YH:^NSEI", { reached: false }),
    YAHOO_UNAVAILABLE_MESSAGE,
    "the id family still decides the source named",
  );
  assert.equal(gatewayFailureMessage("NSE:TCS", { reached: false }), "the TradeX gateway could not be reached");
  assert.equal(gatewayFailureMessage("NSE:TCS", { reached: true, status: 503 }), "the gateway did not answer this read");
});
