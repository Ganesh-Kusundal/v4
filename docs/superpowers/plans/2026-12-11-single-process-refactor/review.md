# Independent review — single-process refactor plan (2026-12-11)

Read: the design HTML, the master plan (§0–§6), `corrections.md`, all 11 `verify/*.md` + `tests-wrong-home.csv`, `manifest.py`, `file-manifest.csv`, `check_ownership.py`. Code was opened only for section E and for the kill-switch / import-contract facts cited below. Nothing was run; `manifest.py --check` was not run (it rewrites the CSV). "Plan" = master plan; "C#" = `corrections.md` row.

## A. Design coverage

### The 15 correctness issues (design §1)

| # | Issue | Task | Named test | Verdict |
|---|---|---|---|---|
| 1 | Two fee models in one plan | W1C T5, W4B T1 | none (fixture `sizing.json` only) | **no named test** |
| 2 | Client can set gates; demo default state | W1C T2, T4 | T2 yes; T4 none | demo-default half untested |
| 3 | No recheck at confirm | W1C T1, W4B T3 | yes | ok |
| 4 | Second confirm route | W1C T3 (+C9) | yes | ok, but C9's file is not W1C's (see C) |
| 5 | Open trade demoted on reload | W1C T4 | **none** | no test |
| 6 | Circuit-prone mapping | W1C T6 | unnamed ("write the test first") | no named test; may not be a defect, so the wave-1 gate ("failed before, passes now") can be unmeetable |
| 7 | Kill switch lost on restart | W1A T2 | yes | ok; see D1 |
| 8 | Unknown-outcome record lost | W1A T1, T3 | yes | ok |
| 9 | HTTP gate fails open | W1A T4 (engine side) | engine test only | **route side has no task number and no test**; C-table says "closed by W1E", W1E's block has no such task |
| 10 | Backtest without costs/risk | W1E T4 | yes | ok; needs `agent/schemas.py`, which W1E does not own |
| 11 | Invalid input replaced | W1C T5 (Node), W1E T2 (modify) | T2 yes; Node half none | Python copy missed: `routes/lake_simulator.py:752,755` replaces a bad symbol with `RELIANCE.NS` and a bad strategy with `sma_crossover` — no task |
| 12 | Defaults shown as data | W1C T5 | **none** | no test |
| 13 | Lake written while read | W1B T1 | yes | ok |
| 14 | Fallback broker keeps primary's limits | **no task** — only a "Produces" line (`SyncService(..., broker_name)`) | **none** | plan §6 claims W1B covers it; it does not. Also needs W1D's same-wave `BaseBroker.limits` and `routes/lake_query.py` (W1E) |
| 15 | Silent non-subscription | W1D T1 | yes | ok |

Six of 15 have no named test (1, 5, 6, 12, 14, and the route half of 9).

### Design sections with no task or no test

- §2: `Fill.fees: Money`; drop `Quote.metadata`; "limits loaded once per trading day, a change is an event" — no task.
- §4: "one thread advances a pipeline", "a stage that cannot proceed emits a rejection event" — no test. No guard for "no `mode ==` below the root" although `routes/orders.py:131` reads `mode == "replay"` (verify/runtime-replay "Mode branches").
- §6/§7 commands: **arm/disarm live orders, trip/reset kill switch — no route, no CLI, no task in any workstream.** W1A only "produces" the events.
- §7: versioning (two versions served), `day state` and `job status` queries, a replay **stop** command — no task.
- §8: property tests for aggregator tick-split, cash conservation, idempotent re-apply, stop/target geometry — none. Guards "one fee function" and "no wall clock in domain/strategy/execution" — no task (W2A T10 moves code, adds no guard). Failure injection "broker timeout keeps its record and trips the switch" — no test.
- §9 phase 5: structured logs with correlation id, removal of `print` — no task.

## B. Verify findings not reflected in `corrections.md` or the manifest

