import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { resetGatewayCache } from "../services/gateway.ts";
import { buildIndianCandidateFromMarket, resetMarketDataCache } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  resetGatewayCache();
  resetMarketDataCache();
});

function istMs(dateIso: string, hh: number, mm: number): number {
  const [y, m, d] = dateIso.split("-").map(Number);
  return Date.UTC(y, m - 1, d, hh, mm) - 5.5 * 3_600_000;
}

function installMock(symbol: string, heading: string, publishedMs: number) {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  resetMarketDataCache();

  const dailyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 2490 + i * 2,
    h: 2530 + i * 2,
    l: 2480 + i * 2,
    c: 2500 + i * 2,
    v: 3_000_000,
  }));
  const niftyBars = Array.from({ length: 30 }, (_, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: 25000 + i * 5,
    h: 25100 + i * 5,
    l: 24950 + i * 5,
    c: 25000 + i * 5,
    v: 0,
  }));

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown) =>
      new Response(JSON.stringify(b), { status: 200, headers: { "content-type": "application/json" } });

    if (u.includes(`/v1/quote/NSE:${symbol}`)) {
      return json({
        instrument: `NSE:${symbol}`,
        ltp: 2560,
        prev_close: 2500,
        ohlc: { open: 2515, high: 2562, low: 2510, close: 2560 },
        ts: istMs("2026-12-04", 15, 29),
        broker: "upstox",
      });
    }
    if (u.includes(`/v1/history/NSE:${symbol}`) && u.includes("timeframe=5m")) {
      return json({ instrument: `NSE:${symbol}`, timeframe: "5m", source: "gateway", bars: [] });
    }
    if (u.includes(`/v1/history/NSE:${symbol}`)) {
      return json({ instrument: `NSE:${symbol}`, timeframe: "1d", source: "gateway", bars: dailyBars });
    }
    if (u.includes("/v1/history/IDX:NIFTY")) {
      return json({ instrument: "IDX:NIFTY", timeframe: "1d", source: "gateway", bars: niftyBars });
    }
    if (u.includes("/v1/news")) {
      return json({
        items: [{ heading, summary: "", published_time: publishedMs, article_link: "https://example.com/n" }],
      });
    }
    if (u.includes("/v1/instruments/resolve")) {
      return json({ canonical_id: `NSE:${symbol}`, tick_size: 0.05 });
    }
    if (u.includes(`/v1/depth/NSE:${symbol}`)) {
      return json({ instrument: `NSE:${symbol}`, bids: [[2559.9, 1500]], asks: [[2560.1, 1200]] });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
}

test("recent generic headline without a symbol mention is not fresh news", async () => {
  installMock("GENREL1", "Sensex rises 430 pts as bank stocks rally", istMs("2026-12-04", 10, 0));
  const quote = await buildIndianCandidateFromMarket("GENREL1");
  assert.equal(quote.sessionDate, "2026-12-04");
  assert.equal(quote.isFreshNews, false);
});

test("mentioning headline published before the prior session close is not fresh", async () => {
  // Prior session close for Fri 2026-12-04 is Thu 2026-12-03 15:30 IST.
  installMock("STALER1", "STALER1 wins large enterprise contract", istMs("2026-12-03", 10, 0));
  const quote = await buildIndianCandidateFromMarket("STALER1");
  assert.equal(quote.isFreshNews, false);
});

test("mentioning headline published after the prior session close is fresh", async () => {
  installMock("FRESHR1", "FRESHR1 wins large enterprise contract", istMs("2026-12-03", 16, 0));
  const quote = await buildIndianCandidateFromMarket("FRESHR1");
  assert.equal(quote.isFreshNews, true);
  assert.equal(quote.newsHeadlines[0]?.title, "FRESHR1 wins large enterprise contract");
});
