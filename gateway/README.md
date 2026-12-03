# `tradex_gateway` — dual-broker market-data gateway

`tradex_gateway` is TradeX v4's data-only service: one process that owns both
live brokers (Dhan + Upstox) and exposes a single stable HTTP/WebSocket
contract for historical bars, quotes, market depth, option chains, the account's
own holdings and positions, and live feeds. It never places orders — brokers are
built with `allow_order_operations=False`.

## What it is

- Workspace member `gateway/` (package `tradex-gateway`), installed as
  `tradex_gateway`.
- Allowed imports: `tradex_domain`, `tradex_brokers`, `tradex_config`,
  `tradex_market_data`, `tradex_runtime`, `tradex_observability`, `tradex_http`. It
  deliberately does **not** depend on `tradex_interfaces`, `tradex_execution`,
  `tradex_strategy`, `tradex_replay`, `tradex_application` or `duck_analytics`.
- Single process only: startup refuses `workers > 1` because two processes
  would hold independent broker limiters and multiply the vendor quota.
- Read-only guarantee: no order or execution code path is reachable; the account
  reads of `/v1/portfolio` are the holdings, positions and funds/margin
  endpoints only, and only market data leaves the process.

## `/v1` policy

All endpoints live under the `/v1` base path (e.g. `/v1/health`,
`/v1/history/{instrument_id}`). Auth is an API key: `X-API-Key` header for REST,
`?api_key=` query parameter for WebSocket (prefer the `X-API-Key` header on
WebSocket too: a query string lands in access logs). The interfaces app stays unversioned
at its root mounts; the gateway owns the versioned `/v1` contract.

## Launch

```bash
python -m tradex_gateway            # serves on GATEWAY_HOST:GATEWAY_PORT
tradex-gateway serve --host 0.0.0.0 --port 8100
tradex-gateway check               # build brokers and print status
```

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `GATEWAY_HOST` | `127.0.0.1` | bind address |
| `GATEWAY_PORT` | `8100` | port |
| `GATEWAY_API_KEY` | unset | required unless anon is allowed on loopback |
| `GATEWAY_ALLOW_ANON` | `false` | allow unauthenticated loopback clients |
| `GATEWAY_BROKERS` | `dhan,upstox` | enabled brokers |
| `GATEWAY_PRIMARY_LIVE` | `dhan` | live primary |
| `GATEWAY_PRIMARY_QUOTES` | `upstox` | REST quote primary |
| `GATEWAY_PRIMARY_HISTORY` | `upstox` | history primary |
| `GATEWAY_PRIMARY_CHAIN` | `dhan` | option-chain primary |
| `GATEWAY_REST_RATE_PER_SECOND` | `20` | consumer REST rate |
| `GATEWAY_REST_BURST` | `40` | consumer REST burst |
| `GATEWAY_MAX_SUBSCRIPTIONS` | `1000` | WS instrument cap per client |
| `GATEWAY_MAX_WS_CONNECTIONS` | `100` | concurrent WS connection cap (soft; refused before accept, so under uvicorn clients see an HTTP 403 handshake rejection, the same as an auth refusal, not a 1013 close) |
| `GATEWAY_STALE_AFTER_SECONDS` | `15` | live feed staleness threshold |
| `GATEWAY_MASTER_CACHE_DIR` | runtime default | master cache directory |
| `YAHOO_ENABLED` | `true` | build the Yahoo price/history/news runtime; `false` → `YH:` ids answer 404 |
| `YAHOO_BASE_URL` | `https://query1.finance.yahoo.com` | upstream host (per-request fallback swaps `query1` for `query2`) |
| `YAHOO_REQUESTS_PER_MINUTE` | `60` | sliding-window cap on upstream Yahoo requests (quotes, history and news share it) |
| `FUND_ENABLED` | `true` | mount the fundamentals layer; `false` → routes answer 503 |
| `FUND_PROVIDER` | `auto` | single-provider override: `auto`, `yahoo` or `nse` |
| `FUND_YAHOO_ENABLED` | `true` | Yahoo provider (float shares, sector, industry) |
| `FUND_NSE_ENABLED` | `true` | NSE provider (share counts, face value, ISIN) |
| `FUND_STALE_AFTER_DAYS` | `7` | age after which a stored row triggers a provider fill |
| `FUND_CACHE_TTL_SECONDS` | `3600` | in-process TTL for answered payloads |
| `FUND_STORE_DIR` | `<datalake>/fundamentals` | parquet store directory |
| `FUND_BATCH_MAX` | `100` | instruments accepted per request |