### runtime-replay.md
- "Double wiring table" → the C-table's `build_pipeline` row names 7 inputs. Not named: idempotency guard, `DurableFillDedup`, risk baseline store (item 10); `fill_reference` hard-coded `next_open` in backtest vs config in live, `pending_max_age_bars`, `fill_delay_bars` (item 7); **error policy is opposite** (live: log + counter; backtest: abort run); scanner, strategy lifecycle/spec validation, two mark-to-market implementations.
- "Contract conflicts" 1–3 → the corrections' fix ("`build_pipeline` lives in `application`") breaks the contracts it cites: `application` forbids `tradex_analytics`, `tradex_market_data`, `tradex_config` (`pyproject.toml:409-417`) and `replay` forbids `tradex_application` (`pyproject.toml:277-282`). W3F `run_sharded` and the W4B desk (needs market view, indicators, config) are unresolved.
- "Not checked": whether paper simulates protective exits. The table says startup has none ("venue bracket"). W3A T10 `test_backtest_and_paper_same_journal_on_golden_day` cannot pass on the gap-through-stop day; no task gives the paper fill source the model.
- "Exceptions": `runtime/context.py` (delete), `data_only.py` (delete with the shell; the manifest OVERRIDE instead merges gateway boot *into* it), `feed_integrity.py` (should be W3B; manifest: W3A, wave 3b), `replay_controller.py` (becomes `ReplayRun`; manifest: modify).
- "Mode branches": mode passed down as flags (`startup.py:1220,1556` `live_orders_enabled or mode != LIVE`) — no task.
- "Clocks": `live_fill_bridge.py:368` wall-clock fill time; `backtest.py:401,1180,1578`; clock callables in the W3C files — no task.
- "Replay and lifecycle": `BacktestEngine(` built in `routes/chart.py:269`, `agent/tools.py:130` and 6 test dirs W3A cannot edit; W3A T4 deletes the wiring under them. No shim rule.
- "Tests": moving `trading/tests/runtime/conftest.py` makes its autouse fixture apply to the 10 files already in `runtime/tests/`. `runtime/tests/test_feed_*.py` import the feed files and are W3A's (3b), not W3B's.
- "Contract conflicts" bottom: `application/orders.py:197,254` already builds and submits brackets — "reuse, do not write a second path" is not in W4B.

### data-gateway.md
- "Merges / Two feed stacks": the survivor (`LiveHub`) has **no bus publish, no tape, no integrity tracker, no reconnect recovery/epochs, no readiness flag**. Corrections carry only C1 and C10. These are what drive the order gate's state.
- "Bar aggregation": four construction sites, the fill ledger wired at one. Two sites are `routes/stream.py:906,1104` (W3D, 3c); W3B T5 (3a) cannot reach them. Four batch aggregators "must agree" — no parity test.
- "Three history paths": `HistoryService` returns dicts, not the promised `HistoricalSeries`; fourth route `POST /api/lake/candles` has no fate.
- "Datalake root resolvers": after W1B T2 the import-time constant goes stale in `routes/chart.py:425`, `stream.py:197,1200`, `stream_indicators.py:146`, `feed_recovery.py:679`, `duck_analytics/config.py:32` — none are W1B's files. `FUND_STORE_DIR` is a second root.
- "Parquet write sites": `duck_analytics/testing.py:66` violates the T5 guard as written.
- "Lake scripts": `seed_e2e_datalake.py` is `W1B delete` in the manifest but is **W0 T1's golden-day generator** and the E2E fixture seeder. `datalake_stats.py` and `audit_symbol_resolution.py` need read-only `cli_lake` ops; W1B T3/T8 name none. `scripts/mypy_ratchet.py:36,38` names moved/deleted packages and is W5B (wave 5).
- "Gateway routes": `/v1/brokers`, per-capability `/v1/health`, the separate history executor (`routes/deps.py:32`) and `_Metrics` have no home; W3B T10 lists other routes only.
- "Exceptions / Tests": ~12 gateway tests exercise the HTTP shell; the manifest still **moves** them (`gateway/tests/test_auth.py` → `market_data/tests/feed/test_auth.py`).
- "Cross-ownership needs": `interfaces/_helpers.py:59-77`, `fastapi_app.py:362,376`, `routes/stream.py:115,904,1102` import what W3B moves/deletes in 3a; owners are W1E/W4A, INT, W3D (3c). No shim rule in corrections.

