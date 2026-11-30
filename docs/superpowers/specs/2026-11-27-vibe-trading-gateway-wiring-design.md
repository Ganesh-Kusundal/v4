# Vibe-Trading → TradeX Gateway Wiring Design

**Goal:** vibe-trading's UI shows real broker-sourced data for Indian equities — quotes,
price history, per-symbol news, fundamentals, option chains/depth — served by the v4
gateway at `http://127.0.0.1:8100`, with the existing Yahoo paths as automatic fallback.

**Architecture:** one new client module (`backend/services/gateway.ts`) + five read seams
in existing services. Gateway-first, Yahoo-on-fail; provenance visible via the existing
`source` labels. No frontend changes except display of already-flowed-through fields.

**Spec:** this file is the authority; the design conversation of 2026-11-27 approved
scope (all five data areas), fallback policy (gateway-first + Yahoo fallback), and the
gateway already restarted onto the merged build (PID 2721, tree @ `6a0d1c3d`).

## Global Constraints

- Only NSE/BSE instruments go to the gateway (canonical `EXCHANGE:SYMBOL` built from
  existing `normalizeIndianSymbol`). US tickers, indices, crypto skip the gateway.
- `gateway.ts` never throws into a caller: any timeout, non-2xx, gateway error envelope,
  or unresolvable symbol returns `null`. Timeout default 4000ms; tiny in-process TTL
  cache (30s quotes, 5m history/news/fundamentals/chains) keyed on the request.
- Config via env in vibe-trading's process: `GATEWAY_URL` (default
  `http://127.0.0.1:8100`), optional `GATEWAY_API_KEY` sent as `x-api-key` (loopback
  currently runs anon; the header must simply be present when set).
- Existing Yahoo code paths stay intact and become the fallback branch — no deletions.
- Response envelope keys are pinned by tests written against live curl output taken at
  implementation time (quote/history/chain shapes verified once, then mocked).

## Components

### `backend/services/gateway.ts` (new)
Exports `gatewayQuote(symbol)`, `gatewayHistory(symbol, timeframe, from?, to?)`,
`gatewayNews(symbols[], pageSize?)`, `gatewayFundamentals(symbol)`,
`gatewayOptionChain(underlying)`, `gatewayDepth(symbol)`. Each returns the mapped
vibe-trading shape or `null`. One internal `gwFetch(path, init)` handles base URL, key
header, timeout (AbortController), error envelope detection, and the TTL cache.

### Seam 1: quotes — `marketData.getYahooQuoteSummary` + intraday screener reads
Gateway `/v1/quote/{iid}` → merge LTP, day range, volume over the Yahoo summary;
`source: "gateway"` on hit. Gateway null/503 → unchanged Yahoo result. The day change is
priced with the broker's own `prev_close` (which the quote endpoint must therefore
publish) so both sides of the percentage describe the same session; without it the
newest *completed* series bar stands in — never `bars[len-2]`, which is two sessions old
whenever the series has not stamped today's candle yet.

### Seam 2: charts — `marketData.loadMarketSeries` / `loadMarketSeriesByDateRange`
Gateway `/v1/history/{iid}?timeframe=&from=&to=` → existing `OhlcvBar[]` shape. The
gateway's default window is 5d/1m; longer chart ranges keep Yahoo. Per-cache-entry
`source` already supports `"gateway"`.

### Seam 3: news — symbol-context feed in `marketNews`
`/v1/news?instruments=<csv>&page_size=` items (heading/summary/url/ts, already deduped
gateway-side) replace the Yahoo-search per-symbol list when non-empty. The global
no-symbol feed stays Yahoo/Finnhub (no gateway equivalent).

### Seam 4: fundamentals — candidate building + symbol profile (new data for the UI)
`/v1/fundamentals/{iid}` → `float_shares`, `shares_outstanding`, `face_value`, `sector`,
`industry`, `isin` (null-drop `fields` + `coverage`/`degraded` flags). Where present,
they replace `inferSector`/`inferAssetClass` guesses and synthetic share counts; absent
fields keep today's inferred values. Degrade note surfaces as `source` label only.

### Seam 5: options — chain + depth for `optionsRoutes`/`optionsMath`
`/v1/option-chain/{underlying}` (and `/v1/depth/{iid}` where the UI shows book data)
→ the row shape the volatility surface / payoff builders consume. Yahoo-derived chain
input stays as fallback.

## Error handling
Every seam: `try gateway → shape-map → return` else `existing path`. A `no_healthy_broker`
/ 503 / `retryable` envelope is a normal fallback trigger, not an error state. No new UI
states or error toasts.

## Testing
- Unit (per seam, no network): mocked `fetch` — gateway-hit, gateway-503, gateway-timeout,
  non-Indian symbol skip; assert shape mapping + fallback selection.
- Integration smoke: real `:8100` curl against each endpoint feeds one test each (skipped
  when gateway is down: `GATEWAY_URL` probe + `this.skip()` equivalent).
- Full `npm run lint` (tsc) + existing test suite green before done.

## Rollout sequence
1. `gateway.ts` + unit tests. 2. Quotes seam. 3. History seam. 4. News seam.
5. Fundamentals seam. 6. Options seam. Each: RED test → implement → GREEN → commit.
