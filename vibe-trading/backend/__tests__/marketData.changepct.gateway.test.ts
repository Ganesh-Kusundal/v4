import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import {
  buildIndianCandidateFromMarket,
  getGatewayQuoteSummary,
  getIndianIntradayScreener,
} from "../services/marketData.ts";

process.env.GATEWAY_URL = "http://gw.test";
const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

/**
 * Gateway daily candles, stamped at IST session midnight so the bar label is the
 * session date. Closes run `3950 + i` from `startDay` onward, so a 9-bar series
 * starting 2026-11-02 ends 2026-11-10 on close 3958.
 */
function historyBars(days: number, opts: { startDay?: number; closesFrom?: number } = {}) {
  const startDay = opts.startDay ?? 2;
  const closesFrom = opts.closesFrom ?? 3950;
  return Array.from({ length: days }, (_, i) => ({
    t: Date.UTC(2026, 10, startDay - 1 + i, 18, 30),
    o: closesFrom - 10 + i,
    h: closesFrom + 10 + i,
    l: closesFrom - 20 + i,
    c: closesFrom + i,
    v: 1_000_000,
  }));
}

// Broker candles: closes 1001..1020 against opens 1005..1024, so a series-derived
// day change is 1 point and the gap is 5.
const HISTORY_BARS = Array.from({ length: 20 }, (_, k) => ({
  t: Date.UTC(2026, 10, 2 + k, 18, 30),
  o: 1005 + k,
  h: 1030 + k,
  l: 990 + k,
  c: 1001 + k,
  v: 2_000_000,
}));

// 2026-11-11 in IST terms: the stamp that dates the quote card's session.
const SESSION_TS = Date.UTC(2026, 10, 10, 18, 30);

function quoteBody(extra: Record<string, unknown> = {}) {
  return {
    instrument: "NSE:CHGCO",
    ltp: 4100.5,
    bid: 4100,
    ask: 4101,
    volume: 123456,
    oi: null,
    prev_close: 4000,
    ohlc: { open: 4010, high: 4125, low: 4005, close: 4100.5 },
    ts: SESSION_TS,
    broker: "upstox",
    ...extra,
  };
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/**
 * Routes by instrument id: `/v1/quote/<id>` and `/v1/history/<id>`. `history`
 * may be a single payload or a per-id map. A request outside the gateway is
 * counted so a direct feed read cannot come back.
 */
function stub(routes: {
  quote?: unknown;
  history?: unknown;
  historyDays?: number;
  historyStartDay?: number;
}) {
  resetGatewayCache();
  const calls = { quote: 0, history: 0, direct: 0, quoteIds: [] as string[], historyIds: [] as string[] };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/quote/")) {
      calls.quote += 1;
      calls.quoteIds.push(decodeURIComponent(u.split("/v1/quote/")[1] ?? ""));
      return routes.quote === undefined
        ? jsonRes({ error: { code: "no_healthy_broker", message: "cooling", retryable: true } }, 503)
        : jsonRes(routes.quote);
    }
    if (u.includes("gw.test/v1/history/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "");
      calls.history += 1;
      calls.historyIds.push(id);
      const body =
        routes.history ??
        {
          instrument: id,
          timeframe: "1d",
          source: "gateway",
          bars: historyBars(routes.historyDays ?? 10, { startDay: routes.historyStartDay ?? 2 }),
          coverage: { from: "x", to: "y", requested: 10, returned: 10, complete: true },
        };
      return jsonRes(body);
    }
    if (u.includes("gw.test")) return jsonRes({ error: { code: "capability_not_supported", message: "off" } }, 501);
    calls.direct += 1;
    return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
  }) as typeof fetch;
  return calls;
}

test("the quote card prices the day move with the broker's own prev close", async () => {
  const calls = stub({ quote: quoteBody({ prev_close: 4000 }) });
  const got = await getGatewayQuoteSummary("CHGCO", "IN");
  assert.equal(got.last, 4100.5);
  // (4100.5 - 4000) / 4000 — no feed close anywhere in the number.
  assert.equal(got.change_1d_pct, 2.51);
  assert.equal(calls.direct, 0);
});

