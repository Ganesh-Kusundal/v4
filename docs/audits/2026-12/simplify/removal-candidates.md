# TradeX v4: removal candidates other than the brain (2026-12-26)

Read-only study of the tracked tree. Nothing was run: no tests, servers or broker calls.
"Verified" means `git grep` on imports, route names and tool names. Brain files are left to
the brain map, apart from where they touch a candidate. Line counts are physical lines.
"n60" is commits touching the paths since 2026-10-27. Test-to-feature matching is by file
name, so test line counts are approximate.

## Findings that change the picture

1. The chat widgets for options and backtest look unreachable. The backend emits only
   `Candles`, `Coverage` and `Metrics` frames (`agent` `ui.py`). The chat library registers
   different names (`CandlestickWidget`, `OptionsPayoffWidget`, ...), the frontend maps
   `ui.frame` to `ui_frame` in `lib/reducers.ts` and no page handles it, and the prompt never
   asks the model to write OpenUI. A widget renders only if the model writes an ```` ```openui ````
   block unprompted. Also worth fixing or deleting as a defect in its own right.
2. The intraday screener "run" and "backtest" routes have no UI caller. Only the chat tools
   `run_intraday_screener` and `backtest_intraday_screener` use that code.
3. The replay protocol on `/api/stream` (`replay_start` and friends) has no UI client. The
   replay panel in the Backtesting Lab replays client-side from chart history.
4. The backtest engine, scanner engine and strategy core are wired into the order pipeline and
   the chat agent. They are not a clean cut. Their UI pages are.

## Chat agent tools that depend on candidates

`ALLOWED_TOOL_NAMES` has 35 tools; the in-app chat gets 33 (`rule_set_save` and
`rule_set_validate` are MCP only). Removing a candidate that backs a tool means editing
`schemas.py`, `server.py` (registry must equal the allowed list), `tools.py`, `prompt.py`
and, for backtest, `loop.py`, `reports.py`, `ui.py` and `agent_bridge.py`.

| Tool | Depends on |
|---|---|
| `backtest` | `tradex_replay.backtest`, strategy extensions, application pipeline |
| `backtest_intraday_screener` | `lake_query.py`, `timed_bracket` strategy, chart backtest engine |
| `run_intraday_screener`, `screen_universe_momentum`, `get_market_breadth`, `get_top_movers`, `query_datalake_sql`, `data_coverage` | lake routes and `duck_analytics` (not the duck MCP server) |
| `list_strategies` | strategy extensions |
| `list_scanners`, `run_scanner` | scanner engine and extension scanners |
| `get_correlation` | `/api/lake/correlation` in `lake_simulator.py` (not the Correlation page) |
| `get_seasonality` | `/api/analytics/seasonality` |
| `get_options_chain` | broker option chain only, not the options analytics |
| `get_trading_state` | `/api/system/day-state` in `run_queries.py` (keep that route) |
| `brain_*`, `rule_set_*` | brain |

The other tools (quotes, depth, portfolio, instruments, indicators, news, fundamentals,
futures, overview, health, broker status, `propose_order`) are core.

## Candidates

### Options lab page
- What: UI for option chains, payoff builder, strategy comparison, volatility surface.
- Where: `pages/OptionsLab`, `components/options/`, options charts, `lib/optionsExport`,
  `lib/surfaceDiagnostics` (under `vibe-trading/frontend`).
- Size: 2202 source, 1736 test. Activity: 2026-12-18, n60 8.
- Keepers: none import the page. `lib/options.ts` is shared with chat widgets. Dashboard has a quick link.
- Lost: the only screen for payoff and volatility surface.
- Verdict: REMOVE WITH EDITS. `router.tsx`, `navigation.ts`, `Dashboard.tsx` link, `Layout.tsx`
  titles, i18n keys.

### Options backend and chat option widgets
- What: `/api/options/*` (4 POST routes) over `analytics` `options/` (payoff, surface, BSM);
  plus Greeks, chain, payoff and surface widgets in chat.
- Where: `routes/options.py`, `tradex_analytics/options/`, `lib/openui/widgets/`, `lib/options.ts`.
- Size: backend 704 source, 581 test; widgets and lib 1800 source. Activity: 2026-12-15, n60 6.
- Keepers: chat widgets call the routes (see finding 1). `get_options_chain` does not.
- Lost: option maths (Greeks, payoff, surface). Broker option chain data stays.
- Verdict: OWNER DECIDES. If removed: widgets, `tradexLibrary.ts`, `analytics/__init__.py`
  export, `contracts.py`, router registration in `fastapi_app.py`, schema and `shared/generated/api.ts`.

### Backtest pages (Lab, RunDetail, Reports, Compare)
- What: run a backtest, inspect, list and compare saved runs.
- Where: `pages/{BacktestingLab,RunDetail,Reports,Compare}`, `components/backtest/`.
- Size: 3617 source, 2308 test (more if their exclusive chart components go; page-only
  import closure is about 5200 source). Activity: 2026-12-19, n60 16.
- Keepers: `BrainLab` imports the Lab components (goes with the brain). Chat `RunCompleteCard`
  links `/runs/{id}`, `Agent.tsx` calls run preview, Dashboard lists recent runs.
  `BacktestSummaryWidget` uses `EquityChart` and `RiskDrawdownPanel`.
- Lost: all visual review of backtests.
- Verdict: REMOVE WITH EDITS. Router, navigation, Dashboard run list and links, run card
  link, `lib/api.ts` methods.

### Backtest engine and research-run backend
- What: `BacktestEngine`, walk-forward, Monte Carlo, optimisation, saved run routes, simulator.
- Where: `replay/` (non-brain, non-synthetic), `application` `backtest_runs.py`, routes
  `research.py`, `run_queries.py`, `lake_simulator.py`, chart `/analytics/backtest`.
- Size: 4433 source, about 13500 test. Activity: 2026-12-19, n60 73.
- Keepers: chat tools `backtest` and `backtest_intraday_screener`; `application/__init__.py`
  exports `backtest_runs`; `run_queries.py` also serves `day-state`; `lake_simulator.py` also
  serves `correlation`.
- Lost: any way to test a strategy before trading it.
- Verdict: OWNER DECIDES (does the chat agent keep backtest?). Not recommended to remove.

### Replay (stream replay, synthetic ticks)
- What: server replays stored bars as ticks over `/api/stream`.
- Where: `replay/synthetic_ticks.py`, `runtime/replay_controller.py`, replay commands in `routes/stream.py`.
- Size: 1308 source, 3307 test. Activity: 2026-12-18, n60 6.
- Keepers: none (finding 3). `subscribe_bars` on the same socket is used by the workspace and stays.
- Lost: server-side replay for tooling and tests.
- Verdict: REMOVE WITH EDITS. `stream.py` replay commands and `_load_replay_candles`, protocol
  contract, tests (`ws_bars_replay` also covers live bars: keep that half). `backtest.py` does
  not import synthetic ticks. `tradex_replay/__init__.py` exports the generator: edit it.

### Example strategies and extension scanners
- What: sma/ema cross, mean reversion, bracket breakout, timed bracket; three scanners.
- Where: `strategy/src/tradex_strategy/extensions/`.
- Size: 1318 source; 813 test in name-matched files, but 24 test files import `extensions`.
  Activity: 2026-12-19, n60 13.
- Keepers: chat `list_strategies`, `run_scanner`, `backtest`, `backtest_intraday_screener`;
  `lake_query.py` imports `timed_bracket`; boot registry uses `TRADEX_STRATEGY_IDS`.
- Lost: everything a session or backtest can run besides rule sets (which are brain).
- Verdict: OWNER DECIDES. With brain and examples both gone there is no strategy left to run.

### Strategy core and scanner engine
- What: signal engine, sizing, protective brackets, spec validator, `ScannerEngine`.
- Where: `strategy/src/tradex_strategy/core/`.
- Size: scanner 1417 source, 3169 test. Activity (scanner): 2026-12-16, n60 7.
- Keepers: `application/pipeline.py` (the live order path) imports brackets, engine, scanner
  and sizing; `runtime/startup.py` wires them.
- Verdict: KEEP. Removing the scanner alone is possible but means editing the order pipeline
  for little gain.

### `reactive`
- Size: 871 source, 1981 test. 2026-12-24, n60 16.
- Keepers: `execution/engine.py`, `application/pipeline.py`, runtime boot and session.
- Verdict: KEEP.

### `observability`
- Size: 819 source, 3233 test (1929 of which is the deploy artefact test). 2026-12-24, n60 12.
- Keepers: execution (engine, risk, kill switch, reconciliation), market data, runtime logging.
- Verdict: KEEP.

### Research artifacts
- What: revisioned research documents with compare and export.
- Where: `routes/artifacts.py`, `pages/ResearchArtifacts`, `/api/research/artifacts*`.
- Size: 811 source, 541 test. 2026-12-16, n60 5.
- Keepers: none found; no agent tool calls it. (`tradex_strategy/artifacts.py` is a different
  thing, used by boot: keep.)
- Lost: saved research documents already in the agent entity store become unreadable in the UI.
- Verdict: REMOVE WITH EDITS. Router registration, `contracts.py`, `lib/api.ts`, page routes, schema.

### Research journey
- Where: `pages/ResearchJourney` (303 source, 34 test). 2026-12-12, n60 1.
- Keepers: none. Uses run submission.
- Verdict: REMOVE WITH EDITS (router entry only).

### Correlation page
- Where: `pages/Correlation`, correlation and regime charts (473 source, 84 test). 2026-12-09, n60 3.
- Keepers: none for the page. The route stays for `get_correlation`.
- Verdict: REMOVE WITH EDITS (router, navigation, Dashboard link).

### DuckDB analytics service and its MCP server
- What: read-only SQL over the lake (used by routes), plus a second MCP server with scanners,
  pattern search and RS score.
- Where: `services/duckdb-analytics/` (1873 source, 1234 test). 2026-12-24, n60 20.
- Keepers: `agent/tools.py`, `cli_lake.py`, `lake_query.py`, `lake_simulator.py` import
  `config`, `catalog`, `query`, `resample`. Verdict for those: KEEP.
- `mcp/`, `patterns`, `screener`, `scanners`, `rs_score` (about 1100 source) are imported only
  by each other and tests. Verdict: REMOVE WITH EDITS. `.mcp.json` entry, the `[mcp]` extra,
  tests (`test_mcp_server`, `test_scanners`, `test_rs_dtw`; edit `test_query_guards`,
  `test_bucket_origin_inc4`).

### `tradex-agent` stdio MCP server and `POST /api/mcp`
- What: exposes the agent tools to an external MCP client (for example Claude Code).
- Where: `agent/server.py`, `interfaces/agent_bridge.py`, `routes/mcp.py`.
- Size: 669 source, 886 test. 2026-12-18, n60 7.
- Keepers: the in-app chat runs tools through its own loop, not this route. `.mcp.json` points
  at `tradex-agent`. `server.py` is imported only by
  `agent_bridge.py` and `routes/mcp.py`; it also holds the check that the tool registry
  matches the allowed list, which would need a new home.
- Verdict: OWNER DECIDES.

### `benchmarks/` and `trading/benchmarks/`
- Size: 789 source, 78 test. 2026-12-07 (`benchmarks/`), n60 1.
- Keepers: none. Only `tests/test_bench_order_path.py` imports one.
- Verdict: REMOVE NOW (delete that test with it).

### `httputil`
- Size: 21 source, 25 test. No production importer.
- Verdict: REMOVE WITH EDITS. Root `pyproject.toml` (members, sources, paths, import-linter),
  `deploy/Dockerfile` copy line, package lists and coverage flags in both CI workflows, lock file.

### `deploy/`
- What: Dockerfiles, compose, Prometheus, alertmanager, healthcheck, webhook receiver.
- Size: 1447 source, 1929 test (`observability/tests/test_deploy_artifacts.py`). n60 13.
- Keepers: none at run time; the backend runs as a launchd service. CI has a docker job.
- Verdict: OWNER DECIDES (will this ever run in a container or on a server?).

### Indicator golden parity gate
- What: backend indicators checked against fixtures from the old chart library.
- Where: `analytics/tests/goldens/`, `test_golden_parity*`, `scripts/*.mjs`,
  `regenerate-goldens.sh`, `openalgo-charts.pin`.
- Size: 731 source, about 91700 test lines, almost all fixture JSON. 2026-12-16, n60 2.
- Keepers: protects the indicators used by the workspace chart and `compute_indicator`.
- Verdict: OWNER DECIDES. The chart library it mirrors is no longer used by the UI. Cheap to
  keep as plain regression fixtures; the regeneration scripts and pin can go if the owner will
  never re-sync with upstream.

### Non-English locales
- Where: `frontend/i18n/locales/` (10 files, 23710 lines; `en.json` stays).
- Keepers: `i18n/index.ts` lazy loaders.
- Verdict: OWNER DECIDES. If removed: the loaders, language picker, i18n test.

### Dead frontend files
- `components/backtest/BacktestCharts.tsx`, `components/portfolio/PortfolioCompatibilityBadge.tsx`,
  `lib/cadence.ts` (537 source, 65 test). No page reaches them.
- Verdict: REMOVE NOW, with their tests. Confirm with `tsc` and the build.

### `trading/`
- `trading/scripts/seed_e2e_datalake.py`: KEEP (E2E lake).
- `trading/tests/` (about 39000 lines, 124 test files, 1413 tests) is where most route tests live:

| Folder | Files | Tests | Lines |
|---|---|---|---|
| interface | 49 | 616 | 16650 |
| parity | 27 | 177 | 8861 |
| contracts | 22 | 289 | 6636 |
| datalake | 19 | 249 | 5310 |
| scripts | 5 | 61 | 1008 |
| integration | 3 | 30 | 820 |

  Verdict: KEEP. Delete individual files with their feature. CI (`parity.yml`) runs `parity`
  and `contracts`. Moving the tree is tidying, not simplification.

### Root `tests/`, `scripts/`, `vibe-trading/shared`, i18n runtime
- KEEP. Root tests are guardrails and golden days; `scripts/` are CI gates, backup and dev
  stack; `shared/generated/api.ts` is the typed contract (regenerate after removing routes).

### Agent skill folders
- `.claude`, `.agents`, `.trae`, `.qoder`, `.pi`, `.crush`, `skills-lock.json` (about 4300 tracked
  lines of dev tooling, not the app). Untracked `skills/` too.
- Verdict: OWNER DECIDES.

### Leftovers (not tracked)
- `recent-changes.diff`, `pytest-of-apple/` (empty), `Dependencies/nifty500_list.csv.backup`,
  `docs/architecture-review/` tar.gz and visual-check files: REMOVE NOW.
- `vibe-trading/backend/` (68K, what is left of the deleted Node backend by the look of it;
  not opened) and `vibe-trading/dist` (build output): look, then remove.
- `tmp/` is 1.7G and holds `_backups`, `tradex_tmp_backup_2026-12-23`, `tick_lab*`,
  `parity_lab`, `momentum_abs`: OWNER DECIDES. Not recoverable once deleted.

## Docs

| Folder | Files | Lines | Last | n60 | Note |
|---|---|---|---|---|---|
| superpowers | 159 | 57480 (all file types) | 2026-12 | 100 | dated plans and specs of past work; 99 files mention removed parts |
| architecture-review | 40 | 44873 | 12-12 | 12 | snapshots; 19 mention removed parts |
| diagrams | 6 | 44816 | 12-12 | 1 | mostly generated |
| specs | 21 | 6078 | 12-24 | 8 | 16 mention removed parts; 0006 (Intraday Edge) is current |
| archive, audit, audits, investigation | 28 | 7620 | 09 to 12 | few | history |
| operations, runbooks, adr, api, design, top-level | | | | | operations and runbooks: keep |

"Mention removed parts" is a text match (`tradex_trading`, `openalgo-charts`, gateway,
`marketData.ts`, `frontend/src`), not a reading. Suggested: keep `ARCHITECTURE.md`, `README.md`,
`operations/`, `runbooks/`, `adr/`, `api/`; delete or archive the rest (git keeps it). OWNER DECIDES.

## Test suites (file and `def test_` counts; durations not measured)

| Package | Files | Tests | Package | Files | Tests |
|---|---|---|---|---|---|
| trading | 124 | 1413 | replay | 41 | 359 |
| execution | 135 | 1019 | domain | 36 | 382 |
| runtime | 104 | 992 | root tests | 34 | 530 |
| interfaces | 62 | 601 | application | 23 | 170 |
| brokers | 49 | 941 | reactive | 11 | 97 |
| strategy | 50 | 470 | config | 10 | 62 |
| market_data | 47 | 590 | duckdb-analytics | 8 | 119 |
| analytics | 35 | 448 | observability | 7 | 107 |
| vibe-trading frontend | 126 | 920 | scripts, httputil | 3 | 16 |

The `agent` package has no tests folder of its own.

## Ranked table (source + test lines)

| Candidate | Lines | Keeper dependencies | Verdict |
|---|---|---|---|
| Golden parity gate | 92450 (fixtures) | indicators on the chart | OWNER DECIDES |
| Docs history | ~160000 doc lines | none | OWNER DECIDES |
| Non-English locales | 23710 | language picker | OWNER DECIDES |
| Backtest engine and run backend | 17900 | chat backtest, application, day-state, correlation | OWNER DECIDES (lean keep) |
| Backtest pages | 5900 | run card, Dashboard | REMOVE WITH EDITS |
| Replay stream and synthetic ticks | 4600 | none in UI | REMOVE WITH EDITS |
| Scanner engine | 4600 | order pipeline, chat | KEEP |
| Options lab page | 3900 | Dashboard link | REMOVE WITH EDITS |
| Deploy | 3400 | none at run time | OWNER DECIDES |
| Example strategies and scanners | 2100+ | chat, screener backtest, boot | OWNER DECIDES |
| Chat option widgets | 1800 | chat (probably unreachable) | OWNER DECIDES |
| `tradex-agent` MCP and `/api/mcp` | 1550 | `.mcp.json` | OWNER DECIDES |
| Research artifacts | 1350 | none | REMOVE WITH EDITS |
| DuckDB MCP server and scanners | 1300 | none (query layer stays) | REMOVE WITH EDITS |
| Options backend | 1300 | option widgets | OWNER DECIDES |
| Benchmarks | 870 | one test | REMOVE NOW |
| Dead frontend files | 600 | none | REMOVE NOW |
| Correlation page | 560 | none | REMOVE WITH EDITS |
| Research journey | 340 | none | REMOVE WITH EDITS |
| `httputil` | 45 | none | REMOVE WITH EDITS |
| `reactive`, `observability`, strategy core, `trading/tests`, root tests, `scripts/`, `shared` | | core | KEEP |

## Questions for the owner

1. Should the chat agent keep backtesting (`backtest`, `backtest_intraday_screener`)? If yes, the
   engine and example strategies stay and only the pages go.
2. After the brain goes, what strategy will trade or be tested? If none, do the examples and
   `TRADEX_STRATEGY_IDS` wiring still matter?
3. Do you use options analysis at all (payoff, Greeks, volatility surface)?
4. Do you use TradeX tools from Claude Code or another MCP client (`.mcp.json`)?
5. Will you ever deploy with Docker and Prometheus, or only this Mac with launchd?
6. English only?
7. Will you ever re-sync indicators with the upstream chart library?
8. May old plans, reviews and diagrams under `docs/` be deleted? Is anything in `tmp/` needed?

## Not verified

- No tests, type check, build or app run. No durations.
- Widget reachability (finding 1) is from grep, not from a chat session.
- Frontend "page-only" sizes come from a regex import walk.
- Test line counts are matched by file name; shared tests may need edits, not deletion.
- Import checks cover static imports; dynamic imports by string were not searched.
- Activity dates are per path group, not per file. `vibe-trading/backend/` and `tmp/` contents not opened.
