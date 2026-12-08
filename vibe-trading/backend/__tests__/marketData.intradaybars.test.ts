import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { resetGatewayCache } from "../services/gateway.ts";
import { loadIntradayBars, resetMarketDataCache } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.GATEWAY_URL;
});

// 2026-12-04 09:15 IST in epoch ms.
const T0915 = Date.UTC(2026, 11, 4, 3, 45, 0);
const MIN = 60_000;

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("loadIntradayBars widens one minute early, filters to the session, dedupes keeping last", async () => {
  resetGatewayCache();
  resetMarketDataCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const seenUrls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    seenUrls.push(u);
    if (u.includes("gw.test/v1/history/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "");
      return jsonRes({
        instrument: id,
        timeframe: "15m",
        source: "gateway",
        bars: [
          // Before the widened window opens (09:14 IST): dropped by the filter.
          { t: T0915 - 30 * MIN, o: 99, h: 101, l: 98, c: 100, v: 10 },
          { t: T0915, o: 100, h: 110, l: 90, c: 100, v: 1000 },
          // Duplicate 09:30 stamp: the later sample wins.
          { t: T0915 + 15 * MIN, o: 100, h: 120, l: 95, c: 115, v: 2000 },
          { t: T0915 + 15 * MIN, o: 100, h: 121, l: 95, c: 116, v: 2100 },
          // Next session day: filtered out.
          { t: T0915 + 15 * MIN + 86_400_000, o: 116, h: 117, l: 115, c: 116, v: 500 },
        ],
        coverage: { from: "x", to: "y", requested: 5, returned: 5, complete: true },
      });
    }
    return jsonRes({ error: { code: "off", message: "off" } }, 501);
  }) as typeof fetch;

  const { bars, source } = await loadIntradayBars("TCS.NS", "15m", "2026-12-04");

  assert.equal(source, "gateway");
  assert.deepEqual(
    bars.map((b) => b.time),
    ["2026-12-04T09:15:00", "2026-12-04T09:30:00"],
  );
  assert.equal(bars[1].close, 116, "duplicate stamp keeps the last sample");
  assert.equal(bars[1].volume, 2100);
  // The request window starts one minute before 09:15 IST (Dhan drops the
  // 09:15 bar when a request starts exactly at 09:15).
  const historyUrl = seenUrls.find((u) => u.includes("/v1/history/")) ?? "";
  assert.ok(historyUrl.includes("from=2026-12-04T09%3A14%3A00%2B05%3A30"), historyUrl);
  assert.ok(historyUrl.includes("timeframe=15m"), historyUrl);
});

test("loadIntradayBars returns empty bars (never fabricated) when the gateway misses", async () => {
  resetGatewayCache();
  resetMarketDataCache();
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async () =>
    jsonRes({ error: { code: "no_healthy_broker", message: "cooling" } }, 503)) as typeof fetch;

  const { bars } = await loadIntradayBars("TCS.NS", "15m", "2026-12-04");
  assert.deepEqual(bars, []);
});
