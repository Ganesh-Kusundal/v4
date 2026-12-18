# One API surface, one market-data stack — refactor plan

Date: 2026-12-15. Status: proposal, nothing implemented.
Evidence: four read-only agent reviews (route inventory, UI call map, layering
audit, flow traces) plus spot checks against the tree on this date. File names
are given without line numbers on purpose; check with `git grep -n`.

Sits beside `2026-12-14-architecture-remediation.md` (lake SQL through
`QueryService`, agent extraction, god functions). That plan keeps every API
shape unchanged; this one changes the API shape. Where they touch, it says so.

## 1. What port 8100 was

`tradex_gateway`: a separate FastAPI process that pooled Dhan, Upstox and Yahoo
behind `/v1/*` (quotes, history, live stream, chains, news) with failover,
cooldowns and stale-if-error caching. The Node layer on 3090 called it.

Today nothing listens on 8100. The process and the Node layer were deleted. What
is left:

- `routes/_compat_v1.py` in the main app, serving three routes: `/v1/health`,
  `/v1/brokers`, `/v1/news`.
- The gateway's whole object graph is still built at startup (`_wire_compat`
  in `fastapi_app.py`): `MarketDataRouter`, `QuoteService`, `HistoryService`,
  `LiveHub`, `ChainService`, `DepthService`, `NewsService`, `PortfolioService`,
  `FundamentalsService`, `InstrumentDirectory`.
- Only the research assistant's tools and `/v1/health` read it. The UI reads
  the same kinds of data through different code.

So "8100" is no longer a port. It is a second market-data implementation living
inside the one process.

## 2. Current state

### 2.1 Architecture today

```mermaid
flowchart TB
  UI["React UI (Vite 3090 dev / served from dist)"]
  subgraph API["One FastAPI app, port 8000 — ~105 HTTP operations, 1 WebSocket on 2 paths"]
    direction TB
    R1["bare root: /quotes /history /search /positions /holdings /account /orders /options /option-chain /safety /desk"]
    R2["/api/charts/* /api/market/* /api/lake/* /api/runs /api/agent/* /api/research-artifacts"]
    R3["/v1/health /v1/brokers /v1/news"]
    WS["/stream and /ws/stream"]
  end
  subgraph CORE["Graph A — built by runtime boot (session)"]
    FEED["FeedService + FeedRegistry"]
    ENG["ExecutionEngine + fill source"]
    HS1["HistoryService #1 (feed recovery only)"]
  end
  subgraph GW["Graph B — built by _wire_compat (old gateway)"]
    QS["QuoteService (cache, stale-if-error)"]
    HS2["HistoryService #2 (no reader)"]
    HUB["LiveHub (failover, zero subscribers)"]
    CH["ChainService / NewsService / PortfolioService / Directory"]
  end
  BR["session.broker (Paper / Dhan / Upstox)"]
  LAKE[("Parquet lake")]
  YH["Yahoo (two separate clients)"]

  UI --> R1 & R2 & R3 & WS
  R1 -- "direct broker calls, no cache" --> BR
  R2 -- "ParquetStorage / raw DuckDB in routes" --> LAKE
  R2 -- "broker fallback from the route" --> BR
  R2 --> YH
  WS --> FEED --> BR
  R1 --> ENG
  R3 --> GW
  AGENT["Assistant tools"] --> GW
  AGENT -- "lake directly" --> LAKE
  GW --> BR
  GW --> YH
```

### 2.2 Duplicates found