### exec-strategy-analytics.md
- "Contract conflicts", kill-switch row: **`engine.shutdown()` calls `KillSwitch.set()` (`engine.py:577`) and must not journal a trip**; reset and arm are two steps. Not in corrections. See D1.
- "Merges", live-orders gates: 8 sites; corrections list 3. Missing: `risk.py:93,777`, `_helpers.py:98,117`, `data_only.py:88,142`.
- "Merges", `RiskDecision`: `events.py:182` must keep module and name (journal allowlist); W2A T5 must delete the `research.py` one. Not stated.
- "Indicators": williams-fractals and ichimoku cannot equal their golden with one emit per candle; seasonality is not per-bar. The wave-2b gate ("every indicator: fold equals golden") is unchanged and unmeetable. Indicator values are `float`; the "prices are Decimal" constraint has no exemption.
- "Cross-ownership": W2D needs `startup.py:1192-1225` and `routes/chart.py:259` (also domain-support E17) — not in corrections. W2B must freeze four import paths through 2b — not stated.
- "Exceptions": `_round_trips.py` must move to domain (manifest: W2B modify → two pairing functions after 2a); five analytics modules with no production importer; `sensitivity.py` is "delete" in corrections and `modify` in the manifest.
- "Contract conflicts": `default_persistence_path(mode, broker)` lacks `runtime_dir`; `JournalUnavailable` in `domain/errors.py` is not W1A's; `build_indicator(spec)` needs params; `RiskLimits` is a third limits holder; `RiskManager` and `RiskConfig` disagree on `allow_short`.

### domain-support.md
- E11: wall-clock defaults in domain types (`events.py:42`, `execution.py:287`, `market.py:137`, `market_builder.py:109`). W2A T10 names four other files. **An event timestamp defaulting to now() is what breaks a journal hash**; W0's determinism test depends on it.
- E12/E13: committing untracked `domain/research.py` in L0.7 adds a second `RiskDecision` and turns `tests/test_unique_toplevel_names.py` red. Not in L0. W2A T1 (`Trade`, `Clock`) hits the same guard, an INT file.
- E4: `domain/events.py` is `W1A W2A` only. W3C (`DayEvent`), W4B (proposal events), W4D (ladder events) and W3G each add journal events and own neither `events.py` nor the allowlist in `sqlite_event_store.py`.
- E15 (`tests/domain/test_order_status.py` tests the kill switch, owned by W2A), E19 (`tests/regression/test_http_auth_data_routes.py` should be deleted), E25/E26/E28 (golden generator scripts, `bootstrap_vibe_trading.sh`, `benchmarks/bench_order_path.py`: untouched, no owner), E30, E31 (`market_builder.py:41` defaults volume to 0).
- M16: weekday-rule copies in `sync_service.py:81,289,319,388`, `gap_detector.py:71`, `gateway/freshness.py:85`; W3B T9 names `parquet_storage.py` only.
- Contract conflicts C2 (`candle_ts` vs `timestamp`), C3, C4 (a default `closed` is a defaulted value), C5 (`cash_provider` callable in a frozen type), C11 (`pair_round_trips` drops the bars MAE/MFE need).

### brokers.md
- Contract conflict 4: `subscribe_depth_30` has three behaviours and the port docstring (`protocols.py:151-184,310-320`, a W2A file) still blesses `None`.
- Contract conflict 6: four contract suites exist, none fixture-driven, no fixture directory; W1D T3 is a fold plus new recordings, not sized.
- Cross-ownership 5: limits consumers in `market_data` read the singleton; `BaseBroker.limits` is unused until W1B switches in the same wave (issue 14).
- Cross-ownership 9, 11: `.github/workflows/parity.yml:76` and `tests/test_guardrails.py:341-346` (INT) are not listed anywhere.
- "Rows whose action is wrong": shims (`dhan|upstox/{instruments,master,auth_flow}.py`), docstring-only mixins, generated `proto/*_pb2.py` that W5B must skip.