test("a null prev close takes the day change from the previous daily bar", async () => {
  // The series ends 2026-11-10 while the quote belongs to 2026-11-11, so the
  // newest bar *is* the previous close.
  const calls = stub({ quote: quoteBody({ prev_close: null }), historyDays: 9 });
  const got = await getGatewayQuoteSummary("CHGBARS", "IN");
  assert.equal(got.as_of, "2026-11-11");
  assert.equal(got.change_1d_pct, 3.6); // (4100.5 - 3958) / 3958
  assert.equal(calls.quote, 1);
  assert.equal(calls.direct, 0);
});

test("spec 0006 AC-1: a quote stamp day with no bar never becomes the session day", async () => {
  // Every bar of the series is stamped after the quote's session, so the stamp
  // day (2026-11-11) has no bar and cannot be the session day. The newest bar
  // day (2026-11-19) prices the move against the bar before it (3956).
  const calls = stub({ quote: quoteBody({ prev_close: null }), historyDays: 8, historyStartDay: 12 });
  const got = await getGatewayQuoteSummary("CHGOPEN", "IN");
  assert.equal(got.as_of, "2026-11-19");
  assert.equal(got.change_1d_pct, 3.65); // (4100.5 - 3956) / 3956
  assert.equal(calls.direct, 0);
});

test("an index quote has no prev close and takes its change from the series", async () => {
  resetGatewayCache();
  const calls = stub({ quote: quoteBody({ instrument: "IDX:NIFTY", prev_close: null }), historyDays: 9 });
  const got = await getGatewayQuoteSummary("NIFTY", "IN");
  assert.deepEqual(calls.historyIds, ["IDX:NIFTY"]);
  assert.deepEqual(calls.quoteIds, ["IDX:NIFTY"]);
  assert.equal(got.source, "gateway");
  assert.equal(got.change_1d_pct, 3.6); // (4100.5 - 3958) / 3958
  assert.equal(calls.direct, 0);
});

test("a quote failure leaves the day change on the series, computed across two bars", async () => {
  const calls = stub({ historyDays: 10 });
  const got = await getGatewayQuoteSummary("CHGDOWN", "IN");
  assert.equal(got.source, "gateway");
  assert.equal(got.last, 3959);
  assert.equal(got.change_1d_pct, 0.03); // (3959 - 3958) / 3958
  // Both ids are asked; neither reaches a feed.
  assert.deepEqual(calls.quoteIds, ["NSE:CHGDOWN", "YH:CHGDOWN.NS"]);
  assert.equal(calls.direct, 0);
});

test("the candidate takes price, change and gap from the broker quote alone", async () => {
  stub({
    quote: {
      ...quoteBody({ instrument: "NSE:CHGCAND" }),
      ltp: 1100,
      prev_close: 1000,
      ohlc: { open: 1050, high: 1120, low: 1040, close: 1100 },
    },
    history: { instrument: "NSE:CHGCAND", timeframe: "1d", source: "gateway", bars: HISTORY_BARS },
  });
  const got = await buildIndianCandidateFromMarket("CHGCAND.NS");
  assert.equal(got.currentPrice, 1100);
  assert.equal(got.dayChangePct, 10); // (1100 - 1000) / 1000, not the series' 0.1
  assert.equal(got.gapPct, 5); // (1050 - 1000) / 1000
});

test("a candidate with no broker prev close stays on its series", async () => {
  stub({
    quote: { ...quoteBody({ instrument: "NSE:CHGCAND2" }), prev_close: null },
    history: { instrument: "NSE:CHGCAND2", timeframe: "1d", source: "gateway", bars: HISTORY_BARS },
  });
  const got = await buildIndianCandidateFromMarket("CHGCAND2.NS");
  // Without a prev close the quote is not usable at all: price and change stay
  // on the series rather than mixing an LTP with a series close.
  assert.equal(got.currentPrice, 1020);
  assert.equal(got.dayChangePct, 0.1); // (1020 - 1019) / 1019
  assert.equal(got.gapPct, 0.49); // (1024 - 1019) / 1019
});