| Capability | Ways it is served today | Used by |
|---|---|---|
| Quote | `/quotes/{id}` → `session.broker.get_quote` (no cache, no fallback) · `QuoteService` (1 s cache, single-flight, stale-if-error) · stream snapshot (own lake fallback) | UI: first and third. Assistant: second |
| History | `/api/charts/history` (own 30 s cache, lake then direct broker) · `/history/{id}` (broker only) · `/api/lake/candles` (raw DuckDB) · `HistoryService` ×2 · assistant reads the lake directly | UI: first only. Second and third have no caller |
| Live stream | `FeedService`/`FeedRegistry` on `/stream` and `/ws/stream` · `LiveHub` (never subscribed) | UI: `/stream` |
| Instruments | `/search` · `/api/charts/symbols` · `InstrumentDirectory` · four more resolvers inside routes | UI: none of the routes |
| Option chain | `/option-chain` (no cache) · `ChainService` (10 s cache, failover) | UI: route. Assistant: service |
| Portfolio | `/positions` + `/holdings` + `/account` (engine book) · `/api/charts/account` · `/api/charts/book` · `PortfolioService` (broker's own book) | UI: first. Assistant: last — a different source |
| Health | `/health` · `/health/live` · `/health/ready` · `/v1/health` · `/safety` · `/api/charts/safety` | UI: `/v1/health`, `/safety` |
| Orders | `POST /orders`, `/orders/bracket` (rate limit, idempotency header, paper pricing, live gate) · `/desk/*` (none of those guards) | UI: desk only |
| Backtest | six entry points across chart, lake, research and assistant | UI: `/api/runs` |
| Paper pricing rule | four copies: `fastapi_app.py`, `routes/deps.py`, `routes/orders.py`, `routes/stream.py` | — |

Conventions differ too:

| Thing | Variants today |
|---|---|
| Path family | bare root, `/api/*`, `/v1/*`, `/desk/*`, `/stream` + `/ws/stream` |
| Error body | `{"error":{code,message,correlation_id}}` · lake `{"ok":false,"error":...}` · `/search` returns `[]` on failure · raw exception text in 502s |
| Timestamps | UTC seconds, epoch ms, ISO string, `str(datetime)`, IST `'YYYY-MM-DD HH:MM'` |
| Instrument key | `instrument_id`, `instrument`, `symbol`+`exchange`, bare symbol |
| Prices | floats on REST, strings on the stream |
| Ports | CLI default 8080, dev stack 8000, Vite default 3000, launch config 3090 |

### 2.3 Layering today

Package-level rules are enforced and clean (`tests/test_import_boundaries.py`,
import-linter). The break is inside `tradex_interfaces`, which has no contract:

- `routes/` is 12,143 lines. `lake_query.py` (2,324), `chart.py` (1,497),
  `stream.py` (1,435), `stream_indicators.py` (1,050), `lake_simulator.py`
  (784) hold SQL, caches, threads, strategy construction and broker calls.
- 20 of 23 route modules never call `tradex_application`.
- Routes import each other's private functions, and the assistant imports
  route modules.
- Routes construct or type-check concrete brokers (`PaperBroker`,
  `build_broker_from_env` inside `lake_query.py`).
- Broker choice and order mode are one switch (`mode = "paper" if broker is
  PAPER else "live"` in `cli.py`), so live prices cannot be combined with
  simulated orders.

### 2.4 Defects found on the way (fix in Phase 0)

1. `/v1/news` always returns 400: the UI never sends `instruments`.
2. Desk propose always returns 404: `Desk(source=lambda _cid: None)`. The
   Intraday Edge order button cannot place an order.
3. Desk bracket confirm on Paper or Upstox returns 500 instead of 422
   (`BrokerCapabilityError` not mapped). Inferred from code, not run.
4. Assistant `get_quote` on a paper session has no broker to ask
   (runtime named `paper` is not in the router's order). Inferred, not run.
5. `GET /api/market/indian-heatmap` writes desk state as a side effect.
6. `deploy/compose.yml` passes `--host 0.0.0.0` and `--api-key`; the server
   refuses the first and does not define the second.
7. `/history/{id}` keeps the oldest bars when truncating; the chart route keeps
   the newest.

Phase 0 outcome (2026-12-15): 1, 3, 4 and 7 fixed with tests
(`interfaces/tests/test_phase0_defects.py`); 4 was confirmed by a failing test
first. Not fixed, each needs a decision or is its own feature:

- 2 is a missing feature, not a bug: no route adds a candidate to desk state
  and nothing calls `assemble_candidate`, so there is nothing to propose from.
- 5 is deliberate (it is the only thing that fills desk-state sectors); left.
- 6 needs a decision on how a container is reached now that the server only
  binds loopback and has no API key.
- Ports: Vite now defaults to 3090. The API default stays 8080 (a domain
  constant the deploy files and tests agree on) while dev uses 8000.
- The route snapshot test already existed
  (`interfaces/tests/test_schema_snapshot_matches.py`).

## 3. Proposed state

### 3.1 Rules

1. **One namespace.** Every REST route under `/api/`, the WebSocket at
   `/api/stream`. Only `/health/live`, `/health/ready` and `/metrics` stay at
   the root for probes. The SPA fallback reserves exactly one prefix, and Vite
   proxies exactly one.
2. **One implementation per capability.** A route, the stream and the
   assistant all call the same service object.
3. **One object graph.** Built once in `runtime.startup.boot`, carried on the
   session. `_wire_compat` goes.
4. **Routes are adapters.** Parse, call one service, map errors. No SQL, no
   `ParquetStorage`, no broker object, no cache, no import of another route.
5. **Data source and order venue are separate settings.**
6. **One wire convention**: one error body, one timestamp format, one
   instrument key.

### 3.2 Architecture proposed

```mermaid
flowchart TB
  UI["React UI — one client: lib/client.ts + lib/stream.ts, generated types only"]
  subgraph IF["interfaces — thin adapters under /api/"]
    direction LR
    M["/api/market/*"]
    S["/api/stream (WS)"]
    O["/api/orders, /api/desk/*"]
    P["/api/portfolio"]
    A["/api/analytics/*, /api/options/*, /api/lake/*"]
    RS["/api/research/*, /api/agent/*"]
    SY["/api/system/status, /api/safety"]
  end
  subgraph SVC["services — one graph, built by runtime boot"]
    direction LR
    MD["MarketData: QuoteService, HistoryService, ChainService, NewsService, InstrumentDirectory (market_data)"]
    FEED["FeedService + FeedRegistry (market_data)"]
    APP["Use cases: orders, desk, portfolio, overview (application)"]
    QRY["Lake queries: QueryService (duck_analytics)"]
    ENG["ExecutionEngine (execution)"]
  end
  DATA["Data broker: Dhan / Upstox / none — read-only"]
  VENUE["Order venue: simulated fills / live broker"]
  LAKE[("Parquet lake")]
  YH["Yahoo (one client)"]
  AGENT["Assistant tools"]

  UI --> IF
  M --> MD
  S --> FEED
  O --> APP
  P --> APP
  A --> QRY
  SY --> APP
  AGENT --> MD & APP & QRY
  APP --> ENG --> VENUE
  APP --> MD
  MD --> LAKE & DATA & YH
  FEED --> DATA
  QRY --> LAKE
```

### 3.3 Target route map

| New path | Replaces | Service behind it |
|---|---|---|
| `GET /api/market/quotes/{id}` | `/quotes/{ex}:{sym}` | `QuoteService` |
| `GET /api/market/history/{id}` | `/api/charts/history`, `/history/{id}`, `/api/lake/candles` | `HistoryService` |
| `GET /api/market/instruments?q=` | `/search`, `/api/charts/symbols` | `InstrumentDirectory` |
| `GET /api/market/option-chain/{u}`, `/future-chain/{u}` | `/option-chain`, `/future-chain` | `ChainService` |
| `GET /api/market/news` | `/v1/news` | `NewsService` |
| `GET /api/market/overview`, `/heatmap` | `/api/market/overview`, `/api/market/indian-heatmap` | application overview |
| `GET /api/market/restrictions/{id}` | `/api/intraday/restrictions` | unchanged |
| `WS /api/stream` | `/stream`, `/ws/stream` | `FeedRegistry` |
| `/api/orders`, `/api/orders/bracket`, `/api/orders/{id}` | `/orders*`, `/desk/orders/{id}/cancel` | application orders |
| `/api/desk/*` | `/desk/*` | application desk |
| `GET /api/portfolio` (+ `/export.csv`) | `/positions`, `/holdings`, `/account`, `/api/charts/account`, `/api/charts/book` | one portfolio use case |
| `/api/analytics/*` | `/api/charts/indicators*`, `transforms`, `profiles`, `seasonality`, `scanner/run`, `backtest`, `strategies` | analytics / strategy |
| `/api/options/*` | `/options/*` | unchanged |
| `/api/lake/*` | same paths, minus `candles` | `QueryService` (remediation plan Task 2) |
| `/api/research/runs*`, `/api/research/artifacts*` | `/api/runs*`, `/runs/{id}/status`, `/api/research-artifacts*` | unchanged |
| `/api/agent/*` | same | unchanged |
| `GET /api/system/status` | `/v1/health`, `/v1/brokers`, `/extensions` | readiness + feed + broker capabilities |
| `/api/safety*` | `/safety*`, `/api/charts/safety` | unchanged |
| `/health/live`, `/health/ready`, `/metrics` | same (`/health` folds into `/health/live`) | unchanged |

Wire convention: errors are always `{"error":{code,message,correlation_id}}`;
market timestamps are epoch milliseconds UTC in a field named `ts`; the
instrument key is `instrument` holding `EXCHANGE:SYMBOL`; prices are JSON
numbers on REST and stream alike.

### 3.4 Flows, today and proposed

**Live tick**

```mermaid
sequenceDiagram
  participant B as Broker socket
  participant F as FeedService
  participant Bus as Reactive bus
  participant W as /api/stream
  participant U as StreamClient → useLiveQuotes
  B->>F: quote
  F->>Bus: publish
  Bus->>W: per-stream filter, queue, seq stamp
  W->>U: quote frame
  Note over B,U: Unchanged path. What changes — the data broker is real even when orders are simulated, the snapshot comes from QuoteService, and LiveHub is removed.
```

**Quote and history**

```mermaid
sequenceDiagram
  participant U as UI / assistant / stream snapshot
  participant R as /api/market/*
  participant S as QuoteService / HistoryService
  participant L as Lake
  participant D as Data broker
  U->>R: request
  R->>S: one call
  S->>S: fresh cache? single-flight
  S->>L: history — lake first
  S->>D: quote, or history the lake lacks (health-gated)
  S-->>R: value + source + stale/coverage flags
  R-->>U: one shape
  Note over U,D: Today the UI path skips S entirely (route → broker, no cache, no fallback) and only the assistant gets S.
```

**Order**

```mermaid
sequenceDiagram
  participant U as UI
  participant R as /api/desk/* or /api/orders
  participant A as application.orders (one submit use case)
  participant E as ExecutionEngine
  participant V as Venue (simulated or live)
  U->>R: propose → confirm, or place
  R->>A: request + idempotency key
  A->>A: rate limit, mode gate, live-orders gate, reference price
  A->>E: submit
  E->>E: kill switch, feed gate, idempotency, risk
  E->>V: fill source
  V-->>U: order and fill events on /api/stream
  Note over U,V: Today the guards on line 3 live in the /orders route only, so the desk path (the one the UI uses) skips them.
```

## 4. Phases

Each phase ships on its own and leaves the app working.

### Phase 0 — safety net and defects

- Snapshot test of the full route list (method + path) from the OpenAPI
  schema, so every later add or remove is a reviewed diff.
- Fix defects 1–7 from section 2.4.
- One port story: API 8000, UI dev 3090, as defaults in `cli.py`,
  `vite.config.ts`, `dev_stack.sh`, compose.

### Phase 1 — one market-data graph (no API change)

- Build `QuoteService`, `HistoryService`, `ChainService`, `NewsService`,
  `InstrumentDirectory`, `MarketDataRouter` once in `runtime.startup.boot`
  (it already builds half of them for feed recovery) and expose them on the
  session.
- Point `/quotes`, `/api/charts/history`, `/option-chain`, `/search`, the
  stream snapshot, paper marks and the assistant tools at those services.
- Delete `_wire_compat`, `wire_compat_state`, the second `BrokerRuntime`, the
  second Yahoo client, `app.state.history/depth/expired`, the dead helpers in
  `_compat_v1.py`, and `chart.py`'s private history cache.
- Paper reference price: one function in one place, used by all four sites.
- `LiveHub`: remove (see decision 2).

Phase 1 progress (2026-12-15):

- Done: `/quotes` answers from `QuoteService`; the stream's own lake fallback
  for paper quotes is gone (the broker's reference price is the one paper
  price source); ten dead helpers removed from `_compat_v1.py`.
- Moved to Phase 3: option chain, history and search. Each service returns a
  different shape from its route, so switching now means writing a mapper that
  Phase 3 throws away. They switch when the new `/api/market/*` paths land.
- Correction: `app.state.history`, `depth` and `expired` have no production
  reader but ~30 tests in `market_data/tests` reach the services through them
  (`gateway_support.py`). Removing them means moving that construction into
  the test support first.
- Still open: build the graph once in `runtime.startup.boot` (today runtime
  and `_wire_compat` each build a router and directory), the second Yahoo
  client, and `LiveHub` (decision 2).

### Phase 2 — split data source from order venue

- `tradex serve --data dhan|upstox|none --orders paper|live`
  (`--broker X` stays as shorthand for the two current combinations).
- Data broker is built with order operations disabled. Paper cash comes from
  the engine, never from the data broker's account.
- Result: live prices in the UI with simulated orders. Replaces every
  `isinstance(broker, PaperBroker)` in routes with a session property.

### Phase 3 — the `/api/` namespace

- Mount every router at its section 3.3 path. Keep each old path as an alias
  to the same handler, marked deprecated in the schema and counted in a
  metric.
- Apply the wire convention to the new paths only; aliases keep old shapes.
- Regenerate `interfaces/contracts/schema.json` and
  `vibe-trading/shared/generated/api.ts`; add an `npm run gen:api` script.

### Phase 4 — UI on the one surface

- All calls through the `api` facade; `intradayEdge.ts` stops calling
  `client.ts` directly.
- Types from the generated file only; empty the `wireTypeExceptions` list.
- Type path strings against the generated `paths` so a wrong path fails `tsc`.
- Vite proxy: one `/api` entry with `ws: true`. The page-vs-API path
  collisions (`/options`, `/portfolio`) disappear by construction.
- Stop polling what the stream already delivers (chart sidecar 60 s, Intraday
  Edge prices) while status is `live`.
- Delete unused wrappers, unimported `shared/` modules, and "gateway" / "BFF" /
  "Yahoo" names that no longer describe what the code does.

### Phase 5 — remove the old surface

- Delete aliases once the alias-hit metric reads zero in a full UI pass.
- Delete endpoints with no caller (see decision 3).
- Extend `tests/test_removed_surfaces.py`: no route outside `/api/`,
  `/health/*`, `/metrics`.
- SPA fallback reserves `/api/` only.

### Phase 6 — thin routes, enforced

- Move logic out of `chart.py`, `stream.py`, `stream_indicators.py`,
  `lake_query.py`, `lake_simulator.py` into `market_data`, `analytics`,
  `duck_analytics` and `application`. Coordinate with remediation plan Tasks
  2, 3, 4, 6, which already cover the lake SQL and the assistant.
- New architecture tests: a route module may not import `duckdb`,
  `ParquetStorage`, a concrete broker class, or another route module; add an
  import-linter contract for `tradex_interfaces.routes`.

## 5. Decisions needed from the owner

1. **Prefix.** `/api/...` unversioned (recommended: one user, one UI, shipped
   together) or `/api/v1/...`.
2. **Live path.** Keep `FeedService` and delete `LiveHub` (recommended: it is
   the path in use, it is wired to the engine's feed gate and recovery, and
   `CLAUDE.md` already records that venues disagree on ~40% of minute bars, so
   mid-session broker switching is unwanted). The alternative is to move the
   UI onto `LiveHub` to get cross-broker failover, which needs two data
   brokers per session.
3. **Endpoints nobody calls.** `/api/charts/backtest`, `workspace*`, `book`,
   `account`, `transforms`, `profiles`, `strategies`, `/api/lake/query`,
   `gap-sync*`, `momentum`, `intraday-screener/run|backtest`,
   `simulate*`, `/future-chain`, `/extensions`, `/v1/brokers`,
   `/api/agent/entities*`, `reports`. Recommended: delete the ones that
   duplicate another route; keep compute endpoints the assistant or tests
   use, under `/api/analytics/`.
4. **Lake error body.** Moving `/api/lake/*` from `{"ok":false,...}` to the
   standard error body contradicts the remediation plan's "no response shape
   change" rule. Recommended: change it in Phase 3 and amend that rule.

## 6. Risks

- Timestamp change on history is the riskiest single edit: the chart code
  assumes UTC seconds of IST wall clock. Covered by the alias period and one
  conversion point in the UI client.
- With a real data broker and simulated orders, anything that still asks the
  broker for account, order book or bracket capability would show real
  account data in a paper session. Phase 2 must route those to the engine.
- `HistoryService` treats naive timestamps as UTC in one helper and IST in
  another; settle that before it becomes the only history path.
- Not verified by running: defects 3 and 4, pass/fail state of the
  architecture gates today, and anything against a live broker.

### Phase 1 progress — graph move (2026-12-15, uncommitted)

- `tradex_market_data.graph.build_market_graph` builds config, runtimes
  (session broker + Yahoo), directory, router and history service once.
- `boot` calls it in `_compose_live_feed` and hangs the result on
  `session.market_graph`; feed recovery uses its history service.
- `_wire_compat` / `wire_compat_state` reuse the session's graph, so the API and
  recovery share one router (one set of broker health and cooldown state).
  A hand-built session (tests, `gateway_support.py`) still gets a private graph.
- Two differences from the old app-side graph: the shared router does not feed
  the `/v1` event counters (`_Metrics.inc`), and the shared history service runs
  without the app's batch executor and request timeout.

### Phase 1 complete (2026-12-15)

- **Decision 2 taken: `LiveHub` is deleted.** `feed/hub.py` and the four
  modules only it used (`connection_manager`, `connector_workers`,
  `rebalance_actor`, `freshness`) are gone with their tests, and the two
  hub-only `FeedState` members (`SWITCHING`, `NO_FEED`). `/v1/health` keeps
  the `feed` key as `{}`. `FeedService` on `/stream` is the one live path.
  Cross-broker live failover no longer exists anywhere in the tree.
- **One Yahoo client.** The overview loader uses the graph's Yahoo broker
  (`market_overview.bind_yahoo`); it builds its own only without an app
  (the agent MCP server).
- **Test-only services left the app.** `app.state.history/depth/expired`,
  `run_history` and the batch/history executors are built in
  `market_data/tests/gateway_support.py`, not in `_wire_compat`.
- Still open from the graph move: the shared router does not feed the `/v1`
  event counters.

### Phase 2 built (2026-12-15, uncommitted, not yet run against a real broker)

- `tradex serve --data dhan|upstox|none --orders paper|live`; `--broker X`
  alone keeps its meaning. `--orders paper --data dhan` is the new
  combination; it runs in one process (no `--workers`/`--reload`).
- `boot(data_broker=...)`, paper only. The data broker is built with order
  operations disabled; the live feed, the market graph and the instrument
  master refresh read from it. `session.data_broker` is it, or the session
  broker when there is none.
- **Owner decision: paper orders stay open.** The data feed has its own
  `FeedReadiness`; the engine's order gate keeps paper's vacuous READY, so a
  stale feed or a closed market never refuses a paper order.
- Data routes (`search`, option/future chain, history fallback, stream
  snapshot and depth, restrictions) read `data_broker(session)`.
- Paper fills price from the data broker's last trade (2 s cache), the lake's
  close when the venue call fails.
- The portfolio stays the paper book: the data broker's real account is not
  shown as holdings.
- Not done: the three `isinstance(broker, PaperBroker)` checks in
  `fastapi_app.py`, `deps.py` and `orders.py` stay, because they ask "are
  orders simulated", which is still answered by the order broker's type.

### Phase 2 manual run (2026-12-15, market open)

Run against both brokers through `build_broker_from_env` (auth handled by it),
`--orders paper --data upstox` then `--data dhan`:

- Both: `/quotes` live with bid/ask/volume, search, option and future chains,
  `/v1/health` names the data broker, `/account` and `/positions` are the paper
  book, the stream acks `feed.live=true` and delivers ticks (Upstox 123 in 9 s,
  Dhan 125 in 10 s, three symbols). Market Overview cards show LIVE.
- Fixed from the run: `tradex` boots a plain paper session before `serve`;
  the new mode now stops it first instead of running two books on one journal.
- Fixed from the run: marking a paper position cost one venue REST call per
  poll (about 1 s on Dhan). The reference price now uses the feed's last tick,
  then a 5 s cached venue call, then the lake.
- Not tested: a paper order fill. The kill switch in the paper journal is on
  and was left alone.
- Seen once, not reproduced: a resumed stream socket that got no ticks for
  about 16 s; and one long-open UI tab reconnecting every second until reload.

### Phase 2 follow-up: every available broker behind one data path (2026-12-15)

Supersedes the single `data_broker` wording above.

- `boot(..., data_brokers={name: adapter})` (paper only). Each is connected; one
  that fails to connect is logged and dropped; none left is a boot error.
- `build_market_graph({name: adapter})` builds one router over all of them.
  `GATEWAY_PRIMARY_*` decide who is asked first per capability (defaults: quotes
  and history Upstox; depth, chain and the live stream Dhan).
- `session.data_broker` is a `FailoverBroker`: quote, ltp, batch, search,
  history, depth and chain calls go through `MarketDataRouter.call`, so a failing
  broker is benched for its cooldown and the next one answers.
- `tradex serve --orders paper --data auto` builds both through
  `build_broker_from_env` (read-only) and uses whoever signs in.
- Measured with both real brokers, market open: quotes 60-160 ms (Upstox),
  option chain from Dhan, 104 stream ticks in 8 s, positions marked live.
- The live tick stream runs on one broker at a time (`primary_live` first).
  `FeedService.check_stale` moves it when EVERY ticked symbol is stale during
  market hours: it re-subscribes the wanted set on the next connected broker
  (`set_brokers`), then drops the old subscription. It does not move back by
  itself, and it leaves a broker only after that broker has delivered a tick.
  Measured with real brokers: 29 ticks in 8 s on Dhan, forced stale, 39 ticks
  in 8 s from Upstox.
- Not covered: Dhan's adapter answers a rate-limited option chain from its master
  file instead of raising, so the router never sees that failure.

### Phase 3 built (2026-12-15, uncommitted)

- **One table**: `interfaces/src/tradex_interfaces/api_namespace.py` holds old
  path -> new path. `include_router(app, router)` adds each route again at its
  new path (same handler, same dependencies) and marks the old one deprecated.
  57 old paths are deprecated; every live route is under `/api/` except
  `/health/live`, `/health/ready`, `/metrics`.
- **Alias metric**: `api_alias_hits_total{path=...}` on `/metrics`, counted by
  a plain ASGI middleware (REST) and in the stream handshake (`/stream`,
  `/ws/stream`).
- **New routes on the wire convention** (`routes/surface.py`, `portfolio.py`):
  `/api/market/quotes/{instrument}`, `/api/market/history/{instrument}`,
  `/api/portfolio`, `/api/system/status`, and `WS /api/stream`.
- **Decisions taken as recommended**: 1 (`/api/`, unversioned). Decision 4 is
  NOT taken: `/api/lake/*` keeps its `{"ok": false}` error body, because those
  paths do not move and there is no alias to protect a caller.
- **My calls, not in section 3.3**: `/day-state` -> `/api/system/day-state`;
  `/api/charts/workspace*` left where it is (decision 3).
- **Not done**: routes that only moved keep their old response shapes
  (instruments, chains, orders, desk, analytics, research, safety); history
  bars use `t`, not `ts`; `/api/stream` frames are unchanged (prices are still
  strings).
- `vibe-trading/shared/generated/api.ts` is regenerated with the locked
  `openapi-typescript@7.13.0` through `npx` (`npm run gen:api`). `npm install`
  itself fails on an older conflict: `@testing-library/jest-dom@8` wants
  vitest 5, the project pins vitest 3.

### Phase 4, first slice (2026-12-15, uncommitted)

- Every UI call goes to an `/api/` path; the stream connects to `/api/stream`.
  Quotes, portfolio and status use the new routes and shapes
  (`/api/market/quotes`, `/api/portfolio`, `/api/system/status`).
- `client.ts` types the path argument as `ApiUrl`, built from the generated
  `paths`: a path outside `/api/` or not in the schema fails `tsc`.
- Vite proxy is one entry, `/api` with `ws: true`.
- Backend change this needed: `/desk/orders/{id}/cancel` now has the twin
  `/api/desk/orders/{id}/cancel` (it was "no twin" in Phase 3).
- A full pass of the dev UI (overview, portfolio, status, options, reports,
  artifacts, Intraday Edge) hit no deprecated path except chart history.
- Still open in Phase 4: chart history stays on `/api/charts/history` (the new
  history route does not resample for charts); `intradayEdge.ts` still calls
  `client.ts` directly; `wireTypeExceptions` is not empty; polling that the
  stream already covers is not removed; unused wrappers are not deleted. The
  built `vibe-trading/dist` is stale and still uses the old paths.

### Phase 4, second slice (2026-12-15, uncommitted)

- Chart history reads `/api/market/history/{instrument}`. Checked against the
  old chart route first: 5m 450/450, 15m 150/150, 1d 6/6 bars identical, and
  `t/1000` equals the old `time` exactly (true UTC, no IST shift).
- `lib/intradayEdge.ts` no longer calls `lib/client.ts`; its 8 calls go through
  new thin `api.*` methods, so `lib/api.ts` is the one caller of the client.
- Deleted: `shared/{marketView,openuiSpec,provenance,schemas}.ts` (no importers)
  and the unused `api.getRunStatus`, `refreshPortfolio`, `getQuote`.
- Not done, with the reason:
  - `wireTypeExceptions` stays. Emptying it raises 9 violations, all UI
    view-model interfaces over desk/lake responses the schema types as loose
    objects. Needs typed desk/lake responses (Phase 6).
  - The polls stay (sidecar bars every 60 s; Intraday Edge heatmap, screener,
    breadth). The stream does not deliver that data today, so removing them
    needs a stream-bar feature, not a cleanup.
- Checks: tsc 0 errors, lint-ui clean, 703/703 frontend tests; on the dev UI the
  Intraday Edge page loads from `/api/desk/state`, `/api/lake/*`,
  `/api/market/heatmap` and history returns 1500 5m bars from the datalake.

### Phase 5, first slice (2026-12-15, uncommitted)

- The 42 old paths whose handler only moved are gone: each route module now
  declares its `/api/` path, and the twin-making code in `api_namespace.py` is
  deleted. `/ws/stream` and `/stream` are gone; the stream is `/api/stream`.
- The assistant's own tools called five old paths (`/api/charts/indicators*`,
  `scanner/run`, `seasonality`, `/safety`, `/day-state`). A UI pass would not
  have shown them in the alias metric. Moved to the new paths.
- SPA fallback reserves `/api/`, `/health`, `/metrics` only.
- 48 test files rewritten to the new paths (path strings only).
- Left: the 15 paths in `api_namespace.REPLACED`. A different route replaces
  each one, so their tests need porting to the new response shape before the
  handlers can go. Zero alias hits on them over a full UI pass.
- Checks: `interfaces/tests` 389 passed; `trading/tests/interface` 678 passed,
  26 failed (the same lake-golden and kill-switch baseline); frontend tsc 0
  errors, lint clean, 703/703; rebuilt `dist` served on :8000, seven pages
  walked, alias metric empty, old paths 404, `/api/stream` opens.

### Phase 5, second slice (2026-12-15, uncommitted)

- The last 15 old paths are gone, with their handlers, the helpers only they
  used, eight response models, and `api_namespace.py` itself (no aliases are
  left to count). Routes outside `/api/`: `/health/live`, `/health/ready`,
  `/metrics`. Guard: `tests/test_removed_surfaces.py`.
- One entry in the Phase 3 table was wrong. `/api/charts/safety` was not
  replaced by `/api/safety`: it is the AC-17 safety report (unknown orders,
  reconciliation, feed). Kept, at `/api/safety/report`.
- Porting the tests found three things the old routes did and
  `/api/portfolio` did not; all fixed in the new route:
  - a failed funds call returned an error instead of the book (now
    `account: null`, positions still served);
  - a broker reporting no margin or equity crashed it (figures are now
    nullable: unknown is null, never zero);
  - a session with no broker object crashed it.
- Deleted with no replacement (no caller but their own tests): datalake symbol
  listing (`/api/charts/symbols`), `/api/lake/candles` with its parity suite
  and golden, the chart-history response cache, the chart order-type map.
- Tests deleted rather than ported, because the behaviour went with the route:
  chart-history interval validation, resample parity against a direct series,
  indicator points aligned to chart-history bars, holdings filtering of flat
  positions, `mark_stale` on a position row.

### Phase 6, first slice (2026-12-15, uncommitted)

- Enforcement is in: `tests/test_thin_routes.py`. A route module may not
  import `duckdb`, `ParquetStorage`, a concrete broker, or another route
  module. Today's 9 offending modules are listed in `KNOWN`, which only
  shrinks. Checked by planting `import duckdb` in `health.py`: it fails.
- No logic was moved. Every move Phase 6 names is already specified in
  `2026-12-14-architecture-remediation.md` (Task 2 lake_query, Task 3
  lake_simulator, Task 4 the assistant package, Task 6 chart and stream), and
  none of those tasks has started. Doing them here a second way would collide.
- Two blockers for the lake tasks, both for the owner:
  1. Their gate is "the lake parity suites pass unmodified", and those suites
     are red for a data reason: the goldens pin 501 symbol directories and the
     lake now holds 511 (ten parity tests fail on recorded values). A SQL
     migration cannot be proven output-preserving until the goldens are
     re-captured or the lake is pinned.
  2. Phase 5 deleted `/api/lake/candles`, `_run_candles` and
     `test_lake_candles_parity.py`. Remediation Tasks 2 and 4 still name all
     three (`candles(...)` in the `LakeTools` protocol). Either those tasks
     drop candles, or the function comes back without its route.
- Not added: the import-linter contract for `tradex_interfaces.routes`. It
  would repeat the AST test with the same nine exceptions as ignore lines.

### Lake parity goldens re-captured (2026-12-16, uncommitted)

- Why they were red: the lake changed for two known reasons. Eleven index and
  ETF benchmark series share it since 2026-12-14, and the session tail
  (15:15-15:29) was filled, so anchor partitions grew by 90 rows and daily
  closes moved to the 15:29 bar.
- Re-captured `intraday`, `intraday_sl_tp`, `momentum`; pins updated (anchor
  rows 7875 / 3750, ceiling 2026-12-14, scanner closes 1187.0 / 2050.6). The
  suites' own counts now leave the benchmarks out, as the routes do.
- One code fix on the way: `/api/lake/momentum` was the only whole-lake screen
  that evaluated the benchmarks as stocks (universe 511). It now excludes
  them, like the others (universe 500).
- `test_tied_scores_are_ordered_by_symbol` is skipped: today's top 50 has no
  two equal scores, so the tie-break order is not demonstrated on this data.
- Open, not fixed: the captured `backtest` case of
  `/api/lake/intraday-screener/backtest` went from 25 sample trades to none
  (`sl_tp` from 25 to 10). That is a code change, not data: the route now runs
  the `bracket_breakout` driver and the capture logs "Risk check failed for
  order". No test compares those three golden cases, which is why nobody saw it.
- Lake suites: 78 passed, 2 skipped, 0 failed.