### interfaces.md and routes-python.md
- Contract conflict 2: 17 lake-route failures returned as HTTP 200 — no task.
- Contract conflict 4: `/stream?stream=&from_seq=` selects a run; how a client selects instruments and how `seq` stays gap-free per client is undefined. This is a hole in W3D's contract, not a detail.
- Contract conflicts 5–8, 10: two version fields; two meanings of "run"; agent SSE is a second stream; no stop command; W1E T8 (wave 1) matches a tie-break W2C T4 changes in 2b.
- Cross-ownership C2, C4, C9, C10: W1E needs `agent/schemas.py`; W1B needs `lake_query.py` (same wave as W1E); W4A T4 needs `fastapi_app.py`; W4B/W4C need route modules W4A owns.
- E1: 16 auth-only tests (corrections say 11); manifest adds W4F as owner but the action is still `move`. E2: `interfaces/tests/agent/*` are W1E/W4A, needed by W4D; W3D owns 5 files and no tests while 52 interface tests import them.
- M4: the same order reports two status strings (`routes/orders.py:177,195` vs `:308,343`) — no task. "Auth removal list": `audit_identity` (`orders.py:369`) must be rewritten, not unwired.
- duckdb section: an in-memory DuckDB cannot be read-only; the equivalent (external access off, config locked) is not in the reworded W4D T3; `lake_query.py` runs its own SQL beside the service.
- routes-python "(P)" fates (duplicate account/search/book/screener routes, `stats` message) have no owner decision.

### node-backend.md, routes-node.md, frontend.md
- Gaps 6–10: which of 17 Node tools survive; agent sessions are two stores (migrate or start empty); run-page tabs that become 404; **no dev proxy and no static mount/SPA fallback in core**; UI reads `{detail}`.
- "Node-side state": cut-over with no pending proposals; the **uncertain** proposal state must survive the port (not in W4B T2); intraday journal entries need an import or a drop decision.
- "Exceptions": 71 backend tests are the only executable spec of desk behaviour; the plan ports against 5 fixtures and names no Python counterparts. `openingRange` and `volumePace` have no fixture.
- routes-node "Frontend calls with no backend route": `GET /api/reports/:id` (`frontend/lib/api.ts:63`) — only the other dead path made it into corrections.
- frontend "The three delete files": `lib/tearsheet.ts` needs server monthly/annual returns and drawdown episodes first — no backend task. "Tests": the files with the most browser math and the only socket have no tests. `ConfirmDialog.tsx`, `lib/apiAuth.ts`: delete in the text, `modify` in the manifest.

## C. Internal contradictions

1. **Wave labels disagree.** Plan §5 headings: W3A and W3B "wave 3a", W3C and W3D "wave 3b"; §0.4: W3E/F/G "wave 3b". Plan §4 table, corrections and `manifest.py` `WAVE`: W3B=3a, W3A=3b, rest 3c.
2. **`manifest.py` has dead rules (first match wins).** `observability/tests/test_deploy_artifacts.py` ("W4F W5A") sits after `observability/`; the CSV row is W5A only. `replay/.../monte_carlo.py` and its test ("delete") sit after `replay/`; the CSV row is `W3A W3F modify`. Corrections rely on both.
3. **Tasks assigned to files the workstream does not own** (`check_ownership.py` will reject each):
   - C8, C9 → W1C, but `frontend/pages/IntradayEdge.tsx` and `frontend/lib/api.ts` are W4E (wave 4b).
   - W3A T12 → `execution/fill_sources.py` is `W1A W3G W5B`.
   - Replay guard "moves to W3D" → `replay_guard.py`, `routes/orders.py` are `W1E W4A`.
   - W3B T10 routes → `interfaces/.../routes/` is W1E/W4A; W3B owns nothing under `interfaces/`.
   - W4C T2 "core `/options/*` routes" → W4C owns `analytics/` only.
   - W0 T4 (loopback assert) → `fastapi_app.py`, `cli.py` are INT. **W0 owns zero manifest rows**; `tests/golden/` falls under INT, so `check_ownership.py W0` fails on every file W0 creates. W0V's `leads.md` is under `docs/` (W5D).
   - W4A T1 "response model on every route" → `routes/agent.py` is `W1E W4D`. W4A T4 → `fastapi_app.py`.
   - W2D T3 is implemented in `domain/paths.py` (W2A), which W2A T10 moves.
