# Verification — `interfaces/`, `services/duckdb-analytics/`, `trading/tests/interface/`

Checked against the working tree on 2026-12-11. Scope: 181 manifest rows (73 `interfaces/`, 23 `services/duckdb-analytics/`, 85 `trading/tests/interface/`). The rows match the files on disk exactly; nothing is missing or extra. The route table is in `routes-python.md`.

Paths are relative to `interfaces/src/tradex_interfaces/` unless they start with a top-level directory.

## Summary

- **The manifest is right about who touches most files and wrong about 37 rows**, listed under Exceptions.
- **Auth is not contained in `auth/`.** Nine files outside it import it; W4F owns one of them.
- **The "one registry" W1E must produce has one strategy in it.** The chart offers three. See Merges.
- **Three workstreams need files a same-wave neighbour owns.** See Cross-ownership needs.

## Exceptions

### E1. Rows whose `final_action` is wrong (22)

| Rows | Manifest says | Should be | Why |
|---|---|---|---|
| 16 auth-only tests in `trading/tests/interface/`: `test_api_key_header_constant`, `test_api_key_non_ascii`, `test_audit_identity`, `test_auth_fail_closed`, `test_auth_session_routes`, `test_cors_csrf_origin_parity`, `test_csrf_enforcement`, `test_csrf_non_ascii`, `test_csrf_tokens`, `test_money_auth`, `test_rate_limit_money`, `test_session_store`, `test_t13_compute_auth`, `test_ws_auth`, `test_ws_origin`, `test_ws_session_auth` | move, W1E W4A W5C | delete, W4F | They test code W4F deletes. W4F is not an owner, so its wave gate ("suite green with auth removed") cannot be met by W4F alone. Classified by file name and import, not by reading each test |
| `capture_correlation_goldens.ts`, `capture_portfolio_goldens.ts`, `capture_simulate_goldens.ts` | move to `interfaces/tests/` | delete, W4F (or move with a fixed import) | Each imports `../../../vibe-trading/backend/services/...` (for example `capture_correlation_goldens.ts:9`). The move breaks the relative path and W4F deletes the target |
| `routes/lake_simulator.py` | modify | modify, but most of it is deleted | W4A T6 deletes its economics: `simulate` at `:931` and the strategy table at `:699`. 1,191 lines today |
| `py.typed` | modify | untouched | Empty marker file |
| `interfaces/pyproject.toml` | W1E W4A | add W4F | Declares `tradex-http` at `:13`. The plan gives only the root `pyproject.toml` to the integrator |

### E2. Rows whose owner is wrong (15)

| Rows | Manifest owner | Needed by | Why |
|---|---|---|---|
| `interfaces/tests/agent/*` (8 files) and `interfaces/tests/test_agent_{llm,safety,schemas,server,tools}.py` (5) | W1E W4A | W4D | They test `agent/**`, which W4D owns. In wave 4a W4D cannot change its own tests, and W4A owns them at the same time |
| `routes/agent.py` | W1E W4A | W4D as well | See Cross-ownership needs, C1 |
| `agent/schemas.py` | W4D | W1E as well | See C2 |

Stream tests have the same shape of problem: `trading/tests/interface/test_ws_*.py` (8 files, less the 3 auth ones above) and `interfaces/tests/test_stream_indicators_merge_t20.py` are owned by W1E W4A W5C, and W3D, which rewrites the socket in wave 3b, is not an owner.

### E3. `target_layer` and `target_path`

- Every `interfaces/` and `services/` source row is labelled `presentation`. The design has no such layer: it places routes, contracts, the event stream and the agent in **Application**, and the lake reader in **Data**. `services/duckdb-analytics/` is a SQL reader over the lake, so `presentation` is wrong for it.
- No row in `interfaces/src/` moves. The design says routes become thin and names `lake_query.py` as owning SQL, environment parsing, broker construction and a thread. If that logic is extracted, about 2,000 lines leave `routes/lake_query.py` for a path the manifest does not have. The same holds for `safety.py` (709 lines of projection logic) and the two SQLite stores, `workspace_store.py` and `safety_report_store.py`.
- `trading/tests/interface/__init__.py` moves to `interfaces/tests/__init__.py`. `interfaces/tests/` has no `__init__.py` today; adding one changes how pytest resolves that directory. Not tested here.

### E4. Dead modules

None. Every module under `interfaces/src/tradex_interfaces/` has at least one importer in `src/`. Dead code is at symbol level:

