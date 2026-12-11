# Route table — `interfaces/src/tradex_interfaces/` (working tree, 2026-12-11)

Extracted with an AST walk over every decorator and `add_api_route` call, then read by hand.
**69 routes: 68 HTTP + 1 WebSocket.** Paths below are relative to `interfaces/src/tradex_interfaces/`.

Reading the columns:

- **Model today** — `response_model=` on the decorator. "bare dict" means the handler returns `dict`/`list[dict]`/`Any` with no model.
- **Auth today** — `auth` = `require_auth` (`auth/deps.py:93`), `csrf` = `require_csrf_if_session` (`auth/deps.py:132`), `rl` = `rate_limit_money` (`auth/rate_limit.py:140`). `require_session(...)` in `routes/deps.py:23` is the *trading* session dependency, not auth, and is not listed.
- **Fate** — what the design and plan say. A fate marked **(P)** is my proposal: neither document names that route, so the owner must decide.
- **Owner** — from `file-manifest.csv`.

Fate totals: **keep 54 · merge 6 · becomes REST run command 5 · moves under stream envelope 1 · delete 3.**
Model totals: 28 routes have a `response_model` (one of them is a bare `list`); 41 have none.

## Auth — `auth/routes.py` (prefix `/auth`, router `:35`)

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/auth/session` | `auth/routes.py:66` | bare dict | none | delete | W4F | |
| POST | `/auth/login` | `auth/routes.py:101` | bare dict | login limiter (`:121`) | delete | W4F | |
| POST | `/auth/logout` | `auth/routes.py:163` | bare dict | csrf | delete | W4F | |

## App-level — `fastapi_app.py`

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| WS | `/ws/stream` | `fastapi_app.py:467` | none | origin check `:474-481`; session cookie `:491-497`; `?api_key=` `:500-508`; second key check in `routes/stream.py:282-287` | moves under stream envelope → `/stream?stream=&from_seq=` | INT W3D W4F | Body is `ws_stream` at `routes/stream.py:222`. `_AuthProxyApp` (`:440-465`) exists only to defeat the second key check |
| GET | `/metrics` | `fastapi_app.py:537` | none (raw `Response`) | inline `require_auth` `:541-545`; loopback-only when no key `:550-554` | keep | INT W3D W4F | Prometheus text; exempt from the response-model guard by design. Auth call must go in W4F |

## Account, portfolio, health, extensions

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/account` | `routes/account.py:16` | `AccountResponse` | none | keep | W1E W4A | Duplicate of `/api/charts/account` |
| GET | `/positions` | `routes/portfolio.py:21` | `list[PositionResponse]` | none | keep | W1E W4A | |
| GET | `/holdings` | `routes/portfolio.py:60` | bare `list` | none | keep | W1E W4A | `HoldingRow` (`contracts.py:352`) exists and is unused |
| GET | `/health` | `routes/health.py:16` | `HealthResponse` | none | keep | W1E W4A | |
| GET | `/health/live` | `routes/health.py:21` | `HealthResponse` | none | keep | W1E W4A | |
| GET | `/health/ready` | `routes/health.py:26` | `HealthResponse` | none | keep | W1E W4A | |
| GET | `/extensions` | `routes/extensions.py:18` | bare dict | none | keep | W1E W4A | `ExtensionsResponse` (`contracts.py:359`) exists and is unused |

