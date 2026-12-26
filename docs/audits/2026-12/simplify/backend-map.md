# TradeX v4 backend map (read-only study, 2026-12-26)

Method: tracked files, AST/grep import scan, reading of entry points. No code run against the app, no servers, no network.
"Lines" = tracked `.py`, tests excluded unless stated. Feature sizes group whole files, so they are approximate.

## 1. Packages

| Dir | Purpose | Src lines | Test files / lines | Imports (tradex_*) | Imported by (src) |
|---|---|---|---|---|---|
| domain | Types, value objects, instruments, events, research/rule-set contracts | 10689 | 36 / 4418 | none | everything |
| market_data | Parquet lake, feed, quotes, history, sync, live sync, fundamentals | 20416 | 47 / 14929 | domain, config, observability | agent, interfaces, runtime, replay, benchmarks, trading |
| interfaces | FastAPI routes, WS, `tradex` CLI, MCP bridge | 19869 | 62 / 13769 | domain, agent, config, runtime, market_data, brokers, application, analytics, execution, strategy | nothing (top) |
| analytics | Indicators, studies, profiles, options math, reports, validation report | 15966 | 35 / 8584 | domain | agent, interfaces, runtime, replay, application, strategy, trading |
| brokers | Dhan, Upstox, Paper adapters, auth, WS | 13566 | 49 / 15557 | domain, config | interfaces, runtime, benchmarks, scripts |
| execution | Engine/OMS, risk, fees, fills, reconciliation, SQLite stores (also brain stores) | 13375 | 135 / 27555 | domain, observability, reactive | agent, application, interfaces, replay, runtime, benchmarks |
| runtime | `boot()`, session, feed wiring, replay controller, reconciliation monitor | 9426 | 104 / 25265 | domain, market_data, execution, strategy, brokers, config, observability, application, reactive, analytics, replay | interfaces, scripts |
| strategy | Strategy engine, scanner, example strategies | 7384 | 50 / 10240 | domain, analytics | agent, application, interfaces, replay, runtime, trading |
| agent | Chat loop, LLM adapters, tool registry, MCP stdio, brain CLI | 5942 | 0 in agent/ (tests live in interfaces/tests) | domain, execution, replay, market_data, analytics, application, strategy | interfaces |
| application | Command handlers: desk, pipeline, backtest runs, orders, market overview | 5894 | 23 / 3927 | domain, execution, strategy, reactive, analytics | agent, interfaces, replay, runtime |
| replay | Backtest, replay drivers, walk-forward, validation, brain loop | 3686 | 41 / 10312 | domain, execution, analytics, application, strategy, market_data | agent, runtime |
| services/duckdb-analytics (`duck_analytics`) | Read-only SQL, resample, scanners, its own MCP | 1873 | 8 / 1234 | domain | interfaces (lake routes, cli_lake) |
| config | `AppConfig`, env loading, broker limits | 1232 | 10 / 952 | domain | brokers, market_data, interfaces, runtime, scripts |
| reactive | Event bus | 871 | 11 / 1981 | domain (constants only) | execution, application, runtime, benchmarks |
| scripts | Ratchets, gates, goldens, backup, dev stack (plus .mjs/.sh) | 842 py | 2 / 196 | brokers, domain, config, runtime | none |
| observability | Metrics and tracing sinks | 819 | 7 / 3233 | none | execution, runtime, market_data |
| trading | Legacy test tree plus `seed_e2e_datalake.py` and 2 benchmarks; no package | 673 | 124 / 39360 | domain, strategy, analytics, market_data | none |
| benchmarks | 4 bench scripts | 362 | 0 | domain, reactive, execution, brokers, market_data | tests/test_bench_order_path (order path) |
| deploy | Docker, compose, Prometheus, alertmanager, healthcheck, webhook receiver | 351 py | 0 | none | n/a |
| httputil (`tradex_http`) | One constant-time key compare | 21 | 1 / 25 | none | **nobody in src** |
| tests | Root architecture gates, golden days, runtime audit | 0 | 34 / 6821 | many | n/a |
| vibe-trading | Frontend only (TS). No tracked `backend/` | 0 py | | calls core `/api/*` through Vite proxy | |

Test files counted as `test_*.py`. Other tracked dirs without Python product code: `docs`, `Dependencies`, `.claude`, `.agents`.

## 2. Dependency edges (source only)

