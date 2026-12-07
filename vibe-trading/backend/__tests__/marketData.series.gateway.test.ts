import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { loadMarketSeries, loadMarketSeriesByDateRange } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

// Broker candles are stamped at IST session midnight — 18:30 UTC the day before.
function gatewayBarsPayload(instrument: string, n: number) {
  const bars = [];
  let ts = Date.UTC(2026, 10, 3, 18, 30) / 1000;
  for (let i = 0; i < n; i++) {
    bars.push({ t: (ts + i * 86_400) * 1000, o: 400 + i, h: 410 + i, l: 395 + i, c: 405 + i, v: 1000 + i });
  }
  return {
    instrument,
    timeframe: "1d",
    source: "gateway",
    broker: "upstox",
    bars,
    coverage: { from: "x", to: "y", requested: n, returned: n, complete: true },
  };
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/**
 * Gateway stub that answers per instrument id, so a test can say "the broker leg
 * came back short but the proxied leg had bars". Any request that is not aimed at
 * the gateway is counted — the app has no direct feed read left to make.
 */
function stubGateway(
  mode: { broker?: "many" | "few" | "fail"; proxied?: "many" | "few" | "fail" } = {},
) {
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.CORE_API_URL;
  const calls = { broker: 0, proxied: 0, direct: 0, urls: [] as string[] };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (!u.includes("gw.test")) {
      calls.direct += 1;
      return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
    }
    calls.urls.push(u);
    const proxied = /\/v1\/history\/(YH|IDX)%3A/.test(u);
    const leg = proxied ? "proxied" : "broker";
    calls[leg] += 1;
    const m = mode[leg] ?? "many";
    if (m === "fail") {
      return jsonRes({ error: { code: "no_healthy_broker", message: "c", retryable: true } }, 503);
    }
    const instrument = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "x");
    return jsonRes(gatewayBarsPayload(instrument, m === "many" ? 12 : 2));
  }) as typeof fetch;
  return calls;
}

test("loadMarketSeries prefers broker gateway daily bars", async () => {
  resetGatewayCache();
  const calls = stubGateway();
  const got = await loadMarketSeries("BARCHARTX", 20);
  assert.equal(got.source, "gateway");
  assert.equal(got.bars.length, 12, "the whole answer is kept while it is inside the requested window");
  // an IST session-midnight stamp is that session's date, not the UTC day before
  assert.equal(got.bars[0].time, "2026-11-04");
  assert.equal(got.bars[1].time, "2026-11-05");
  assert.equal(got.bars[0].close, 405);
  assert.equal(calls.broker, 1);
  assert.equal(calls.proxied, 0, "a broker answer must not pay for the proxied leg");
  assert.equal(calls.direct, 0);
  // the gateway rejects bare dates ("timestamp must include a UTC offset")
  assert.ok(calls.urls[0].includes("T00%3A00%3A00%2B05%3A30"), calls.urls[0]);
});

test("a short broker window falls through to the proxied id and is labelled yahoo", async () => {
  resetGatewayCache();
  const calls = stubGateway({ broker: "few", proxied: "many" });
  const got = await loadMarketSeries("SHORTBARX", 10);
  assert.equal(got.source, "yahoo");
  assert.equal(calls.broker, 1);
  assert.equal(calls.proxied, 1);
  assert.ok(calls.urls[0].includes("NSE%3ASHORTBARX"), calls.urls[0]);
  assert.ok(calls.urls[1].includes("YH%3ASHORTBARX.NS"), calls.urls[1]);
  assert.ok(got.bars.length >= 5);
  assert.equal(calls.direct, 0);
});

test("both gateway ids failing ends on unavailable unless synthetic fallback is explicitly allowed", async () => {
  resetGatewayCache();
  const calls = stubGateway({ broker: "fail", proxied: "fail" });
  const got = await loadMarketSeries("FAILBARS", 10);
  assert.equal(got.source, "unavailable");
  assert.equal(got.bars.length, 0);
  assert.equal(calls.broker, 1);
  assert.equal(calls.proxied, 1);
  assert.equal(calls.direct, 0);

  // Explicit opt-in returns synthetic series without affecting subsequent non-synthetic reads
  const synth = await loadMarketSeries("FAILBARS", 10, { allowSyntheticFallback: true });
  assert.equal(synth.source, "local_sim");
  assert.ok(synth.bars.length >= 5);

  const normalAgain = await loadMarketSeries("FAILBARS", 10);
  assert.equal(normalAgain.source, "unavailable");
  assert.equal(normalAgain.bars.length, 0);
});

