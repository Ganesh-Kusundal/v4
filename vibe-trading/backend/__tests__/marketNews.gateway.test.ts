import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { getGlobalMarketNews, getMarketSentiment } from "../services/marketNews.ts";

const realFetch = globalThis.fetch;

process.env.GATEWAY_URL = "http://gw.test";
delete process.env.FINNHUB_API_KEY;
delete process.env.NEWS_API_KEY;

afterEach(() => {
  globalThis.fetch = realFetch;
});

const INDIA_IDS = "YH:^NSEI,YH:RELIANCE.NS,YH:HDFCBANK.NS";
const GLOBAL_IDS = "YH:^GSPC,YH:CL=F,YH:DX-Y.NYB";

/** One gateway news item, in the gateway's shape (`published_time` is epoch ms). */
function newsItem(index: number, instruments: string[], heading: string, publishedTime?: number | null) {
  const base = Date.UTC(2026, 10, 25, 9);
  return {
    id: `uuid-${index}`,
    heading,
    summary: `Summary ${index}`,
    thumbnail: `https://img.test/t${index}.jpg`,
    article_link: `https://news.test/article-${index}`,
    publisher: "Economic Times",
    // `null` is what the gateway sends when it refused to vouch for the stamp.
    published_time: publishedTime === undefined ? base + index * 60_000 : publishedTime,
    related_tickers: instruments.map((iid) => iid.split(":").pop()),
    instruments,
  };
}

function newsPayload(instruments: string[], n: number, broker: string, word = "Broker") {
  return {
    broker,
    items: Array.from({ length: n }, (_, i) =>
      newsItem(i, instruments, `${word} headline number ${i} about the stock`),
    ),
  };
}

/** A feed body the RSS readers parse, so the untouched RSS path still answers. */
function rssResponse(url: string) {
  const host = new URL(url).hostname;
  const xml = `<rss><channel><item><title>RSS story from ${host}</title>` +
    `<link>https://rss.test/${host}</link><pubDate>Wed, 25 Nov 2026 09:00:00 GMT</pubDate>` +
    `</item></channel></rss>`;
  return new Response(xml, { status: 200, headers: { "content-type": "application/rss+xml" } });
}

/**
 * Stubs the gateway client. `answer` sees the parsed query of each
 * `/v1/news` request; returning null makes the gateway answer 503 with
 * `failureBody`. Every requested URL is recorded so a test can assert nothing
 * went to Yahoo.
 */
function stubRouter(
  answer: (params: URLSearchParams) => unknown,
  failureBody: unknown = { error: { code: "no_healthy_broker" } },
) {
  resetGatewayCache();
  const urls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    urls.push(u);
    if (u.includes("yahoo.com")) return new Response("{}", { status: 599 });
    if (!u.startsWith("http://gw.test")) return rssResponse(u);
    if (!u.startsWith("http://gw.test/v1/news")) return new Response("{}", { status: 599 });
    const params = new URL(u).searchParams;
    const body = answer(params);
    if (body === null) {
      return new Response(JSON.stringify(failureBody), { status: 503 });
    }
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return {
    urls,
    news: () => urls.filter((u) => u.startsWith("http://gw.test/v1/news")),
    instruments: (call: number) => {
      const hits = urls.filter((u) => u.startsWith("http://gw.test/v1/news"));
      return new URL(hits[call]).searchParams.get("instruments");
    },
    pageSize: (call: number) => {
      const hits = urls.filter((u) => u.startsWith("http://gw.test/v1/news"));
      return new URL(hits[call]).searchParams.get("page_size");
    },
  };
}

function assertNoYahoo(urls: string[]) {
  assert.ok(
    !urls.some((u) => u.includes("yahoo.com")),
    `a request went straight to Yahoo: ${urls.join(" ")}`,
  );
}