- `ErrorDetail` and `ErrorResponse` are imported at `fastapi_app.py:31-32` and never used; the handlers build the dict by hand at `:289` and `:299`.
- `_AuthProxyState` / `_AuthProxyApp` (`fastapi_app.py:440-465`) exist only to bypass the second key check in `routes/stream.py:282-287`.
- `verify_api_key` (`auth/deps.py:197`) has no caller outside `auth/`.

### E5. Pydantic models never used as a `response_model`

The plan's count of 13 is confirmed. All in `contracts.py`; none is referenced by any route, test or TypeScript file.

| Model | Line | The route that should use it |
|---|---|---|
| `OrderMutationResponse` | `:111` | none found (re-exported at `models.py:28`) |
| `BacktestResponse` | `:144` | `POST /api/charts/backtest` |
| `ScannerRunResponse` | `:317` | `POST /api/charts/scanner/run` |
| `WorkspaceSummary` | `:332` | `GET /api/charts/workspace` |
| `WorkspaceDetail` | `:340` | `GET /api/charts/workspace/{id}` |
| `WorkspacePutResponse` | `:344` | `PUT /api/charts/workspace/{id}` |
| `HoldingRow` | `:352` | `GET /holdings` |
| `ExtensionsResponse` | `:359` | `GET /extensions` |
| `QuoteRequest` | `:374` | none; routes take path and query params |
| `SearchRequest` | `:396` | none |
| `HistoryRequest` | `:416` | none |
| `OptionChainRequest` | `:437` | none |
| `FutureChainRequest` | `:458` | none |

Plus the two error models in `models.py` (`ErrorDetail :101`, `ErrorResponse :108`): imported, never applied. A guard that only checks "has a `response_model`" will pass `BookResponse`, whose fields are `list[dict[str, Any]]` (`contracts.py:282-283`). `contracts.py` has 34 `dict[str, Any]` annotations.

## Auth removal list

Everything W4F must delete or have deleted. Only the first two groups are owned by W4F.

**Owned by W4F:** `auth/__init__.py`, `csrf.py`, `deps.py`, `origin.py`, `rate_limit.py`, `routes.py`, `session_store.py`; all of `httputil/`.

**`tradex_http` imports (7 in scope, 1 outside):**

| File:line | Owner |
|---|---|
| `fastapi_app.py:16` (used at `:502`) | INT W3D W4F |
| `routes/stream.py:40` (used at `:285`) | W3D only |
| `auth/csrf.py:20`, `auth/deps.py:24`, `auth/rate_limit.py:36`, `auth/routes.py:21` | W4F |
| `interfaces/pyproject.toml:13` (dependency) | W1E W4A |
| `gateway/src/tradex_gateway/auth.py:12` (out of scope; deleted by W4F) | W4F |

Root `pyproject.toml` names `tradex_http` / `httputil` at `:31`, `:50`, `:182`, `:202`, `:367`, `:475`, `:495` (integrator).

**Auth dependencies outside `auth/` — none of these files is owned by W4F except `fastapi_app.py`:**

| File | Lines | Owner |
|---|---|---|
| `routes/orders.py` | import `:57-61`; `audit_identity` call `:369`; `_mut_deps` `:394-400` | W1E W4A |
| `routes/chart.py` | import `:34`; `:583`, `:668`, `:700`, `:737`, `:1022`, `:1146`, `:1351`, `:1384` | W1E W4A |
| `routes/agent.py` | import `:38`; router-level `:75`; `:164`, `:222`, `:251`, `:263`, `:385` | W1E W4A |
| `routes/lake_query.py` | import `:27`; nine decorators `:2080`–`:2193` | W1E W4A |
| `routes/lake_simulator.py` | import `:23`; `:222`, `:268`, `:464` | W1E W4A |
| `routes/restrictions.py` | import `:21`; `:75` | W1E W4A |
| `routes/stream.py` | key check `:278-287` | W3D |
| `models.py` | `ErrorCode` values `auth_invalid`, `auth_missing`, `csrf_missing`, `rate_limited` at `:84-99` | W3D W4A |
| `fastapi_app.py` | origin import `:20-23`; CORS middleware `:66-90`, `:314`; status map `:239-245`; 401/403 branches `:256-263`; session store, limiter, auth router `:345-357`; `rate_limit_money` `:378`, `:403`; socket gate `:420-511`; `/metrics` `:541-554`; live key rule `:579`, `:594-599`, `:637-639`, `:698`, `:727-730`, `:745` | INT W3D W4F |
| `cli.py` | `--api-key` `:87`; `:459`, `:469`, `:498` | INT |