test("gateway + core fallback returns datalake bars when gateway fails for an Indian equity", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  process.env.CORE_API_URL = "http://core.test";
  const coreCalls: string[] = [];
  const baseSec = Math.floor(Date.UTC(2026, 10, 4, 0, 0) / 1000);
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("core.test/api/charts/history/")) {
      coreCalls.push(u);
      return jsonRes({
        symbol: "DLSTOCK",
        exchange: "NSE",
        interval: "1D",
        source: "datalake",
        bars: Array.from({ length: 8 }, (_, i) => ({
          time: baseSec + i * 86_400,
          open: 100 + i,
          high: 105 + i,
          low: 98 + i,
          close: 102 + i,
          volume: 25000,
        })),
      });
    }
    return jsonRes({ error: { code: "no_healthy_broker", message: "down" } }, 503);
  }) as typeof fetch;

  const got = await loadMarketSeries("DLSTOCK", 10);
  assert.equal(got.source, "datalake");
  assert.equal(got.bars.length, 8);
  assert.equal(coreCalls.length, 1);
  assert.ok(coreCalls[0].includes("NSE:DLSTOCK"), coreCalls[0]);
});

test("gateway history is the primary price read — nothing goes to a direct feed", async () => {
  resetGatewayCache();
  const calls = stubGateway({ broker: "fail", proxied: "few" });
  const got = await loadMarketSeriesByDateRange("NOWHEREX", "2026-11-01", "2026-11-25");
  assert.equal(got.source, "unavailable");
  assert.equal(got.bars.length, 0);
  assert.equal(calls.direct, 0);
});

test("a slow gateway warms the next read instead of stalling this one", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const gate = { release: null as ((value: Response) => void) | null };
  const pending = new Promise<Response>((resolve) => {
    gate.release = resolve;
  });
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    // The broker leg is the slow one; the proxied leg answers immediately with a
    // cooldown, so this read can only end on unavailable until the late reply lands.
    if (u.includes("/v1/history/NSE%3A")) return pending;
    return jsonRes({ error: { code: "no_healthy_broker", message: "c" } }, 503);
  }) as typeof fetch;

  const started = Date.now();
  const first = await loadMarketSeries("SLOWBARS", 20);
  assert.ok(Date.now() - started < 4000, "the chart must not wait out the gateway");
  assert.equal(first.source, "unavailable");
  assert.equal(first.bars.length, 0);

  gate.release?.(jsonRes(gatewayBarsPayload("NSE:SLOWBARS", 12)));
  await new Promise((resolve) => setTimeout(resolve, 50));
  const second = await loadMarketSeries("SLOWBARS", 20);
  assert.equal(second.source, "gateway");
  assert.equal(second.bars.length, 12);
});

test("unusable broker bars fall through instead of poisoning the chart", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const calls = { broker: 0, proxied: 0 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/v1/history/NSE%3A")) {
      calls.broker += 1;
      return jsonRes({
        instrument: "NSE:BADBARS",
        timeframe: "1d",
        source: "upstox",
        bars: Array.from({ length: 8 }, () => ({ t: "not-a-time", o: 0, h: 0, l: 0, c: 0, v: 0 })),
        coverage: { from: "x", to: "y", requested: 8, returned: 8, complete: true },
      });
    }
    calls.proxied += 1;
    return jsonRes(gatewayBarsPayload("YH:BADBARS.NS", 12));
  }) as typeof fetch;
  const got = await loadMarketSeries("BADBARS", 10);
  assert.equal(got.source, "yahoo");
  assert.equal(calls.broker, 1);
  assert.ok(got.bars.every((b) => Number.isFinite(b.close) && b.close > 0));
});

test("a candle missing its open/high/low keeps the close instead of a zero", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test")) {
      const ts = Date.UTC(2026, 10, 3, 18, 30) / 1000;
      const bars = Array.from({ length: 6 }, (_, i) => ({
        t: (ts + i * 86_400) * 1000,
        c: 405 + i,
        v: 1000,
        ...(i === 0 ? { h: null } : i === 1 ? { o: undefined } : { o: 400 + i, h: 410 + i, l: 395 + i }),
      }));
      return jsonRes({ instrument: "NSE:PARTIALBARS", timeframe: "1d", source: "upstox", bars });
    }
    return jsonRes({ message: "no direct feed read expected" }, 599);
  }) as typeof fetch;
  const got = await loadMarketSeries("PARTIALBARS", 10);
  assert.equal(got.source, "gateway");
  assert.ok(got.bars.every((b) => Number.isFinite(b.open) && Number.isFinite(b.high) && Number.isFinite(b.low)));
  assert.equal(got.bars[0].high, got.bars[0].close);
  assert.equal(got.bars[1].open, got.bars[1].close);
});

test("a session window is asked for in calendar days and trimmed back to sessions", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const urls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    urls.push(u);
    return jsonRes(gatewayBarsPayload("NSE:WINDOW1Y", 420));
  }) as typeof fetch;

  const got = await loadMarketSeries("WINDOW1Y", 252);

  // A 252-session request must not go out as 252 CALENDAR days: the gateway
  // would answer with ~170 sessions and the chart would be labelled "1Y".
  const fromDay = decodeURIComponent(new URL(urls[0]).searchParams.get("from") ?? "").slice(0, 10);
  const askedBack = Math.round((Date.now() - Date.parse(fromDay)) / 86_400_000);
  assert.ok(askedBack >= 252 * 1.4, `window sent to the gateway is only ${askedBack} calendar days`);
  assert.equal(got.bars.length, 252, "the series holds the sessions the label promises, no more");
  assert.equal(got.bars[got.bars.length - 1].close, 405 + 419, "and it is the newest tail, not the oldest head");
});