4. **`build_pipeline` has two homes**: `runtime/.../pipeline.py` (plan §5 W3A, guard T5) vs `application` (corrections), and the second violates the import contracts (see B).
5. **Same-wave dependencies the graph omits**: W1A→W1E (`orders_allowed`), W1D→W1B (`limits`), W4B→W4D (`desk.propose`), W4C→W4A (routes). Plan §4 "longest path" lists W2B→W3B, an edge the graph does not have.
6. **Gates that cannot be met as written**: wave 2b (hard indicators); wave 4a ("equal the W0 fixtures" vs C11 re-capture, and plan §0 "W4B fee parity waits" on blocked T13 — so 4a, 4b, 4c wait on external evidence with no fallback); W3A T3 `test_replay_does_not_block_live_orders` is in 3b, the guard goes in 3c; wave 2a "no caller changed yet" vs W2A T3.
7. **Numbering**: W2A has T1–T6, T8–T10, no T7 (the task moved from W2C has no number). W1B has no T6. W4D T4 is defined twice (plan §5 and §0.5) and again as D5. W4D T2 and T5 are different tool sets. Plan §0.2 sends T32–T39 to "W3B T7–T8"; §0.3 covers T34, T37, T38, T39 only.
8. **Names two ways**: `brokers/tests/contract/` (plan W1D) vs `tests/contracts/` (manifest); `all_definitions()` (plan) vs a tuple (verify/interfaces M1); 11 vs 16 auth-only tests; the renamed order-gate class has no name anywhere; `OrderGate` vs the existing `Session.order_gate`.
9. **Stale numbers in plan §3**: "2,029 files; 1,127 modify · 641 move · 165 delete · 96 untouched". The CSV has 2,143 rows: 1,113 / 661 / 262 / 107. "3 math files deleted" in the UI: the manifest deletes 2.
10. **Plan §5 "Files" lines contradict the manifest**: W1D lists `trading/tests/contracts/**` and `sdk/**` (manifest: INT, W3A); W3A lists `trading/tests/runtime/**` (manifest: W3B first); W3C lists 3 files (manifest adds `startup.py`, `session_impl.py`).
11. **Global Constraint "nothing under `deploy/` changes"** vs D2 and the `deploy/Dockerfile` INT row; `deploy/compose.yml:145-154` keeps describing the Node and gateway services.

## D. Ordering risks for real money

1. **After wave 1 the kill switch can become unresettable.** W1A T2 rebuilds it from the journal. Today the only reset is a restart (`startup.py:1288` seeds from config), shutdown sets it (`engine.py:577`), and there is no trip/reset/arm route or CLI anywhere in `interfaces/src` (grep: no `kill_switch`). Nothing in the plan adds one. Outcomes: every clean shutdown persists a trip, or someone "fixes" it by re-seeding from config and reopens issue 7. Needs a reset/arm command and a "shutdown is not a trip" test **in wave 1**.
2. **Waves 3a → 4c: the live desk loses its data source.** W1C exists because "real orders pass through" the Node service until W4F. That service reads quotes, bars and depth from the gateway (`backend/services/gateway.ts`, `/v1/*`). W3B guts the gateway in 3a, C10 forbids its second broker session, the shell is deleted in 4c, and nobody owns `vibe-trading/backend/` between wave 1 and 4c. Either the gateway keeps running with a second session and token mint, or the confirm-time price recheck (W1C T1) has no price. The plan says nothing. Also in 4a W4A changes the core error shape and returns 202 while Node still classifies rejected vs uncertain from core responses.
3. **Wave 3a: the feed gate can vanish silently.** `engine.py:706` checks readiness only when a supervisor is bound; with `None` and `require_feed=False` there is no gate and no error (`engine.py:698`). The survivor hub has no readiness, recovery or integrity logic (B). One test (`test_stale_feed_blocks_entries`) covers stale ticks only. Needed at the 3a gate: live and paper boot bind a readiness object with `require_feed=True`; ready only after recovery; halted stays halted.
4. **Wave 3b: `build_pipeline` can drop live-only guards.** Backtest has no idempotency guard, fill dedup, risk baseline, feed gate, durable-event requirement or fail-closed cash. The gate is "backtest equals replay" plus a same-object-graph test, which rewards the common denominator. No test asserts the live pipeline still has each guard, startup reconciliation and OMS recovery. The opposite error policies are not decided.
5. **Wave 2b: risk limits wiring.** W2D changes `RiskManager` to take `RiskLimits`; the only production call (`startup.py:1192`) is not W2D's, and `routes/chart.py:259` calls `RiskManager()` with no limits. No test that every configured limit reaches the manager after 2b.
6. **Wave 3c: the day machine is a new way to block exits.** "Order entry is legal only in OPEN" and a failed precondition "holds the state". After a mid-day restart with an open position and a failed reconcile, the system sits in PRE_OPEN. The plan does not say cancels and risk-reducing orders stay legal outside OPEN.
7. **Wave 4a: auth dependencies are stripped before the loopback assert is guaranteed.** It covers live mode only (`fastapi_app.py:603-615`), `--host` is free, and the task that widens it (W0 T4) sits in files W0 does not own.
8. **Wave 4b: no halt control in the UI.** Node's `global_halted` goes; Python has no kill-switch command (item 1).
9. **Wave 1, lesser:** the route half of issue 9 stays fail-open until someone wires it (engine still denies, so no regression). Removing `NullStreamBackend` makes `live.py:603` raise for HTTP-only Upstox use (history, sync) until W3A owns that file in 3b.