- domain -> (none); observability -> (none); httputil -> (none)
- config, reactive, analytics -> domain
- brokers -> domain, config
- market_data -> domain, config, observability
- execution -> domain, observability, reactive
- strategy -> domain, analytics
- application -> domain, execution, strategy, reactive, analytics
- replay -> domain, execution, analytics, application, strategy, market_data
- runtime -> all of the above incl. replay; brokers
- agent -> domain, execution, replay, market_data, analytics, application, strategy
- interfaces -> agent, runtime, brokers, market_data, application, analytics, execution, strategy, config, domain, duck_analytics
- duck_analytics -> domain

Package-level cycles: none found. Module-level cycles not checked. Contracts are declared in root `pyproject.toml` (import-linter); I did not run it.

## 3. Entry points

### CLI
`tradex` (`interfaces/.../cli.py`): `quote`, `order`, `health`, `scanner`, `positions`, `account`, `orders`, `watch`, `serve`, `sync`, `lake`.
`tradex lake` (`cli_lake.py`): `stats`, `audit`, `clean`, `rename`, `rescale`, `reconcile`, `backfill`, `sync-universe`, `sync-fundamentals`.
`tradex-brain` (`agent/brain_cli.py`): `validate`, `run`, `worker` (brain).
`tradex-agent` (`interfaces/agent_bridge.py:main`): MCP stdio server.
`python -m tradex_interfaces.export_schema` (OpenAPI snapshot), `python -m duck_analytics.mcp.server`.

### HTTP routes
"UI" / "tool" = a path string was found in `vibe-trading/frontend` or `agent/tools.py`. "none" means no such string; CLI, tests or external callers may still use it. Some agent tools call Python services directly, not HTTP.

| Router file | Routes | Feature | Callers |
|---|---|---|---|
| fastapi_app.py | WS `/api/stream`; GET `/metrics` | streaming; observability | UI |
| routes/surface.py | GET `/api/market/instruments/resolve`, `quotes/{i}`, `history/{i}`, `depth/{i}`, `live-sync/status`, `expired/{options,futures}/{u}`, `expired/candles`, `fundamentals/{i}`; POST `quotes`, `quotes/batch`, `history/batch`, `fundamentals/batch`; GET `/api/system/status` | core market data | UI: quotes, history, status. None: depth, expired, fundamentals, history/batch, live-sync |
| routes/market_data.py | GET `/api/market/instruments`, `universe/{name}`, `option-chain/{u}`, `future-chain/{u}` | instruments/chains | UI |
| routes/market_overview.py | GET `/api/market/overview`, `heatmap` | dashboard | UI |
| routes/_compat_v1.py | GET `/api/market/news` | news (leftover compat router) | UI |
| routes/restrictions.py | GET `/api/market/restrictions/{ex}:{sym}` | intraday edge (desk calls the function) | none over HTTP |
| routes/orders.py | GET/POST `/api/orders`, POST `/api/orders/bracket`, GET/PUT-style modify/DELETE-style cancel `/api/orders/{id}` | orders | UI (1 file) |
| routes/portfolio.py | GET `/api/portfolio`, `portfolio/export.csv` | portfolio | UI |
| routes/safety.py | GET `/api/safety`, `report`; POST `kill-switch`, `live-orders` | risk/safety | UI, tool |
| routes/run_queries.py | GET `/api/system/day-state`, `/api/research/runs/{id}/status` | ops/research | tool (day-state) |
| routes/health.py | GET `/health/live`, `/health/ready` | ops | deploy |
| routes/chart.py (`/api`) | GET `analytics/indicators`, `analytics/strategies`; POST `indicators/compute`, `transforms/{id}`, `profiles/{id}`, `seasonality`, `backtest`, `scanner/run`; CRUD `charts/workspace[/{id}]` | chart/analytics/workspace | UI: indicators, strategies, workspace. Tool: indicators, seasonality, scanner. None: transforms, profiles, analytics/backtest |
| routes/desk.py (`/api/desk`) | POST `propose`, `proposals/{id}/confirm`, `orders/{id}/cancel`, `evaluate`, `candidates/import`, `candidates/refresh`, `workspace/heatmap`; GET `proposals/{id}`, `state`; PUT `state` | Intraday Edge | UI |
| routes/lake_query.py (`/api/lake`) | GET `schema`, `symbols`, `date-range/{s}`, `gap-sync/status`; POST `bars`, `query`, `breadth`, `momentum`, `intraday-screener[/run,/backtest]`, `gap-sync` | lake / screener | UI: breadth, intraday-screener. None: schema, symbols, date-range, bars, query, momentum, gap-sync |
| routes/lake_simulator.py (`/api/lake`) | POST `simulate`, `simulate-portfolio`, `correlation` | lake simulator | UI: correlation. None: simulate, simulate-portfolio |
| routes/research.py (`/api/research`) | POST/GET `runs`, GET `runs/{id}`, `runs/{id}/preview` | backtest/scanner runs | UI |
| routes/artifacts.py (`/api/research/artifacts`) | GET, POST, GET `{id}`, `{id}/compare`, `{id}/export`, `revision/{rid}` | research artifacts (stored in the agent store) | UI |
| routes/options.py (`/api/options`) | POST `payoff`, `strategy-compare`, `volatility-surface[/diagnostics]` | options lab | UI |
| routes/brain.py (`/api/brain`) | GET `runs`, `runs/{id}[/cycles,/tried,/jobs]`, `menu`, `jobs/{id}`; POST `jobs`, `proposals/{id}/discard` | brain | UI |
| routes/agent.py (`/api/agent`) | tools, coverage, models, `settings/llm*`, sessions CRUD, messages, events, runs, `entities/{kind}[/{id}]`, reports | chat agent | UI |
| routes/mcp.py | POST `/api/mcp` | chat agent / MCP over HTTP | tradex-agent proxy |