## Market data — `routes/market_data.py`

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/quotes/{exchange}:{symbol}` | `:27` | `QuoteResponse` | none | keep | W1E W4A | |
| GET | `/search` | `:89` | `list[SearchResultItem]` | none | merge into `GET /api/charts/symbols` **(P)** | W1E W4A | Two instrument-search routes; neither document picks one |
| GET | `/history/{instrument_id}` | `:115` | `list[HistoryBar]` | none | merge into `GET /api/charts/history/{exchange}:{symbol}` | W1E W4A | Design: "two of the three history routes" are deleted. The third is in `gateway/` |
| GET | `/option-chain/{underlying}` | `:165` | `OptionChainResponse` | none | keep | W1E W4A | W4C (options math) will need this file — see interfaces.md |
| GET | `/future-chain/{underlying}` | `:216` | `FutureChainResponse` | none | keep | W1E W4A | |

## Orders — `routes/orders.py`

All six are mounted with `rl` at `fastapi_app.py:401-404` (a no-op on GET). The four mutations add `_mut_deps` (`:394-400`): `auth`, `csrf`, the replay-guard binder and the audit dependency.

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/orders` | `:164` | `list[OrderResponse]` | rl (no-op) | keep | W1E W4A | |
| GET | `/orders/{order_id}` | `:185` | `OrderResponse` | rl (no-op) | keep | W1E W4A | |
| POST | `/orders` | `:402` (handler `:200`) | `OrderResponse` | auth, csrf, rl | keep | W1E W4A | W1E T6: REJECTED → 422 |
| POST | `/orders/bracket` | `:409` (handler `:235`) | `OrderResponse` | auth, csrf, rl | keep | W1E W4A | W1E T1: key-reuse mismatch → 409 |
| PUT | `/orders/{order_id}` | `:416` (handler `:278`) | `OrderResponse` | auth, csrf, rl | keep | W1E W4A | W1E T2: exact instrument or reject (`:299` picks the first search hit) |
| DELETE | `/orders/{order_id}` | `:423` (handler `:325`) | `OrderResponse` | auth, csrf, rl | keep | W1E W4A | |

The audit dependency calls `audit_identity` (`:369`) from `auth/`; it must be rewritten, not just unwired, when `auth/` goes.