## E. Spot-check of code claims in `corrections.md`

| Claim | Code | Verdict |
|---|---|---|
| C1 `execution/engine.py:706` refuses orders when the supervisor is not ready | `:706-712` rejects `feed_not_ready` | confirmed |
| C2 allowlist names `tradex_runtime.bar_aggregator` as a string, `sqlite_event_store.py:422-424` | `:424` `("tradex_runtime.bar_aggregator", "BarFrame")` | confirmed |
| C3 pair rule `brackets.py:164-168`, `domain/execution.py:126-130` | lone leg dropped with a warning; `ValueError` without both | confirmed |
| C5 boot refuses without limits, `config/schema.py:295-312` | cited lines are the `MissingRiskLimitError` class; the `raise` is at `:292` | confirmed (range off by 3) |
| C6 backtest has no risk manager by default, `backtest.py:831` | `allow_negative_cash=self._risk_manager is None` | confirmed |
| C7 `LiveDeskView.tsx:170-202` computes gates, score, stop, target | exactly that | confirmed |
| C8 `pages/IntradayEdge.tsx:86-96` PUTs the browser copy first | `saveIntradayWorkspace(saved)` before any server read | confirmed |
| C9 `frontend/lib/api.ts:972` posts to `/orders/confirm`; route is `/api/orders/confirm` | `BASE = ""` (`api.ts:20`); `backend/routes/workspaceRoutes.ts:79` | confirmed |
| C10 gateway boots a session per broker, `gateway/brokers.py:249-278` | `build_runtimes` | confirmed |
| W1D T4 stale `__all__` entry, `common/__init__.py:110` | present | confirmed |
| Loopback assert is live-only, `fastapi_app.py:603-615` | returns early unless mode is live | confirmed |
| Other gates at `session_impl.py:523-531`, `routes/orders.py:150-160`, `fastapi_app.py:230` | all three; the last two default to `True` | confirmed |
| `upstox/client.py:407,431` returns `NullStreamBackend`, bound unchecked at `runtime/live.py:603` | yes | confirmed |
| "Engines without a journal are built at … `routes/chart.py:259`" | `:259` is `risk = RiskManager()`; the engine is at `:269` | **wrong line** (substance holds) |

13 confirmed, 1 wrong line. The corrections' code claims are reliable; its ownership claims are not (C3).

## F. Over-scoped for one operator