`GET /v1/health` is open and returns only `status` and `ready`; broker errors, health snapshots and feed status are included only when a valid `X-API-Key` is sent. `ready` is a broker question: an external source such as `YH:` is up whenever the process is, so it does not keep `ready` true on its own once every configured broker session has failed to boot (it stays listed in `/v1/brokers`).

WS `unsubscribe` with `instruments: []` is a no-op (it no longer unsubscribes everything).

If a slow client's queue overflows, the oldest frames are dropped and the frame that replaces them carries `"dropped": N` (the number lost just before it). Absent means nothing was lost.

Broker credentials come from the standard TradeX env (`.env.local`), never from
this service's config. No broker creds are baked into the image.

## Yahoo (`YH:` instrument ids)

`YH:<symbol>` (e.g. `YH:^NSEI`, `YH:RELIANCE.NS`, `YH:BTC-USD`) is served by Yahoo's
v8 chart endpoint instead of a broker. The symbol must match
`^[A-Za-z0-9^.\-=&]{1,24}$` (case-insensitive, upper-cased on parse); anything else —
and every symbol Yahoo does not know — is 404 `instrument_not_found`.

- `GET /v1/quote/YH:<symbol>` and `POST /v1/quotes` carry the usual quote payload with
  `broker`/`source` = `yahoo`. `GET /v1/history/YH:<symbol>` is daily-only
  (`1d`; any intraday timeframe is 422 `unsupported_timeframe`), windowed to ten years
  and capped at 5000 bars; the bar shape matches the broker path exactly. The ten-year
  window is enforced by the history service for every source: a wider request is
  clipped to the newest ten years and `coverage.from` reports the window served.
  The 5000-bar cap is enforced at the same place, so a datalake or broker reply is
  bounded too, and the chunk walk opens at the newest window so the bars a cap keeps
  are the recent end of the request rather than a decade-old tail.
- `coverage` on a history reply carries `from`, `to`, `requested`, `returned`,
  `complete` and `truncated`. `complete` is a **right-edge** test only: the newest bar
  reaches `to` within two timeframes. `truncated` is the cut test — true when the chunk
  walk stopped on the 5000-bar cap or the reply came back longer than it, meaning the
  range shipped is the recent end and the older part of the window is missing. The two
  are independent: a 10-year `1m` answer that kept its newest 5000 bars is
  `complete: true` *and* `truncated: true`. `requested` is the naive wall-clock count
  for the window (ten years of `1m` is ~5.26M bars, session gaps and all), so it is not
  a truncation test — `returned < requested` holds for every Indian trading day, capped
  or not.
- `GET /v1/news?instruments=YH:<symbol>[,...]` answers from Yahoo's news search
  (one call per symbol) as `{"items": [...], "broker": "yahoo"}`. Items carry the
  broker news fields — `id`, `heading`, `article_link`, `publisher`, `published_time`
  in epoch **milliseconds**, `related_tickers` — plus `instruments`, and one story
  found for several symbols folds into a single entry listing all of them. A row
  without a headline, without an http(s) link, or without a stamp that reads as a
  plausible date is dropped, so no item ships a null `published_time`; a symbol with
  no stories answers `items: []`, not an error. `page_size` is articles per symbol (default 10,
  capped at 20 here while the route keeps the brokers' 50), answers are cached per
  (symbol, page_size) for 120 s, and mixing `YH:` ids with broker ids is 400. That
  differs from `POST /v1/quotes`, which accepts a mix, on purpose and because of the
  upstream call shape: the quote batch splits it — broker ids in one batch call, each
  `YH:` id through its own cached single quote — while news has no per-source fan-out to
  fold a mix into, since one broker call has to answer the whole request. Do not
  "unify" the two: unifying towards acceptance asks one broker's news call to answer
  `YH:` ids it cannot serve, and unifying towards refusal takes a mixed quote batch
  down, which is a working request today. The stamp
  is the feed's sort key and the app's feed reads a null one as *now*, so an undated row
  would outrank every real headline rather than merely sorting last (Yahoo serves some
  rows in seconds and some in milliseconds; a stamp already in ms is used as-is, an
  implausible one drops the row). The one-call-per-symbol fan-out stops at a
  15 s budget rather than outrunning the request deadline, and answers the symbols it
  did fetch: the fetched rows stay cached for the retry, so each poll on a slow Yahoo
  widens the feed instead of 429-ing all twenty ids. Only a request that fetched
  nothing is 429 `budget_exhausted`.
- Yahoo is **exclusive**: it never fails over to a broker and a broker id never reaches
  it. Naming a broker that is not the instrument's source (`?broker=upstox` on a `YH:`
  id, or `?broker=yahoo` on an `NSE:` id) is 400 `invalid_request`, and the other
  capabilities (`depth`, `chain`, `live`, `expired`) are 422 `capability_not_supported`.
  A pin's spelling is not significant: it is stripped and lower-cased at the routing
  seam, so `?broker=YAHOO` on a `YH:` id is served and `?broker=Yahoo` on a broker id is
  refused, and a `?broker= DHAN ` pin reaches Dhan rather than the capability's primary.
  A name that matches no configured runtime is refused the same way (`?broker=dahn` is
  400 `invalid_request`, `unknown broker: 'dahn'`), because dropping it instead hands the
  request to the capability's primary: the caller reads the other broker's book and
  believes it named its own. `POST /v1/history/batch` has no instrument of its own to
  route, so each request in it carries its own optional `broker` and a refused one is that
  item's error envelope, not the group's verdict. `POST /v1/quotes` reads the same way on
  the other axis: a pin that matches none of the ids in the body arrives as a per-id 400
  in a 200 body's `errors` map (all-`YH:` ids with `?broker=dhan` is 200, one 400 per id),
  where `GET /v1/quote/{id}` with the same mismatch is a request-level 400. Written down as
  a decision, not a surprise: a batch has no single instrument to name in a request-level
  verdict, makes no upstream call once every item is refused, and charges no bench, so the
  per-item envelope already carries everything a caller can act on. Only a pin naming the
  *source* (`?broker=yahoo` on broker ids) is a group verdict on a batch surface, because
  that refusal is about the request rather than about an instrument inside it.