**Fix:** either W4F becomes the last owner of the six route files, `stream.py` and `models.py`, or W4A removes every `Depends(require_auth)` / `Depends(require_csrf_if_session)` in wave 4a and leaves W4F only the package delete. The second is simpler: `require_auth` fails open when no key is configured (`auth/deps.py:128-129`), so the dependencies are already inert in the target setup.

**One thing that must be kept and widened.** The loopback rule exists today only for live mode (`fastapi_app.py:603-615`, called from `cli.py:470`). Global Constraints say the process binds to loopback always, asserted at start. `--host` is still a free argument (`cli.py:77`). `trading/tests/interface/test_live_bind_policy.py` is the test to keep and extend.

## Merges

### M1. Strategy registries — three sources, and the named survivor is nearly empty

| Source | Where | Contents |
|---|---|---|
| Chart map | `routes/chart.py:132-157` (`_STRATEGY_PARAM_TYPES`, `_STRATEGY_DEFAULTS`, `_STRATEGY_FACTORIES`), built at `:161`, listed at `:942-973` | 3 strategies: `sma_cross`, `mean_reversion`, `bracket_breakout` |
| Agent path | `agent/tools.py:207` and `:225`, reading `tradex_strategy.extensions.all_definitions` | whatever has a `StrategyDefinition` |
| Lake simulator | `routes/lake_simulator.py:699` (`VALID_STRATEGIES`); an unknown name silently becomes `sma_crossover` at `:755` | its own names, its own maths |

Survivor per the plan: `tradex_strategy.extensions.all_definitions()`. Two problems:

1. It is a tuple, not a function (`strategy/src/tradex_strategy/extensions/__init__.py:45`). The plan's signature is wrong.
2. Only **one** `StrategyDefinition` is constructed in the whole package: `sma_cross_definition` at `strategy/.../strategies/sma_cross.py:159`. There are 11 strategy modules. Pointing the chart at this registry in wave 1 removes `mean_reversion` and `bracket_breakout` from the chart, including the reference bracket producer. The missing definitions belong in `strategy/`, which W2C owns in wave 2b — after W1E.

`session.strategy_registry` (`safety.py:512`) is a different thing: the running strategies, not the catalogue.

### M2. Backtest entry points — four in this package

| # | Entry | Where | Costs and risk |
|---|---|---|---|
| 1 | `POST /api/charts/backtest` | `routes/chart.py:1020`, engine built by `_backtest_engine` `:222-275` | always on |
| 2 | Agent `run_backtest` / `backtest` | `agent/tools.py:117` and `:151`; `BacktestEngine(**config)` at `:130`; also reached by the MCP dispatcher `agent/server.py:35` | whatever the model sends |
| 3 | `POST /api/lake/simulate` and `/simulate-portfolio` | `routes/lake_simulator.py:222`, `:268`; own engine `simulate` at `:931` | own economics |
| 4 | `POST /api/lake/intraday-screener/backtest` | `routes/lake_query.py:2135` → `_run_backtest_intraday_screener` `:1236` | SQL CTEs |

Survivor: W3A's backtest driver, reached through one typed `run_backtest(strategy, candles, config: BacktestConfig)`. Entries 1 and 2 merge in W1E T4; 3 and 4 in W4A T6. `agent/tools.py:124-128` calls entry 2 "the single core tool every higher-level surface reuses"; the chart route does not use it.

### M3. History — three HTTP routes here, not two, plus a tool

`GET /api/charts/history/{exchange}:{symbol}` (`routes/chart.py:478`), `GET /history/{instrument_id}` (`routes/market_data.py:115`), `POST /api/lake/candles` (`routes/lake_query.py:2144`), and the agent tool `market_history` (`agent/tools.py:230`). With the gateway's route that makes four routes; the design counts three and omits `/api/lake/candles`. Survivor: the chart route, served by W3B's `HistoryService`.

### M4. Serializers — one candle, six shapes

Candle to dict is written at `routes/chart.py:1438` (`_serialize_series`), `agent/tools.py:51` (`bars_to_records`), `routes/market_data.py:154` (`HistoryBar(...)`), `routes/stream.py:853-857` (bar frame), `routes/stream_indicators.py:164` and `:725`, and SQL row mappers at `routes/lake_query.py:1742`, `:1800`, `:1853` and `routes/lake_simulator.py:115`, `:168`. The reverse direction also exists twice: `routes/chart.py:1412` (`_candles_for_bars`) and `routes/stream_indicators.py:110-119`. Survivor: the envelope's `candle` payload, "serialized once". W3D owns the stream copies; the others are W1E W4A and W4D files, so no single workstream can do this merge.