- **W3E, W3F, W3G** (set-wise screen, shards + feature cache, modelled-depth fills). New product, not refactor. W3E is a second implementation of screen predicates held equal by tests — the pattern the design removes. W3F has no target (W0 T5 "recorded, not targeted"). Defer until the one pipeline is measured too slow.
- **Plan §0.5** (W2C T7, W4D T5–T7, W4E T8, the promotion ladder). A new feature tier. Defer past wave 5.
- **W6A, W6B.** Remove from this plan; they are separate projects.
- **W5C** (move 571 test files). Pure churn with known breakage (63 `risk_support` importers, 16 `parents[3]`, unowned generator scripts, conftest scope change) and no trading benefit. Do not do it.
- **W2B for all 102 indicators** with snapshot/restore. Strategies use about eight. Convert those; delete the five analytics modules with no production importer; leave the rest batch.
- **W1C T4–T6.** Fixing sizing and mappings in code that is deleted, then porting again in W4B. Cheaper: no live trading through the Node desk during the refactor; keep T1–T3 and the C8/C9 fixes.
- **Auth deletion** (strip 9 files, delete 16 tests). `require_auth` already fails open with no key (`auth/deps.py:128-129`, per verify/interfaces). Leaving it costs nothing.
- **D1 ports**: research artifacts, CSV export, scheduled runs, custom providers, session goals, pixel office, swarm, alpha catalog, Node paper accounts, connections — drop all. W4C T2 (surface diagnostics, strategy compare): port only if used.
- **Envelope versioning** ("both versions served for one release"): UI and backend ship together. Drop.
- **W5A latency budgets in CI, T38/T39 soak, 24 workstreams with a fresh reviewer each.** Five parallel agents in wave 1 with 42 same-wave test collisions that only the integrator can fix is slower than three.

## Verdict

**Not ready to start wave 0. Stage L0 may start** (it only lands and reviews existing work) once item 1 below is added to it.

The corrections fixed the worst file-level errors (the order gate marked delete, the journal allowlist), and their code citations check out. What remains is structural: ownership assignments that the plan's own checker rejects, an import-contract "resolution" that fails the contracts, four wave gates that cannot pass, and no statement of when the system is allowed to trade live during waves 3a–4c.

## Must fix before wave 0

1. L0: handle the second `RiskDecision` that committing `domain/research.py` exposes (`tests/test_unique_toplevel_names.py`), or L0.7 lands red.
2. Give W0 and W0V real ownership rows (`tests/golden/**`, the capture test, `leads.md`, the loopback assert in `fastapi_app.py`/`cli.py`), and keep `seed_e2e_datalake.py` (not `W1B delete`).
3. Fix `manifest.py` rule order (the two dead rules), align delete rows with corrections' "Dead code confirmed", then make plan §3 numbers, §5 "Files" lines and §5/§0.4 wave labels match the manifest.
4. Re-home every task in C3 to an owner the checker accepts (C8, C9, W3A T12, replay guard, W3B T10, W4C T2, W4A T1/T4, W2D T3).
5. Add to wave 1: a kill-switch reset and live-arm command (CLI is enough), "shutdown is not a trip", and tests for both.
6. Write a "live trading allowed?" column in the plan §4 wave table, and decide the gateway's state between 3a and 4c (suspend live desk trading, or keep the shell running and drop C10's test until 4c).
7. Decide `build_pipeline`'s package against the real contracts (`pyproject.toml:277-282,409-417`) and list the exact INT contract edits; same for the W4B desk and W3F.
8. Add gate tests: 3a — readiness bound and `require_feed=True` in live and paper; 3b — the live pipeline has each guard in verify/runtime-replay item 10 plus reconciliation and recovery; 2b — every configured limit reaches `RiskManager`.
9. Rewrite the unmeetable gates: 2b (hard indicators), 4a (fixtures after C11; what happens while T13 is blocked), 3b (`test_replay_does_not_block_live_orders`), wave 1 (issue 6 may not be a defect).
10. Give issue 14 a task and a test; give issues 1, 5, 12 and the route half of 9 named tests; add the `lake_simulator.py:752,755` silent substitution to W1E.
11. Add W2A work for wall-clock defaults on events (domain-support E11) before W0's hash is trusted, or state that the W0 harness canonicalises timestamps.
12. State which workstream adds each new journal event to `domain/events.py` and the unpickle allowlist (W3C, W3G, W4B, W4D).
13. W3C: cancels and risk-reducing orders are legal in every day state; add the test.
14. Cut scope per F, or record the owner's decision to keep each item.