## Chart — `routes/chart.py` (prefix `/api/charts`, router `:396`)

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/api/charts/symbols` | `:456` | `SymbolsResponse` | none | keep | W1E W4A | |
| GET | `/api/charts/history/{exchange}:{symbol}` | `:478` | `HistoryResponse` | none | keep (the surviving history route) | W1E W4A | Design cites it as `chart.py:442`; it is at `:478` now |
| GET | `/api/charts/indicators` | `:557` | `IndicatorCatalogueResponse` | none | keep | W1E W4A | |
| POST | `/api/charts/indicators/compute` | `:580` | `IndicatorComputeResponse` | auth | keep | W1E W4A | |
| POST | `/api/charts/transforms/{transform_id}` | `:665` | `SeriesTransformResponse` | auth | keep | W1E W4A | |
| POST | `/api/charts/profiles/{profile_id}` | `:697` | `ProfileResponse` | auth | keep | W1E W4A | |
| POST | `/api/charts/seasonality` | `:734` | `SeasonalityResponse` | auth | keep | W1E W4A | |
| GET | `/api/charts/book` | `:811` | `BookResponse` | none | merge into `GET /snapshot` **(P)** | W1E W4A | Orders + positions snapshot; the model's fields are `list[dict[str, Any]]` (`contracts.py:282-283`), so it is typed in name only |
| GET | `/api/charts/account` | `:866` | `ChartAccountResponse` | none | merge into `GET /account` **(P)** | W1E W4A | Second account route |
| GET | `/api/charts/strategies` | `:942` | `StrategiesResponse` | none | keep | W1E W4A | Must read the one registry (W1E) |
| GET | `/api/charts/safety` | `:1000` | `SafetyWireResponse` | none | keep | W1E W4A | Overlaps the envelope's `risk`/`day`/`feed` events |
| POST | `/api/charts/backtest` | `:1020` | bare dict | auth, csrf | becomes REST run command (`POST /runs`, 202 + run id) | W1E W4A | W1E T3; W4A T5. `BacktestResponse` (`contracts.py:144`) unused |
| POST | `/api/charts/scanner/run` | `:1144` | bare dict | auth, csrf | becomes REST run command (202 + run id) | W1E W4A | W1E T7; W4A T5. `ScannerRunResponse` (`contracts.py:317`) unused |
| GET | `/api/charts/workspace` | `:1336` | bare dict | none | keep | W1E W4A | `WorkspaceSummary` (`:332`) unused |
| GET | `/api/charts/workspace/{layout_id}` | `:1341` | bare dict | none | keep | W1E W4A | `WorkspaceDetail` (`:340`) unused |
| PUT | `/api/charts/workspace/{layout_id}` | `:1349` | bare dict | auth, csrf | keep | W1E W4A | `WorkspacePutResponse` (`:344`) unused |
| DELETE | `/api/charts/workspace/{layout_id}` | `:1381` | none (204) | auth, csrf | keep | W1E W4A | |

## Lake — `routes/lake_query.py` and `routes/lake_simulator.py` (prefix `/api/lake`)

Every lake route returns a bare dict. Failures are reported as HTTP 200 with `{"ok": false, ...}`: 15 such returns in `lake_query.py`, 2 in `lake_simulator.py` (for example `lake_query.py:2073-2076`).

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| POST | `/api/lake/query` | `lake_query.py:2080` | bare dict | auth | keep | W1E W4A | Free SQL; guarded in `duck_analytics` (W4D T3) |
| POST | `/api/lake/breadth` | `lake_query.py:2089` | bare dict | auth | keep | W1E W4A | |
| POST | `/api/lake/momentum` | `lake_query.py:2100` | bare dict | auth | keep | W1E W4A | |
| POST | `/api/lake/intraday-screener` | `lake_query.py:2114` | bare dict | auth | merge into `/api/lake/intraday-screener/run` **(P)** | W1E W4A | Two screener routes; W1E T8 and W2C T4 make one predicate set |
| POST | `/api/lake/intraday-screener/run` | `lake_query.py:2126` | bare dict | auth | keep | W1E W4A | W1E T8 |
| POST | `/api/lake/intraday-screener/backtest` | `lake_query.py:2135` | bare dict | auth | becomes REST run command | W1E W4A | SQL backtest CTEs (`:1236`) deleted by W4A T6 |
| POST | `/api/lake/candles` | `lake_query.py:2144` | bare dict | auth | merge into `GET /api/charts/history/...` **(P)** | W1E W4A | A fourth bar-serving route the design's count of three leaves out |
| POST | `/api/lake/gap-sync` | `lake_query.py:2151` | bare dict | auth | keep (as the "start a sync job" command) | W1E W4A | Starts a thread and builds a broker inside the route file |
| GET | `/api/lake/gap-sync/status` | `lake_query.py:2193` | bare dict | auth | keep (as the job-status query) | W1E W4A | |
| POST | `/api/lake/simulate` | `lake_simulator.py:222` | bare dict | auth | becomes REST run command | W1E W4A | Own economics (`simulate`, `:931`) deleted by W4A T6 |
| POST | `/api/lake/simulate-portfolio` | `lake_simulator.py:268` | bare dict | auth | becomes REST run command | W1E W4A | Same |
| POST | `/api/lake/correlation` | `lake_simulator.py:464` | bare dict | auth | keep | W1E W4A | |

## Intraday — `routes/restrictions.py`

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/api/intraday/restrictions/{exchange}:{symbol}` | `:73` | bare dict | auth | keep | W1E W4A | A desk gate input; W4B will need it |

## Agent — `routes/agent.py` (prefix `/api/agent`, router `:72`, router-level `auth` at `:75`)

All 16 are kept and all 16 lack a response model. Request bodies are typed (`SessionCreate :79`, `MessageIn :83`, `EntityPut :88`, `ReportIn :379`).