test("unavailable entries are not kept under the real-data cache window", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  let barCount = 2; // too short to serve: the read ends on unavailable
  let historyCalls = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (!u.includes("/v1/history/")) return jsonRes({ error: { code: "nope", message: "u" } }, 503);
    historyCalls += 1;
    return jsonRes(gatewayBarsPayload(decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "x"), barCount));
  }) as typeof fetch;

  const first = await loadMarketSeries("STALESIM", 10);
  assert.equal(first.source, "unavailable");
  assert.equal(first.bars.length, 0);
  const firstCalls = historyCalls;

  barCount = 12;
  resetGatewayCache();
  const realNow = Date.now;
  Date.now = () => realNow() + 31_000;
  try {
    const second = await loadMarketSeries("STALESIM", 10);
    assert.equal(second.source, "gateway", "an unavailable entry expires in 30 s, not 10 minutes");
    assert.equal(second.bars.length, 10);
    assert.ok(historyCalls > firstCalls, "the recovered gateway was asked again");

    // Real data still enjoys the long window: the next read makes no call at all.
    const before = historyCalls;
    const third = await loadMarketSeries("STALESIM", 10);
    assert.equal(third.source, "gateway");
    assert.equal(historyCalls, before, "gateway bars are cached for the long window");
  } finally {
    Date.now = realNow;
  }
});

test("loadMarketSeriesByDateRange sends from/to and maps bars", async () => {
  resetGatewayCache();
  const calls = stubGateway();
  const got = await loadMarketSeriesByDateRange("BARCHARTX", "2026-11-01", "2026-11-25");
  assert.equal(got.source, "gateway");
  const url = calls.urls[0];
  assert.ok(url.includes("from=2026-11-01T00%3A00%3A00%2B05%3A30"), url);
  assert.ok(url.includes("to=2026-11-25T23%3A59%3A59%2B05%3A30"), url);
  assert.ok(url.includes("timeframe=1d"), url);
});

test("an index goes to the gateway under its IDX: id", async () => {
  resetGatewayCache();
  const calls = stubGateway();
  const got = await loadMarketSeries("^NSEI", 10);
  assert.equal(calls.broker, 0, "an index has no broker leg");
  assert.equal(calls.proxied, 1);
  assert.ok(calls.urls[0].includes("/v1/history/IDX%3ANIFTY"), calls.urls[0]);
  assert.equal(got.source, "gateway");
  assert.ok(got.bars.length > 0);
  assert.equal(calls.direct, 0);
});

test("an index alias resolves through the table to its IDX: id", async () => {
  resetGatewayCache();
  const calls = stubGateway();
  await loadMarketSeries("BANKNIFTY", 11);
  assert.equal(calls.broker, 0);
  assert.ok(calls.urls[0].includes("/v1/history/IDX%3ABANKNIFTY"), calls.urls[0]);
});

test("a proxied answer with ISO day stamps keeps its own dates", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const isoBars = Array.from({ length: 8 }, (_, i) => ({
    t: `2026-11-${String(i + 1).padStart(2, "0")}T00:00:00+00:00`,
    o: 100 + i,
    h: 110 + i,
    l: 99 + i,
    c: 105 + i,
    v: 500,
  }));
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/v1/history/NSE%3A")) return jsonRes({ error: { code: "instrument_not_found", message: "x" } }, 404);
    if (u.includes("/v1/history/YH%3A")) {
      return jsonRes({ instrument: "YH:ISOSTAMP.NS", timeframe: "1d", source: "yahoo", broker: "yahoo", bars: isoBars });
    }
    return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
  }) as typeof fetch;
  const got = await loadMarketSeries("ISOSTAMP", 10);
  assert.equal(got.source, "yahoo");
  // the day a proxied bar covers is the day written on the stamp, not the UTC
  // calendar day of an IST-midnight epoch
  assert.equal(got.bars[0].time, "2026-11-01");
  assert.equal(got.bars[7].time, "2026-11-08");
  assert.equal(got.bars[7].close, 112);
});

test("global and crypto tokens go out as YH: ids only", async () => {
  resetGatewayCache();
  const calls = stubGateway();
  const got = await loadMarketSeries("BTC-USD", 10);
  assert.equal(calls.broker, 0);
  assert.ok(calls.urls[0].includes("/v1/history/YH%3ABTC-USD"), calls.urls[0]);
  assert.equal(got.source, "yahoo", "a proxied id is labelled yahoo");
  assert.equal(calls.direct, 0);

  resetGatewayCache();
  const us = stubGateway();
  await loadMarketSeries("^GSPC", 10);
  assert.ok(us.urls[0].includes("/v1/history/YH%3A"), us.urls[0]);
  assert.ok(us.urls[0].includes("GSPC"), us.urls[0]);
});