`routes/stream_connection.py`, `stream_indicators.py`, `stream_registry.py`, `stream_serializer.py`, `deps.py`, `_market_helpers.py` are helpers, not routers.

### WebSocket `/api/stream`
`subscribe`/`unsubscribe` (quotes, depth), `subscribe_orders`/`unsubscribe_orders`, `subscribe_bars`/`unsubscribe_bars`, indicator subscribe/unsubscribe, `replay-start/pause/resume/speed/step/seek/stop`, `stats`, `feed_status`, `snapshot`.

### MCP servers (`.mcp.json`)
- `tradex` (35 tools): backtest, list_strategies, market_history, data_coverage, search_instruments, get_quote, get_market_depth, get_broker_status, get_fundamentals, get_options_chain, get_futures_contracts, get_market_overview, get_market_news, get_portfolio, get_system_health, screen_universe_momentum, get_market_breadth, get_top_movers, list_indicators, compute_indicator, list_scanners, run_scanner, get_seasonality, get_correlation, get_trading_state, query_datalake_sql, run_intraday_screener, backtest_intraday_screener, propose_order, brain_list_runs, brain_get_run, rule_set_list, rule_set_get, rule_set_save, rule_set_validate (last two MCP-only).
- `duck-analytics` (9 tools): query, schema, list_symbols, date_range, resample, run_screener, run_breadth, run_rs_score, find_similar_patterns.

### Services, deploy, scheduled work
- launchd `~/Library/LaunchAgents/com.tradex.backend.plist` (not in repo): `python -m tradex_interfaces.cli --env-file .env.local serve --orders paper --data auto` on 127.0.0.1:8000, KeepAlive.
- `deploy/compose.yml`: api (paper, 8080), vibe (profile), prometheus, alertmanager, webhook. Whether compose is used at all: not verified (launchd is what is installed).
- `scripts/dev_stack.sh`: core :8000 plus UI :3090. `scripts/backup.sh`, `predeploy_gate.sh`.
- CI: `.github/workflows/parity.yml`, `quality-gate.yml`.
- No repo cron. In-process periodic work: master file refresh thread (`runtime/master_lifecycle.py`), session close flush thread (`session_close.py`), reconciliation monitor, `LiveMarketSyncer` (on unless `TRADEX_LIVE_SYNC_ENABLED=0`).

## 4. Features