Orders: `OrderResponse` is built at five sites in `routes/orders.py` (`:106`, `:177`, `:195`, `:308`, `:343`), and the socket has its own `_send_order` (`routes/stream.py:523`). `:177` and `:195` use `str(o.status)`; `:308` and `:343` use `map_order_status(...)`. The same order can report two status strings.

### M5. Agent loops — one on the Python side

- `agent/loop.py:141` `run_turn` is the only model loop. It is called from `routes/agent.py:297`. **Survivor.**
- `agent/server.py` is not a loop. It is a stdio MCP dispatcher (`TOOL_DISPATCH`, `:55`) launched by `python -m tradex_interfaces.agent` (`agent/__main__.py`). `run_turn` dispatches through it (`loop.py:73`), so there is one tool gate.
- The second loop is the Node one, `vibe-trading/backend/services/geminiAgent.ts`, with tools in `toolRegistry.ts` (out of scope here).

### M6. Duplicate route pairs

`/account` and `/api/charts/account`; `/search` and `/api/charts/symbols`; `/api/lake/intraday-screener` and `/intraday-screener/run`; `/orders` + `/positions` and `/api/charts/book`. Neither document assigns these.

## `services/duckdb-analytics` — is "modify by W4D" right?

**Partly.** The owner fits W4D T3; the grouping with the agent does not match who calls it.

- **What it is:** the package `duck_analytics` (project name `tradex-duckdb`): a DuckDB catalogue of views over the parquet lake, a guarded `QueryService`, and screener, resample, relative-strength and pattern SQL.
- **How it is launched:** two ways. In-process, imported by the API (`routes/lake_query.py:390-391`, `:2058`; `routes/lake_simulator.py:142` via `_make_query_service`). And as a separate stdio MCP server, `duck_analytics/mcp/server.py:253-258` (`mcp.run(transport="stdio")`), with nine tools. No `[project.scripts]` entry and no launcher in the repo's config were found.
- **Who calls it:** the lake routes only. The agent package does not import it (`agent/tools.py` imports `tradex_replay` and `tradex_market_data`). The Node backend reaches it through the core lake routes.
- **How SQL is guarded today:** by text, not by a parser. `QueryService._validate` (`query.py:253`): first keyword must be `SELECT` or `WITH`; one trailing semicolon only (`:263`); a forbidden-keyword list (`:28-32`, checked `:231`); file-function patterns (`:38-41`); a table allowlist of `ohlcv`, `ohlcv_raw` (`:35`, `:280-400`); comment and string stripping in `_guard_code` (`:89`); a timeout by `con.interrupt` (`:424-428`); a row cap (`:472`). The connection is `duckdb.connect(":memory:")` (`catalog.py:68`) — not read-only, and no `enable_external_access` setting was found.
- **Two gaps in the plan.** W4D T3 says "on a read-only connection", but an in-memory database cannot be opened read-only; the equivalent lock is disabling external access and locking configuration after the views exist. And `routes/lake_query.py` runs its own SQL beside `QueryService`: 2 direct `connection.execute` calls and about 10 `svc.execute` sites, in a file W4D does not own.
- **Second MCP server.** `duck_analytics/mcp/server.py` and `agent/server.py` are two stdio MCP servers. "One agent runtime" does not say which stays.

## Contract conflicts

1. **Error shape.** Today: `{"error": {"code", "message"}}` (`fastapi_app.py:289`, `:299`), nested, no correlation id. Target: `code, message, correlation_id`. The handler is in `fastapi_app.py` (INT W3D W4F); W4A T4 owns the task and not the file.
2. **Failure as HTTP 200.** The lake routes answer `{"ok": false, "error": ...}` with status 200: 15 such returns in `routes/lake_query.py` and 2 in `routes/lake_simulator.py` (for example `lake_query.py:2073-2076`). Not every route was traced to one of them. The design forbids it and cites only `chart.py:1031`.
3. **Envelope has no `quote` or `depth` type.** The design's type list is `candle, indicator, signal, order, fill, position, trade, pnl, risk, day, feed`. The socket emits `quote` (`routes/stream.py:464`) and `depth` (`:490`) today. Either the list grows or live price and depth leave the UI.
4. **Subscriptions.** `/stream?stream=&from_seq=` selects a run, not instruments. Today the client names instruments, bar series and indicator specs (`subscribe`, `subscribe_bars`, `indicator-sub`). The plan does not say how a client selects them after the change, nor how `seq` stays gap-free when two clients want different symbols.
5. **Two version fields.** `VersionedResponse.schema_version` (`contracts.py:65`) on REST and `v` in the envelope.
6. **Two meanings of "run".** `/api/agent/runs/{run_id}` (`routes/agent.py:371`) and the planned `/runs/{id}`.
7. **Agent events are a second stream.** SSE with its own event ids and replay (`routes/agent.py:261`, `:327`; `agent/events.py:116`). "One event stream" does not cover it.
8. **No stop command.** `replay-stop` (`routes/stream.py:749`) has no REST counterpart in W3D's list.
9. **Wire names.** The brief and plan write `replay_start`; the wire value is `replay-start` (`domain/.../constants.py:313`).
10. **W1E T8 precedes its reference.** The SQL screener must match the engine's predicates and tie-break in wave 1; W2C T4 changes that tie-break in wave 2b.
11. **W1E T4 names `test_agent_backtest_applies_costs_by_default`**, but the agent's allowed keys include a free `config` dict (`agent/schemas.py:151-162`) that reaches `BacktestEngine(**config)`. Rejecting unknown keys means editing `agent/schemas.py`.