- Quotes are cached for 60 s and history for 10 minutes, single-flighted per key. The
  last good quote is kept for 24 h and served with `stale: true` when Yahoo fails or
  rate-limits; a failure with no last good value is 503 (`no_healthy_broker`,
  `Retry-After` 30 s — 60 s for a 429 that states no `Retry-After`). A `Retry-After`
  the provider states is believed over the cooldown table only up to 300 s, so one
  absurd header can neither bench a runtime for days nor tell callers to come back then.
- Every upstream call passes the `chart` budget first (`YAHOO_REQUESTS_PER_MINUTE`,
  default 60/min): a local refusal is 429 `budget_exhausted` and costs no Yahoo request.
  The same 15 s request window bounds every fan-out that has no batch call — the news
  symbols, the per-instrument Yahoo ids of `POST /v1/quotes` (a count cap of 25 ids is
  ~250 s of worker when each id can still take two hosts) and the history chunk walk:
  an id the window will not reach is refused per instrument as `budget_exhausted`
  without costing a call, so a slow answer holds one executor thread for the window
  plus at most one in-flight socket read instead of for the whole batch.
  `query1` is tried first and `query2` takes the request when `query1` fails in a way
  that says nothing about the symbol.

## Portfolio (`/v1/portfolio`)

`GET /v1/portfolio` (and `GET /v1/portfolio?broker=dhan`) reports the account as
the brokers hold it: holdings, F&O positions and funds. It is read-only — the
account endpoints it touches are that session's holdings, positions and
funds/margin calls, nothing more, and no order path is reachable. It is not,
though, free of market-data cost: a row the broker does not mark is priced from
the gateway quote (see `ltp` below), and no adapter reports a mark price today, so
one poll costs the three account reads per broker **plus one batch quote call per
broker that has unpriced rows**. That batch is a **pin**: it goes to the broker that
owns the book and to nobody else — not to the quote primary, not down the configured
list — so a peer never prices another broker's holdings. A failed batch leaves its
rows `priced: false` and benches that broker's `portfolio` key, never its `quotes` one;
one poll's 429 can no longer 503 a plain quote. A broker with no batch call is priced
by up to `GATEWAY_QUOTE_FALLBACK_CAP` (default 25) single quotes **on that owner's
session**, which is the only path a pinned batch can take. Because the pin asks the
named runtime rather than the shared 60 s quote cache, each window is live provider
traffic. That whole fan-out happens once per 15 s window, not once per request.

- Response is `{"ts": <epoch ms>, "brokers": [...]}` with one entry per
  configured broker, in `GATEWAY_BROKERS` order. `YH:` is never an entry, and
  `?broker=yahoo` is 400 `invalid_request` naming the source (`yahoo serves YH:
  instruments only`) while a name that is not configured at all names the pin
  (`unknown broker: 'dahn'`) — the same two verdicts every other `broker=` surface
  gives.
- A broker entry is
  `{"broker", "currency": "INR", "account", "holdings": [...], "positions": [...]}`.
  `account` is `{"balance": available cash, "margin": margin used, "equity":
  available cash + available collateral}` from that broker's funds endpoint; any
  of the three is null when the broker does not report it.