test("symbol news prefers the gateway feed and attributes the broker", async () => {
  const stub = stubRouter(() => newsPayload(["NSE:GWSYM"], 3, "upstox"));
  const got = await getMarketSentiment({ symbol: "GWSYM.NS", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  assert.equal(stub.instruments(0), "NSE:GWSYM");
  assert.equal(stub.pageSize(0), "16");
  assertNoYahoo(stub.urls);
  assert.match(got.provider, /gateway/i);
  assert.equal(got.headlines.length, 3);
  // newest-first: item 2 carries the latest published_time
  assert.equal(got.headlines[0].title, "Broker headline number 2 about the stock");
  assert.equal(got.headlines[0].url, "https://news.test/article-2");
  // The gateway's epoch-ms stamp is carried through as ISO, unchanged.
  assert.equal(got.headlines[0].published_at, "2026-11-25T09:02:00.000Z");
  assert.deepEqual(got.headlines[0].related_tickers, ["GWSYM"]);
});

test("empty broker answer takes the last resort from /v1/news with YH: ids", async () => {
  const stub = stubRouter((params) => {
    const instruments = params.get("instruments") ?? "";
    if (instruments.startsWith("YH:")) return newsPayload([instruments], 4, "yahoo", "Yahoo");
    return { items: [], broker: "upstox" };
  });
  const got = await getMarketSentiment({ symbol: "GWSYMB.NS", forceRefresh: true });
  assert.equal(stub.news().length, 2);
  assert.equal(stub.instruments(0), "NSE:GWSYMB");
  assert.equal(stub.instruments(1), "YH:GWSYMB.NS");
  assert.equal(stub.pageSize(1), "14");
  assertNoYahoo(stub.urls);
  assert.equal(got.provider, "Yahoo (via gateway)");
  assert.ok(got.headlines.length >= 1);
  assert.equal(got.headlines[0].publisher, "Yahoo");
  assert.deepEqual(got.headlines[0].related_tickers, ["GWSYMB.NS"]);
});

test("gateway failure falls back without surfacing an error and never calls Yahoo", async () => {
  const stub = stubRouter(() => null);
  const got = await getMarketSentiment({ symbol: "GWSYMC.NS", forceRefresh: true });
  assert.equal(stub.news().length, 2, "broker probe then the YH: last resort");
  assert.equal(stub.instruments(0), "NSE:GWSYMC");
  assert.equal(stub.instruments(1), "YH:GWSYMC.NS");
  assertNoYahoo(stub.urls);
  assert.equal(got.provider, "Yahoo (via gateway)");
  assert.equal(got.filter_symbol, "GWSYMC.NS");
  assert.deepEqual(got.summary, {
    score: 0,
    label: "Neutral",
    bullish_count: 0,
    neutral_count: 0,
    bearish_count: 0,
    total_count: 0,
    bullish_pct: 0,
    neutral_pct: 0,
    bearish_pct: 0,
  });
});

test("topic sentiment falls back to RSS when Yahoo refuses, and reports Yahoo unavailable if RSS also fails", async () => {
  // 1) Yahoo fails (429 / 503) while RSS feeds respond: live RSS headlines keep Market Sentiment alive.
  const stub = stubRouter(
    () => null,
    { error: { code: "no_healthy_broker", message: "all news brokers failed", retryable: true, retry_after: 63 } },
  );
  const withRss = await getMarketSentiment({ topic: "india", forceRefresh: true });
  assert.equal(stub.news().length, 1, "gateway Yahoo request still tried first");
  assert.ok(withRss.headlines.length > 0, "RSS fallback supplies live headlines when Yahoo fails");
  assert.match(withRss.provider, /^RSS /);
  assert.equal(withRss.note, undefined);

  // 2) When both Yahoo AND RSS fail, report Yahoo unavailable without exposing broker wording.
  resetGatewayCache();
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.startsWith("http://gw.test/v1/news")) {
      return new Response(
        JSON.stringify({ error: { code: "no_healthy_broker", message: "all news brokers failed", retryable: true } }),
        { status: 503 },
      );
    }
    return new Response("", { status: 503 });
  }) as typeof fetch;

  const got = await getMarketSentiment({ topic: "india", forceRefresh: true });
  assert.equal(got.headlines.length, 0);
  assert.equal(got.note, "Yahoo is unavailable");
  assert.ok(
    !JSON.stringify(got).toLowerCase().includes("broker"),
    "the gateway's broker wording must not reach the caller for a YH: request",
  );
});

test("a broker symbol whose YH: last resort is blocked still names Yahoo", async () => {
  // Both legs refused; the surviving request is the `YH:` one, and it is the
  // reason there is nothing to show. The broker leg's own message is the
  // gateway's to word and is not relayed here either.
  const stub = stubRouter(
    () => null,
    { error: { code: "no_healthy_broker", message: "all news brokers failed" } },
  );
  const got = await getMarketSentiment({ symbol: "GWSYMD.NS", forceRefresh: true });

  assert.equal(stub.instruments(0), "NSE:GWSYMD");
  assert.equal(stub.instruments(1), "YH:GWSYMD.NS");
  assert.equal(got.note, "Yahoo is unavailable");
});