| Feature | Where | Lines (approx) | Routes / CLI | Depends on |
|---|---|---|---|---|
| Chart/indicator API, streaming, analytics library | analytics (less options, research, validation), routes/chart, routes/stream* | 19200 (studies/oscillators/volatility/volume alone 6600) | chart.py, WS | domain, market_data, runtime bus |
| Market data and lake | market_data (less fundamentals, intraday_selector), cli_lake | 19100 | surface, market_data, `lake`, `sync` | brokers (injected), config |
| Execution/OMS, risk, portfolio, paper and live session | execution (less brain stores), application orders/safety/pipeline, runtime fill/reconciliation, order/portfolio/safety routes | 16500 | orders, portfolio, safety, run_queries | domain, reactive, observability |
| Brokers (Dhan, Upstox, Paper) | brokers | 13600 | via session | config |
| Brain, rule sets, validation | list below | 7400 backend, plus about 1700 UI (`BrainLab.tsx`, `components/brain`) and tests | `/api/brain`, `tradex-brain`, 5 MCP tools | replay, execution stores, analytics, strategy rule gate |
| Strategy engine and scanner (incl. 4 example strategies, 3 scanners) | strategy (less rule_gate) | 7100 | `scanner`, `analytics/scanner/run`, research runs | analytics |
| Chat agent and MCP | agent (less brain_*), routes/agent, routes/mcp, agent_bridge | 5800 | `/api/agent`, `/api/mcp`, `tradex-agent` | almost all services |
| Intraday Edge (desk, screener state, journal) | application/desk, routes/desk, desk_evidence, desk_store, restrictions | 3600 | `/api/desk` | history, quotes, depth, news, restrictions, risk limits |
| Backtest and replay | replay backtest/drivers/synthetic_ticks, application/backtest_runs, runtime/replay_controller, routes/research | 3200 | research, analytics/backtest, replay-* over WS | strategy, pipeline, lake |
| Lake query, intraday screener, simulator, gap sync | routes/lake_query (2300), lake_simulator | 3100 | `/api/lake` | duck_analytics, market_data |
| DuckDB analytics + its MCP | services/duckdb-analytics | 1900 | duck MCP | parquet lake |
| Fundamentals | market_data/fundamentals | 1600 | surface fundamentals, `lake sync-fundamentals`, agent tool | NSE, Yahoo |
| Market overview, news, research artifacts | application/market_overview, routes/market_overview, artifacts, _compat_v1 | 1300 | | yahoo, agent store |
| Observability | observability, runtime/metrics, deploy Prometheus | 800 + configs | `/metrics`, health | |
| Options lab | analytics/options, routes/options | 700 | `/api/options` | domain (chains come from brokers) |

### Removing the brain: what goes and what is coupled

Brain-only (safe candidates): `agent/brain_{cli,reviewer,runs,tools,validate}`, `replay/{brain,brain_final,brain_worker,walk_forward,optimization,validation}`, `execution/{brain_jobs,brain_ledger}`, `domain/{brain_jobs,rule_set}`, `application/{rule_set_files,rule_set_strategy}`, `runtime/{rule_set_loader,bar_rollup}`, `strategy/core/rule_gate`, `routes/brain`, `analytics/research_validity`.

Coupled, so needs edits rather than deletion:
- `runtime/startup.py`: rule-set loading (`TRADEX_RULE_SETS`) and the validation-report store in durability wiring.
- `interfaces/safety.py`: imports `brain_store_path`, `ValidationReportStore`, `execution/read_only` for promotion status.
- `interfaces/cli.py`: imports `RuleSetRefusal`; `serve` wires strategies when rule sets are named.
- `analytics/validation_report.py`: also used by `replay/drivers`, `runtime/startup`, `interfaces/safety`. This is the live-strategy promotion gate, a safety control. Decide separately; do not delete with the brain.
- `execution/validation_report_store.py`: same gate.
- `domain/selector.py`, `market_data/intraday_selector.py`: also used by the `lake_query` screener (`intraday_selector`); not brain-only.
- `strategy/core/decision_pipeline.py`: used by the core strategy engine. Keep.
- `domain/research.py` (2200 lines): used by backtest runs, scanner, research routes. Not brain.
- agent `schemas.py`, `server.py`, `agent_bridge.LOCAL_TOOLS` list the 6 brain/rule-set tools (brain_list_runs, brain_get_run, rule_set_list/get/save/validate).
- Tests and import-boundary gates naming these modules.

## 5. Runtime flows

- **`tradex serve`**: CLI parses `--orders/--data/--broker` -> loopback bind check -> `config.from_env` (refuses an incomplete risk policy) -> optional read-only data brokers (dhan, upstox) -> `boot()` -> `create_app` -> uvicorn. `boot()` wires: metrics, reactive bus, slippage/fees, SQLite event store + idempotency + risk baselines + validation-report store, writer lock, market-data graph, execution engine, fill source, strategies (only if named), order stream watchdog, feed supervision, bar aggregation, day state machine, reconciliation monitor, session-close flush, master-file scheduler. The app lifespan starts `LiveMarketSyncer`; `create_app` also binds the desk store and agent routes. A paper `--data` session is read-only market data with paper orders.
- **Quote to UI**: broker WS adapter -> runtime market feed / market_data feed service -> reactive bus (`Quote`, `Depth`) -> `routes/stream.py` per-connection subscribers -> serializer -> browser. REST quote: `routes/surface.py` -> `app.state.quotes` (cached quotes service over the broker graph).
- **Order**: `POST /api/orders` (idempotency key required; live needs live-orders enabled) -> paper pricing -> `application.submit_order` -> `ExecutionEngine.submit` (idempotency, risk, kill switch) -> broker or paper fill source -> fills via order stream / `LiveFillBridge` -> cash and position accounting, event store -> bus events -> WS `subscribe_orders`. Reconciliation monitor compares with the venue.
- **Candidate import**: `POST /api/desk/candidates/import` -> `desk_evidence.gather_inputs` (intraday bars from history, quote, depth, news, restrictions, sector) -> `application/desk/candidate.assemble_candidate` -> saved to `desk.sqlite` with revision check. Desk `propose` -> `confirm` routes exist; CLAUDE.md says desk order proposals are unwired (end-to-end not verified here).
- **Chat turn**: `POST /api/agent/sessions/{id}/messages` -> `agent/loop.py` -> LLM adapter (anthropic/openai) with `CHAT_TOOL_SPECS` (33 tools: all but the 2 write tools), capped steps -> tools run through `tradex_agent.services` bound by interfaces -> events streamed from `/events`. `propose_order` creates a 5-minute proposal; a person confirms it.