- A row is
  `{"instrument", "symbol", "name", "quantity", "avg_price", "ltp",
  "market_value", "unrealized_pnl", "pnl_pct", "priced"}`. `instrument` is the
  canonical gateway id when the broker's symbol maps through the registry, else
  null. `symbol` is the broker's own trading symbol, which for an F&O leg is the
  underlying (`NIFTY` for every NIFTY strike). `name` is the broker's display name
  when it carries one, else — for a derivative — a label read off the canonical id
  parts (`NIFTY 24500 CE 24DEC2026`, `BANKNIFTY FUT 30DEC2026`), else null for a
  plain equity: no caller has to parse an instrument id to tell two strikes apart.
  Zero-quantity rows are dropped, shorts are kept (negative quantity).
  `ltp` is the gateway quote, and that is the live path: no adapter marks a
  position, so every row that carries a gateway id asks for a price — an unmappable
  one, with `instrument` null, never asks and never prices. A row that does carry a
  broker mark is priced from it and is left out of the batch — supported, not
  expected. With no price available `ltp`, `market_value`, `unrealized_pnl` and
  `pnl_pct` are null and `priced` is `false`.
  `market_value = quantity × ltp`, `unrealized_pnl = (ltp − avg_price) × quantity`,
  `pnl_pct = unrealized_pnl ÷ |avg_price × quantity| × 100` (null when the
  average is zero or missing).
- A broker that fails answers `{"broker": "dhan", "error": "AuthenticationError"}`
  — the exception class name only, never the message, which can carry tokens or
  provider URLs — and the response is still HTTP 200 even when every broker
  fails. A session that exposes no portfolio surface reports
  `CapabilityNotSupportedError`.
- A failure is booked on that broker under the `portfolio` capability, on the same
  cooldown table the other capabilities use (60 s for an authentication failure, 30 s
  for a 429), so a dead session is not re-read on every poll: while it cools down the
  entry names the recorded class without calling it. The pricing batch shares that key,
  so a rate-limited poll leaves a `portfolio` bench and no mark on the quote surface,
  which is exactly what `/v1/health` then shows. A capability the session simply does
  not have is not a health failure and is asked again. The state is visible in
  `/v1/health` and `/v1/brokers`: `portfolio` is one of the seeded capability keys, so
  it is listed from boot rather than appearing on whichever runtimes happen to have
  been polled.
- The whole payload is cached for 15 s per broker selection, so a polling app
  cannot fan out to both brokers on every tick. The key is the normalized selection,
  so `?broker=DHAN`, `?broker=dhan` and a padded spelling share one entry. `force` is
  not exposed.

## Fundamentals (`/v1/fundamentals`)

- `GET /v1/fundamentals/{instrument_id}` — query params: `fields` (comma-separated
  subset of float_shares, shares_outstanding, face_value, sector, industry, isin),
  `source` (`auto`/`yahoo`/`nse`, normalized), `refresh` (`1`/`true` bypasses the
  store short-circuit and the TTL cache, so a fresh row is refetched instead of
  replayed; a failed fill still falls back to the stored row, flagged `degraded`
  — the base payload may come from the TTL cache on a miss of this flag, while
  the `derived` block is always recomputed against live LTP per request).
- `POST /v1/fundamentals/batch` — body `{"instruments": ["NSE:RELIANCE", ...]}`
  (plus the same `fields`/`source`), returns `{"items": [...]}` in input order.
  One bad instrument does not sink its siblings: the failing item carries
  `{"instrument": ..., "error": {...}}` and the response stays HTTP 200. The
  whole list must be non-empty and is capped at `FUND_BATCH_MAX`
  (empty or over-cap → 400 `invalid_request`).

Reads are store-first: a fresh parquet row answers without touching a provider;
misses and stale rows trigger a provider fill that is merged (NSE authoritative
for share counts, Yahoo for sector/industry) and persisted. Answers carry
`coverage` (requested/returned/complete), `degraded` and `cached`. When the
providers are down but a stale row exists, the stale row is served with
`degraded: true` and `coverage.complete: false`. Unknown field → 422
`unsupported_field`; unknown instrument → 404 `instrument_not_found`; the layer
disabled (`FUND_ENABLED=false`) or cold with no provider selected → 503
`fundamentals_unavailable`.

The `derived` block (`market_cap`, `free_float_pct`) is computed from the live
LTP at read time and is **never stored**; without a price it returns null arms,
not an error.

Backfill runs off the hot path:
`python trading/scripts/sync_fundamentals.py --universe nifty50 [--store-dir DIR] [--dry-run]`
(or `--symbols NSE:RELIANCE,NSE:TCS`).

## Design

See `docs/superpowers/specs/2026-11-06-broker-data-gateway-design.md`.