test("a feed that answered carries no failure note", async () => {
  const stub = stubRouter(() => newsPayload(["YH:^NSEI"], 2, "yahoo", "Yahoo"));
  const got = await getMarketSentiment({ topic: "india", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  assert.ok(got.headlines.length > 0);
  assert.equal(got.note, undefined, "nothing failed, so nothing is blamed");
});

test("topic-wide sentiment asks one gateway news call for the topic's YH: ids", async () => {
  const stub = stubRouter(() => newsPayload(["YH:^NSEI"], 2, "yahoo", "Yahoo"));
  const got = await getMarketSentiment({ topic: "all", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  assert.equal(stub.instruments(0), "YH:^NSEI,YH:^NSEBANK,YH:RELIANCE.NS,YH:HDFCBANK.NS,YH:TCS.NS,YH:USDINR=X");
  assert.equal(stub.pageSize(0), "6");
  assertNoYahoo(stub.urls);
  assert.equal(got.filter_symbol, null);
  assert.equal(got.provider, "Yahoo (via gateway)");
  assert.equal(got.headlines.length, 2);
});

test("a macro topic sends its index and fx symbols as YH: ids", async () => {
  const stub = stubRouter(() => newsPayload(["YH:USDINR=X"], 1, "yahoo", "Yahoo"));
  const got = await getMarketSentiment({ topic: "macro", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  assert.equal(stub.instruments(0), "YH:^NSEI,YH:USDINR=X,YH:^INDIAVIX,YH:BZ=F");
  assert.equal(stub.pageSize(0), "6");
  assertNoYahoo(stub.urls);
  assert.deepEqual(got.headlines[0].related_tickers, ["USDINR=X"]);
});

test("global news makes the two gateway calls with the exact id lists", async () => {
  const stub = stubRouter((params) => {
    const instruments = params.get("instruments") ?? "";
    if (instruments === INDIA_IDS) {
      return { broker: "yahoo", items: [newsItem(0, ["YH:^NSEI", "YH:RELIANCE.NS"], "Indian benchmarks rally")] };
    }
    if (instruments === GLOBAL_IDS) {
      return { broker: "yahoo", items: [newsItem(0, ["YH:DX-Y.NYB"], "Dollar index heads lower")] };
    }
    return { items: [], broker: "yahoo" };
  });
  const got = await getGlobalMarketNews({ region: "all", topic: "all", forceRefresh: true });
  assert.equal(stub.news().length, 2);
  const sent = stub.news().map((u) => new URL(u).searchParams.get("instruments"));
  assert.ok(sent.includes(INDIA_IDS), `india ids missing: ${sent.join(" | ")}`);
  assert.ok(sent.includes(GLOBAL_IDS), `global ids missing: ${sent.join(" | ")}`);
  for (const u of stub.news()) {
    assert.equal(new URL(u).searchParams.get("page_size"), "5");
  }
  assertNoYahoo(stub.urls);
  const india = got.headlines.find((h) => h.title === "Indian benchmarks rally");
  const global = got.headlines.find((h) => h.title === "Dollar index heads lower");
  assert.ok(india && global, "both regions must carry their gateway stories");
  // Region tagging is per call, and one article arrives once with several instruments.
  assert.equal(india.region, "india");
  assert.deepEqual(india.related_tickers, ["^NSEI", "RELIANCE.NS"]);
  assert.equal(global.region, "global");
  assert.ok(got.india_count >= 1 && got.global_count >= 1);
  assert.ok(got.headlines.some((h) => h.url.startsWith("https://rss.test/")), "RSS feeds still contribute");
});

test("region filters pick one gateway call each", async () => {
  const indiaStub = stubRouter((params) =>
    params.get("instruments") === INDIA_IDS
      ? newsPayload(["YH:RELIANCE.NS"], 1, "yahoo", "Indian")
      : { items: [], broker: "yahoo" },
  );
  const india = await getGlobalMarketNews({ region: "india", forceRefresh: true });
  assert.equal(indiaStub.news().length, 1);
  assert.equal(indiaStub.instruments(0), INDIA_IDS);
  assert.equal(india.global_count, 0);
  assertNoYahoo(indiaStub.urls);

  const globalStub = stubRouter((params) =>
    params.get("instruments") === GLOBAL_IDS
      ? newsPayload(["YH:^GSPC"], 1, "yahoo", "Wall Street")
      : { items: [], broker: "yahoo" },
  );
  const global = await getGlobalMarketNews({ region: "global", forceRefresh: true });
  assert.equal(globalStub.news().length, 1);
  assert.equal(globalStub.instruments(0), GLOBAL_IDS);
  assert.equal(global.india_count, 0);
  assertNoYahoo(globalStub.urls);
});

test("gateway failure leaves the RSS chain as before and requests no Yahoo URL", async () => {
  const stub = stubRouter(() => null);
  const got = await getGlobalMarketNews({ region: "all", topic: "all", forceRefresh: true });
  assert.equal(stub.news().length, 2, "the two region calls still go out");
  assertNoYahoo(stub.urls);
  assert.ok(got.headlines.length > 0, "RSS still works when the gateway is down");
  assert.ok(got.headlines.every((h) => h.title.startsWith("RSS story from ")));
});

test("an undated gateway row stays undated and sorts after every dated row", async () => {
  // Regression: `normalizeIsoTimestamp` used to answer "now" for anything it
  // could not parse, so the honest null the gateway sends became the freshest
  // timestamp in the feed — the row landed on top labelled "just now".
  // Payload order puts the undated row first, which is what the bug produced.
  const stub = stubRouter(() => ({
    broker: "upstox",
    items: [
      newsItem(0, ["NSE:GWSYMD"], "Undated headline about the stock", null),
      newsItem(1, ["NSE:GWSYMD"], "Dated headline number 1 about the stock"),
      newsItem(2, ["NSE:GWSYMD"], "Dated headline number 2 about the stock"),
    ],
  }));
  const got = await getMarketSentiment({ symbol: "GWSYMD.NS", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  assert.equal(got.headlines.length, 3);

  // (a) unknown stays unknown — no invented timestamp.
  const undated = got.headlines.find((h) => h.title === "Undated headline about the stock");
  assert.ok(undated, "the undated row is kept, not dropped");
  assert.equal(undated.published_at, null);

  // (b) it sorts last, behind every dated row (newest first).
  assert.deepEqual(
    got.headlines.map((h) => h.published_at),
    ["2026-11-25T09:02:00.000Z", "2026-11-25T09:01:00.000Z", null],
  );
  assert.equal(got.headlines[got.headlines.length - 1].title, undated.title);

  // (c) nothing is stamped with the wall clock the request ran on.
  const now = Date.now();
  for (const item of got.headlines) {
    if (item.published_at === null) continue;
    assert.ok(
      Math.abs(Date.parse(item.published_at) - now) > 60_000,
      `a headline carries a fabricated current time: ${item.published_at}`,
    );
  }
});

test("an impossible future stamp is unknown rather than clamped into range", async () => {
  const stub = stubRouter(() => ({
    broker: "upstox",
    items: [
      newsItem(0, ["NSE:GWSYME"], "Headline from next month", Date.now() + 30 * 86_400_000),
      newsItem(1, ["NSE:GWSYME"], "Dated headline number 1 from last month"),
    ],
  }));
  const got = await getMarketSentiment({ symbol: "GWSYME.NS", forceRefresh: true });
  assert.equal(stub.news().length, 1);
  const future = got.headlines.find((h) => h.title === "Headline from next month");
  assert.ok(future, "the row itself is kept");
  assert.equal(future.published_at, null, "a stamp beyond tomorrow is not a publish time");
  assert.equal(got.headlines[got.headlines.length - 1].title, future.title);
  assert.equal(got.headlines[0].published_at, "2026-11-25T09:01:00.000Z");
});

test("one malformed gateway item is dropped, the RSS results and route stay intact", async () => {
  // Regression: `items: [null]` used to throw inside the mapper, rejecting the
  // bare `Promise.all` in getGlobalMarketNews so the route 500ed and every RSS
  // story collected alongside it was discarded.
  const stub = stubRouter((params) => {
    if (params.get("instruments") === INDIA_IDS) {
      return {
        broker: "yahoo",
        items: [
          null,
          "just a string",
          42,
          newsItem(0, ["YH:RELIANCE.NS"], "Good row survives its malformed neighbours"),
        ],
      };
    }
    return { items: [], broker: "yahoo" };
  });
  const got = await getGlobalMarketNews({ region: "all", topic: "all", forceRefresh: true });
  // The route answers `res.json(await getGlobalMarketNews(...))`, so resolving
  // here is the 200.
  const india = got.headlines.find((h) => h.title === "Good row survives its malformed neighbours");
  assert.ok(india, "the well-formed gateway row is kept");
  assert.equal(india.region, "india");
  assert.ok(
    got.headlines.some((h) => h.title.startsWith("RSS story from ")),
    "RSS sources that were working are not discarded",
  );
  assertNoYahoo(stub.urls);
});