## Cross-ownership needs

| # | Wave | Who needs what | Owner in that wave | Why |
|---|---|---|---|---|
| C1 | 4a | W4D needs `routes/agent.py` | W4A | Model catalogue `:48-68`, model choice `:112-118`, `run_turn` call `:297`. W4D T4 ("one model port") and T2 cannot land without it; W4A T1 adds response models to the same file. **Direct same-wave collision** |
| C2 | 1 | W1E needs `agent/schemas.py` and `agent/server.py` | nobody in wave 1 (W4D later) | `validate_backtest_args` `schemas.py:165`, allowed keys `:151`, dispatcher `server.py:35`. The manifest gives W1E only `agent/tools.py` |
| C3 | 1 | W1E needs `strategy/.../extensions/` | nobody in wave 1 (W2C in 2b) | M1: the registry needs definitions for the chart's strategies |
| C4 | 1 | W1B needs `routes/lake_query.py` | W1E | The gap-sync route builds brokers and runs `SyncService` in a thread (`:2151`; imports of `sync_service`, `ParquetStorage`, `build_broker_from_env`). "Lake single writer" has to pass through it. **Same-wave collision** |
| C5 | 3a | W3B's moves break `routes/stream.py` and `fastapi_app.py` | W3D (3b) / INT | `stream.py` imports `tradex_runtime.bar_aggregator` (3 sites); `fastapi_app.py:362`, `:376` import `tradex_runtime.market_feed`, which W3B deletes. The wave 3a gate cannot be green unless W3B leaves shims or edits these files |
| C6 | 3a | W3A T3 (`test_replay_does_not_block_live_orders`) needs `replay_guard.py`, `routes/orders.py:128-147`, `fastapi_app.py:227` | W1E W4A / INT | The process-wide guard lives in `interfaces/`, not in `runtime/` |
| C7 | 3b | W3D needs a home for `GET /snapshot`, `POST /runs`, `POST /runs/{id}/clock` | — | W3D owns four files and no directory. "A workstream may create files inside directories it owns" gives it nowhere to put a new route module |
| C8 | 3b | W3D vs W3C | — | No shared file found in this scope. W3C's files are in `runtime/` |
| C9 | 4a | W4A T4 needs `fastapi_app.py` | INT W3D W4F | Error handlers, conflict 1 |
| C10 | 4a | W4B and W4C need route modules | W4A | Desk propose/confirm routes and the option-chain route (`routes/market_data.py:165`, `routes/_market_helpers.py:48`). Likely, not confirmed: depends on how those workstreams expose their work |
| C11 | 4a | W4D T3 vs the SQL in `routes/lake_query.py` | W4A | See the duckdb section |
| C12 | 4c | W4F needs six route files, `stream.py`, `models.py`, `interfaces/pyproject.toml` and 16 tests | W1E W4A, W3D | Auth removal list |

## Not checked

- No test, app or install was run. Everything here is from reading source.
- The 16 auth tests were classified by name and import, not by reading each body. Some may assert behaviour worth keeping.
- UI and Node callers of each route (which routes the frontend actually uses). The merge fates marked (P) in the route table need that before anyone deletes a route.
- `gateway/` routes, including the third history route.
- Whether the length of `all_definitions` at import time is really 1. The evidence is static: one constructor call in `strategy/src`.
- DuckDB behaviour: whether `enable_external_access` or `lock_configuration` is set anywhere outside `catalog.py` and `config.py`.
- `.env*` files were not read, by instruction.
- `manifest.py --check` and `check_ownership.py` were not run.