| Method | Path | Line | Model today | Auth today | Fate | Owner | Note |
|---|---|---|---|---|---|---|---|
| GET | `/api/agent/tools` | `:131` | bare dict | auth | keep | W1E W4A | |
| GET | `/api/agent/coverage` | `:137` | bare dict | auth | keep | W1E W4A | |
| GET | `/api/agent/models` | `:152` | bare dict | auth | keep | W1E W4A | Model catalogue is a constant in this file (`:48`); W4D T4 needs it |
| POST | `/api/agent/sessions` | `:163` | bare dict | auth, csrf | keep | W1E W4A | |
| GET | `/api/agent/sessions` | `:174` | bare dict | auth | keep | W1E W4A | |
| GET | `/api/agent/sessions/{session_id}/messages` | `:179` | bare dict | auth | keep | W1E W4A | |
| POST | `/api/agent/sessions/{session_id}/messages` | `:261` | none (SSE) | auth, csrf | keep | W1E W4A | Calls `run_turn` (`:297`). A second event stream, outside the envelope |
| GET | `/api/agent/sessions/{session_id}/events` | `:327` | none (SSE) | auth | keep | W1E W4A | SSE replay by event id — its own resume scheme |
| GET | `/api/agent/sessions/{session_id}/runs` | `:354` | bare dict | auth | keep | W1E W4A | "runs" here are agent backtest runs, not `POST /runs` |
| GET | `/api/agent/runs/{run_id}` | `:371` | bare dict | auth | keep | W1E W4A | Name clash with the planned `/runs/{id}` |
| GET | `/api/agent/entities/{kind}` | `:202` | bare dict | auth | keep | W1E W4A | |
| GET | `/api/agent/entities/{kind}/{entity_id}` | `:208` | bare dict | auth | keep | W1E W4A | |
| PUT | `/api/agent/entities/{kind}/{entity_id}` | `:220` | bare dict | auth, csrf | keep | W1E W4A | |
| DELETE | `/api/agent/entities/{kind}/{entity_id}` | `:248` | none (204) | auth, csrf | keep | W1E W4A | |
| POST | `/api/agent/reports` | `:385` | bare dict | auth, csrf | keep | W1E W4A | |
| GET | `/api/agent/reports` | `:410` | bare dict | auth | keep | W1E W4A | |

## WebSocket message types — `routes/stream.py` (`_handle_message`, `:642`)

Inbound. The wire names mix two styles: `subscribe_bars` uses an underscore, the replay and indicator commands use hyphens (`replay-start`, not `replay_start`). Six names are constants in `domain/src/tradex_domain/constants.py:310-315`; the rest are string literals.

| Type on the wire | Line | Fate | Note |
|---|---|---|---|
| `subscribe` | `:652` | moves under envelope (subscription registry, W3D T1) | Carries `snapshot: true`, which runs `_snapshot` (`:1175`) |
| `unsubscribe` | `:667` | moves under envelope | |
| `subscribe_orders` | `:687` | delete **(P)** | `order`, `fill`, `position` are always on the stream in the envelope design |
| `unsubscribe_orders` | `:689` | delete **(P)** | |
| `subscribe_bars` | `:692` | moves under envelope (`candle` events) | |
| `unsubscribe_bars` | `:699` | moves under envelope | |
| `indicator-sub` | `:707` | moves under envelope (`indicator` events) | Handler in `stream_indicators.py` |
| `indicator-unsub` | `:714` | moves under envelope | |
| `replay-start` | `:721` | becomes `POST /runs` | |
| `replay-pause` | `:728` | becomes `POST /runs/{id}/clock` | |
| `replay-resume` | `:730` | becomes `POST /runs/{id}/clock` | |
| `replay-speed` | `:732` | becomes `POST /runs/{id}/clock` | |
| `replay-step` | `:740` | becomes `POST /runs/{id}/clock` | |
| `replay-seek` | `:742` | becomes `POST /runs/{id}/clock` | |
| `replay-stop` | `:749` | becomes a run command; the plan names no route for stop | Gap in W3D "Produces" |
| `stats` | `:751` | undecided | Queue-pressure diagnostics; not in the design |
| `feed_status` | `:765` | moves under envelope (`feed` event) plus `GET /snapshot` | |

Outbound frame types today: `quote :464`, `depth :490`, `fill :500`, `position :512`, `order :527`, `bar :853`, `indicator` (`stream_indicators.py:957`), `replay-error :1081`, the acks (`subscribed :636`, `unsubscribed :684`, `unsubscribed_orders :691`, `unsubscribed_bars :706`, `subscribed_orders :784`, `subscribed_bars :1003`, `indicator-subscribed`/`-unsubscribed` at `stream_indicators.py:1021`/`:1050`) and `error`. Replay frames go out through `_replay_control` (`:1033`) and `_replay_barrier` (`:1044`).

The snapshot path writes state: `_snapshot` calls `session.broker.set_quote(...)` at `:1238` when a paper quote is the placeholder 100.0 (`:1189`). That is W3D T4.
