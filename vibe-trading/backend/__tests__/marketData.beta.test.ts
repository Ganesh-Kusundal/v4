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

function istMs(h: number, m: number): number {
  return Date.UTC(2026, 11, 4, h, m) - 5.5 * 3_600_000;
}

function barsFromCloses(closes: number[]) {
  return closes.map((c, i) => ({
    t: Date.UTC(2026, 10, 1 + i, 18, 30),
    o: c,
    h: c,
    l: c,
    c,
    v: 1_000_000,
  }));
}

function installMock(symbol: string, stockCloses: number[], benchCloses: number[]) {
  process.env.GATEWAY_URL = "http://gw.test";
  resetGatewayCache();
  resetMarketDataCache();

  const dailyBars = barsFromCloses(stockCloses);
  const niftyBars = barsFromCloses(benchCloses).map((b) => ({ ...b, v: 0 }));

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown) =>
      new Response(JSON.stringify(b), { status: 200, headers: { "content-type": "application/json" } });

    if (u.includes(`/v1/quote/NSE:${symbol}`)) {
      return json({
        instrument: `NSE:${symbol}`,
        ltp: stockCloses[stockCloses.length - 1],
        prev_close: stockCloses[stockCloses.length - 2],
        ohlc: {
          open: stockCloses[stockCloses.length - 1],
          high: stockCloses[stockCloses.length - 1],
          low: stockCloses[stockCloses.length - 1],
          close: stockCloses[stockCloses.length - 1],
        },
        ts: istMs(15, 29),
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
      return json({ items: [] });
    }
    if (u.includes("/v1/instruments/resolve")) {
      return json({ canonical_id: `NSE:${symbol}`, tick_size: 0.05 });
    }
    if (u.includes(`/v1/depth/NSE:${symbol}`)) {
      return json({ instrument: `NSE:${symbol}`, bids: [[1, 100]], asks: [[2, 100]] });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
}

test("short aligned history yields unknown beta, never a constant fallback", async () => {
  const bench = Array.from({ length: 10 }, (_, i) => 20000 * Math.pow(1.01, i));
  const stock = bench.map((b) => b / 20);
  installMock("SHORTB1", stock, bench);

  const quote = await buildIndianCandidateFromMarket("SHORTB1");
  assert.equal(quote.olsBeta, null);
  assert.equal(quote.beta, null);
});

test("exact 2x return series yields OLS beta 2", async () => {
  const bench = Array.from({ length: 30 }, (_, i) =>
    20000 * Math.pow(1 + (i % 2 === 0 ? 0.01 : -0.005), i),
  );
  const stock = [1000];
  for (let i = 1; i < bench.length; i++) {
    const rm = (bench[i] - bench[i - 1]) / bench[i - 1];
    stock.push(stock[i - 1] * (1 + 2.0 * rm));
  }
  installMock("TWXBETA", stock, bench);

  const quote = await buildIndianCandidateFromMarket("TWXBETA");
  assert.equal(quote.olsBeta, 2);
  assert.equal(quote.beta, 2);
});