## 6. Smells

### Dead or test-only (grep + AST scan; dynamic imports by string not ruled out)

| Module | Lines | Evidence |
|---|---|---|
| execution/research_run_store.py | 964 | only tests import it |
| market_data/regime.py | 545 | only its test |
| analytics/research/screen.py (+__init__) | 324 | only its test |
| duck_analytics/screener.py, testing.py | 135 | screener: nobody; testing: tests only |
| market_data/lake_audit.py | 199 | only its test; `cli_lake` has its own audit |
| market_data/derivatives.py | 147 | only its test |
| market_data/features.py | 129 | only its test |
| replay/shards.py, monte_carlo.py | 181 | only tests |
| interfaces/safety_report_store.py | 64 | one test; only a docstring mention in src (check against the promotion-gate wiring before deleting) |
| httputil (whole package) | 21 | no src importer |
| runtime shims feed_integrity, feed_recovery, feed_supervisor, market_feed, tape_recorder (also clocks) | ~30 | 5-line re-exports, tests only |
| brokers/common/mixins/{marketdata,orders}.py, dhan|upstox/instruments.py | ~94 | no src importer |
| runtime/environments.py | 123 | re-exported by runtime `__init__`; only tests use it |
| strategy example strategies | | reachable only by id/registry; whether any is in use is not verified |

`export_schema.py` looks unimported but is run with `-m`; keep.

### Duplicated implementations
- Screeners/scanners, at least 4: `strategy/core/scanner.py` (1400 lines), the intraday screener inside `routes/lake_query.py` (SQL), `duck_analytics` scanners/rs_score, `market_data/intraday_selector.py`; the desk also scores candidates.
- Breadth/momentum/resample exist in both `lake_query`/`cli_lake` paths and `duck_analytics` MCP. Two MCP servers overlap on lake SQL.
- VWAP/ATR: `analytics/indicators.py` and `application/desk/indicators.py`. Fees: `execution/fees.py` and `application/desk/sizing.round_trip_fees` (deliberately parity-matched per CLAUDE.md, still two copies).
- Bar building: `market_data/aggregator.py` (`BarAggregator`, `SessionBarAggregator`), `live_sync.MinuteBarAggregator`, `runtime/bar_rollup.py`, `domain.market.resample`, `duck_analytics/resample.py`.
- Backtest entry points: `/api/analytics/backtest`, `/api/research/runs`, agent `backtest` tool, `lake/simulate*`, `intraday-screener/backtest`, brain validation.
- Sync: `tradex sync`, `lake backfill`, `lake reconcile`, `/api/lake/gap-sync`, `LiveMarketSyncer`.

### Structure
- Business logic in route files: `lake_query.py` 2300 lines, `stream.py` 1550, `chart.py` 1200; `startup.py` 2400.
- `trading/` is 124 test files (39k lines) for a package that no longer exists.
- `agent` has no tests of its own; they sit in `interfaces/tests`.
- `order.proposal` chat card: the UI listens for an `order.proposal` event, but no Python code emits that string or `confirmation_token`. The chat-to-confirm card looks unreachable. Not verified at runtime.
- Stale comment: `OrderProposalCard.tsx` names `/api/orders/confirm`, which does not exist; the real call is the desk confirm route.
- Route groups with no UI or agent-tool caller (see table): transforms, profiles, analytics/backtest (left from the removed chart UI), expired, fundamentals, depth, history/batch, lake schema/symbols/date-range/bars/query/momentum/gap-sync/simulate*.

## Not verified
Runtime behaviour of any route; dynamic/string imports; external callers of routes; whether docker compose or the Prometheus stack is in use; module-level import cycles; import-linter and test status.