test("a candidate whose quote is unavailable keeps the series too", async () => {
  const calls = stub({
    history: { instrument: "NSE:CHGCAND3", timeframe: "1d", source: "gateway", bars: HISTORY_BARS },
  });
  const got = await buildIndianCandidateFromMarket("CHGCAND3.NS");
  assert.equal(calls.quote >= 1, true);
  assert.equal(got.currentPrice, 1020);
  assert.equal(got.dayChangePct, 0.1);
  assert.equal(calls.direct, 0);
});

test("the screener benchmarks take their day change from the session-aware summary rule", async () => {
  // Gateway history: ten bars, closes 3950..3959 (sessions 2026-11-03..11-12).
  // The benchmark's day change is measured against the close of the session
  // before the newest bar — 3958 — and the summary interface carries
  // `changePct: number | null`, so a series with no earlier session renders "—"
  // instead of a fabricated "+0.00%". The null branch itself is the shared
  // `dayBaselinePct` rule, proven in marketData.heatmap.gateway.test.ts.
  stub({ historyDays: 10 });
  const got = await getIndianIntradayScreener();
  assert.equal(got.benchmarks.nifty50.last, 3959);
  assert.equal(got.benchmarks.nifty50.changePct, 0.03); // (3959 - 3958) / 3958
  assert.equal(got.benchmarks.sensex.changePct, 0.03);
});

test("spec 0006 AC-1: a Sunday quote stamp never moves the quote-summary session day", async () => {
  // Series ends Friday 2026-12-04; the quote is stamped Sunday 2026-12-06 with
  // prev_close null and a fresh ltp. The session day must stay Friday and the
  // move must be the Friday move against Thursday, never a Sunday flat zero.
  // historyBars stamps each bar at 18:30 UTC (= IST session midnight next day),
  // so 9 bars starting day 26 land 2026-11-27 .. 2026-12-05 only if the 18:30Z
  // stamp reads as the next IST date; instead build an explicit Friday series.
  // Five bars so the gateway series loader adopts the fixture (>= 5 bars).
  // Stamps are IST session midnights: 18:30 UTC reads as the next IST date.
  const fridaySeries = {
    instrument: "NSE:CHGSUN",
    timeframe: "1d",
    source: "gateway",
    bars: [
      { t: Date.UTC(2026, 10, 29, 18, 30), o: 3950, h: 3970, l: 3940, c: 3960, v: 1_000_000 }, // Mon 2026-11-30 IST
      { t: Date.UTC(2026, 10, 30, 18, 30), o: 3970, h: 3990, l: 3960, c: 3980, v: 1_000_000 }, // Tue 2026-12-01 IST
      { t: Date.UTC(2026, 11, 1, 18, 30), o: 3980, h: 4000, l: 3970, c: 3990, v: 1_000_000 }, // Wed 2026-12-02 IST
      { t: Date.UTC(2026, 11, 2, 18, 30), o: 3990, h: 4010, l: 3980, c: 4000, v: 1_000_000 }, // Thu 2026-12-03 IST
      { t: Date.UTC(2026, 11, 3, 18, 30), o: 4005, h: 4030, l: 3995, c: 4020, v: 1_000_000 }, // Fri 2026-12-04 IST
    ],
    coverage: { from: "x", to: "y", requested: 5, returned: 5, complete: true },
  };
  const sundayTs = Date.UTC(2026, 11, 6, 4, 0, 0); // Sunday 09:30 IST
  stub({
    quote: quoteBody({ instrument: "NSE:CHGSUN", ltp: 4020, prev_close: null, ts: sundayTs, ohlc: { open: 4020, high: 4020, low: 4020, close: 4020 } }),
    history: fridaySeries,
  });
  const got = await getGatewayQuoteSummary("CHGSUN", "IN");
  assert.equal(got.as_of, "2026-12-04");
  assert.equal(got.change_1d_pct, 0.5); // (4020 - 4000) / 4000
});
