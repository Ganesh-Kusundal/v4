import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { getMarketOverview, resetMarketDataCache } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  resetMarketDataCache();
});

// W1C T5 (D11): a missing volatility index / missing anchor data is null,
// never a fabricated default (VIX 14, regime "Balanced", vol 0).
test("missing volatility and regime are null", async () => {
  resetMarketDataCache();
  globalThis.fetch = (async () => new Response("{}", { status: 404 })) as typeof fetch;

  const overview = await getMarketOverview("3M", "IN");
  assert.equal(overview.breadth.regime, null);
  assert.equal(overview.breadth.vix_level, null);
  assert.equal(overview.breadth.avg_vol_pct, null);
  assert.equal(overview.volatility_series.median_vol, null);
});
