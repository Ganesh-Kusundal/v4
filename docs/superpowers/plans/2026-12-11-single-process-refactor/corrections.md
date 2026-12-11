# §0.6 Corrections from the per-file verification (2026-12-11)

**These override §5 of the master plan wherever they differ.**

Nine read-only checks read the code against the plan. Their reports are in `verify/` beside this file and are part of the plan:

- `routes-python.md` — 69 routes, fate each
- `routes-node.md` — 125 routes + relay, fate each
- `data-gateway.md` — fate of every gateway and feed file, 20 gateway routes
- `runtime-replay.md` — side-by-side table of the two wirings
- `frontend.md` — class of every UI file
- `tests.md`, `tests-wrong-home.csv` — real home of every test by its imports
- `domain-support.md`, `brokers.md`, `exec-strategy-analytics.md`, `interfaces.md`, `node-backend.md`

A workstream lead reads its verify file before writing steps. `file-manifest.csv` now carries the checked target, layer and a note per file, and its check also fails on duplicate targets.

## What "no overlap" means now

The manifest check proves no two workstreams in a wave own the same *file*. It does not prove a wave is safe by *import*: 85 test files import code another workstream changes in the same wave. Rule: a workstream never edits a test it does not own; if its intended change breaks one, it lists the test and the reason in its hand-off, and the integrator (or the test's owner in a later wave) fixes it at merge.

## Wave 3 is a sequence, not a pair

Four checks found that the feed merge, the pipeline and the day lifecycle all rewrite `runtime/startup.py`, and that `trading/tests/runtime/conftest.py` imports the feed files, so the whole runtime suite fails to load mid-merge.

New order: **3a W3B** (feed and history) → **3b W3A** (pipeline) → **3c W3C, W3D, W3E, W3F, W3G** in parallel. `startup.py` passes W1A → W3B → W3A → W3C.

## Safety-critical corrections

| # | Plan said | Code says | Correction |
|---|---|---|---|
| C1 | Delete `runtime/feed_supervisor.py` as the second supervisor | It is the order gate: `execution/engine.py:706` refuses orders when it is not ready. The gateway class of the same name chooses a broker | Move to `market_data/feed/readiness.py` and rename; gateway's becomes `rebalance_actor.py`. `test_stale_feed_blocks_entries` passes before and after the move |
| C2 | Move `bar_aggregator.py` | The journal allowlist names `tradex_runtime.bar_aggregator` as a string (`sqlite_event_store.py:422-424`) | Keep the old path as an alias in the allowlist; `test_bar_revised_written_before_move_replays_after` |
| C3 | `Bracket` with optional target, `Decimal` | Stop and target are a pair by rule (`strategy/core/brackets.py:164-168`, `domain/execution.py:126-130`); prices are `Price` | `Bracket(stop: Price, target: Price, trail: Price or None)`. A lone leg stays invalid |
| C4 | "Every strategy emits `bracket`" (W2C T2) | Only 1 of 10 strategies declares a stop today | Adding stops to nine strategies is a trading-behaviour change. Decided (D3): keep today's behaviour |
| C5 | `load_risk_limits` "with documented defaults" | Boot refuses to start without limits (`config/schema.py:295-312`) | Fail closed stays. No defaults |
| C6 | `limits` mandatory in `build_pipeline` | Backtest runs with no risk manager by default (`backtest.py:831`) | Mandatory stays; golden hashes change once, with this reason recorded |
| C7 | Delete `frontend/lib/intradayEdge.ts` as browser math | It is the desk API client (14 fetch sites, 35 wire types, 9 importers) | Modify, not delete. The math to remove: `LiveDeskView.tsx:170-202` (gates, score, stop/target), `IntradayChartSidecar.tsx:161-185` (forming candle), `WatchlistSizerTab.tsx:206-208` (size), smaller sites in `verify/frontend.md` |
| C8 | — | `pages/IntradayEdge.tsx:86-96` PUTs the browser's workspace copy over the server's on load | Server copy wins. Moved forward to W1C T2 (live today) |
| C9 | — | `frontend/lib/api.ts:972` posts the chat order-confirm to `/orders/confirm`; the route is `/api/orders/confirm` | Live defect. W1C T3 |
| C10 | Merge gateway into core | Gateway boots its own session per broker (`gateway/brokers.py:249-278`) | One session per broker after the merge; `test_one_broker_session_after_merge` (W3B) |
| C11 | W0 captures TS fixtures, then W1C fixes sizing | The 4a gate would compare against pre-fix values | Capture of sizing, gates and fees fixtures moves to the end of wave 1 (INT), after W1C |

## Contract corrections

| Contract | Correction |
|---|---|
| `build_pipeline` signature | Add the inputs both wirings use today: opening cash and its live source, fee calculator, metrics sink, bus threading mode, feed-readiness port, order-update event source, corporate actions. Exact list and both call sites: `verify/runtime-replay.md`, "Double wiring table". W3A T1 starts by turning that table into the signature |
| Stop/target/resting-order fill model (`backtest.py:853-1169`, `:1590+`) | Not wiring. New task **W3A T12**: move into `SimulatedFillSource` (`execution/fill_sources.py`), behaviour unchanged, golden hashes equal |
| Import contracts block the layout | Today: `replay` may not import `runtime`; `application` may import only `domain` and `execution`; `runtime` may not import `analytics`; `analytics` may not import `market_data`; `market_data` may not import `brokers` or `runtime`. Resolution: `build_pipeline` takes ports and lives in `application`, not `runtime`; `runtime` stays the composition root that builds adapters and calls it; W3E's fast screen takes a `LakePort`; `instrument_from_id` moves to `domain` (**W2A T8**), which clears three of the gateway edges. Any remaining contract edit is an INT task named in the wave's merge notes; `ignore_imports` stays empty |
| `StreamBackendMissing` | Subclass of the existing `BrokerUnavailableError` (tests pin that type). Close the silent path: `upstox/client.py:407,431` returns `NullStreamBackend`, bound unchecked at `runtime/live.py:603`. Paper adapter raises too; `test_broker_contracts.py:162-169` is updated deliberately |
| `BaseBroker.limits` | `BrokerIntradayLimits` holds both brokers' fields in one object; split per adapter first (W1D now co-owns `config/broker_limits.py`) |
| `Indicator` protocol | `IndicatorValue` must be defined (W2A). Existing streaming protocol: `incremental.py:38`. Surviving spec: `indicators.py:883`. Of 102 indicators: 5 streaming, 90 straightforward, 4 hard, 3 conditional. Six strategies call batch indicators directly and two keep private RSI/ATR copies; those are W2C files, so W2B lands first and W2C adopts |
| Event envelope | Add `quote` and `depth` types (emitted today, `routes/stream.py:464,490`). Wire names are hyphenated (`replay-start`); the 17 inbound message types are in `verify/routes-python.md` |
| `fill_model` on fills | Field does not exist; add in W2A (**T9**) so W3G can set it |
| SQL guard (W4D T3) | The guard is text matching on an in-memory connection; the agent never calls that service, only `routes/lake_query.py:390` does. Task becomes: parse with DuckDB's own parser inside the service |
| Journal in every mode, one order gate (W1A) | Engines without a journal are built at `replay/backtest.py:814` and `routes/chart.py:259`; other gates sit at `runtime/session_impl.py:523-531`, `routes/orders.py:150-160`, `fastapi_app.py:230`. W1A delivers the engine side; call sites are closed by W1E (routes), W3A (backtest, session) and INT. New events go into the unpickle allowlist |
| Domain purity | `paths.py:66`, `rate_limiting.py:95`, `universe.py:58`, `clocks.py:24` read wall clock, env or files today. **W2A T10**: move behind ports or out of `domain`; the three rate-limiter classes merge here, not in W1D |

## Tasks removed or moved

| Task | Change |
|---|---|
| W1D T5 | Removed. The `mode` in `upstox/ws_streams.py` is the Upstox subscription mode |
| W1D T4 | `ReconnectingStreamBackend` is already gone in the tree; remove the stale `__all__` entry (`common/__init__.py:110`). `TokenRefreshScheduler` has 0 non-test constructions: delete |
| W1D T2 | Backend-level fold is done (uncommitted); adapter-level lifts remain |
| W1E "one strategy registry" | Only `sma_cross` has a `StrategyDefinition`; the chart offers three. Moves to W2C (write the definitions), then W4A (routes use them). The duplicate is `routes/chart.py:152` vs `agent/tools.py:207` |
| W2A "no caller changed" | Not possible: `SystemClock` has six uses in `startup.py`; the holiday constant has callers in three packages. W2A adds new names and keeps old ones as aliases; each alias is removed by the wave that owns its callers |
| W2C T6 | Edits `domain/strategy.py`, which W2C does not own. Moves to W2A |
| W3A T4 replay guard | It is `interfaces/replay_guard.py`, used in `orders.py`, `stream.py`, `fastapi_app.py`. Moves to W3D |
| W4E T6 replay controls | No replay UI exists today: a new build. Backtest is one synchronous call with no run id |
| W4E T4 | Reworded: browser storage holds presentation preferences only (theme, layout, language): no trading state, no API key, no cached server results |
| W4E T5 lint | Rule: no arithmetic outside the display-formatting module; exceptions listed in the lint config with a reason each |
| W4F auth removal | Auth dependencies are imported in six route files, `stream.py`, `models.py`, `cli.py`. W4A strips them in 4a; W4F deletes the package and the 11 auth-only tests. The loopback assert covers live mode only today (`fastapi_app.py:603-615`): W0 T4 extends it to every mode |
| W5C test move | 81 files have a different home by imports (`tests-wrong-home.csv`). `trading.tests.risk_support` is imported by 63 files: becomes a shared test-support module first. 16 files find the repo root by `parents[3]`: replaced by one helper. Six golden-generator scripts hard-code the old path. 34 tests exercise deleted modules: deleted or rewritten with their subject |

## Work the plan did not have

| Where | Task |
|---|---|
| **W3B T10** | Core routes for what only the gateway serves: instrument resolve, depth, fundamentals, news, expired contracts, batch quotes/history (10 of the 20 gateway routes). Created by W3B, registered by INT |
| **W1B T8** | `sync_universe.py` and `sync_fundamentals.py` become `LakeWriter` operations; `market_data/universe_sync.py:34` (a third parquet write site) goes through the writer |
| **W4B T4** | Candidate building: import, VWAP, opening range, pace, beta, tick and news evidence, heatmap sync (about 1,000 lines in the Node backend with no home). Produces `Candidate` and `MarketView` |
| **W4B T5** | Desk operations missing from "Produces": `cancel`, workspace projection, guardrails, journal analytics, day roll |
| **W4C T2** | Strategy compare and volatility surface/diagnostics (3 live routes); core `/options/*` routes. No Black–Scholes exists in Python today |
| **W4D T2 (sized)** | 17 of the Node agent's 19 tools have no Python equivalent; provider API keys need a store once the Node backend is gone |
| **W4E T9** | Rewire the client: about 97 of 122 endpoints the UI calls exist only in the Node backend; the other 25 have a Python route under a different path. `lib/api.ts` declares 152 wire types by hand |
| **INT** | `deploy/Dockerfile:61-62`, `scripts/predeploy_gate.sh`, `scripts/coverage_floors.py`, `scripts/dev_stack.sh`, `observability/tests/test_deploy_artifacts.py` reference the gateway and `httputil`: minimal edits at the 4c merge (decision D2) |

## Dead code confirmed

Delete in the owning workstream, after a fresh grep: `domain/{order_id,fill_references,fill_fingerprint}.py` (test-only importers), `runtime/{environments,clocks}.py`, `replay/monte_carlo.py`, `analytics/.../goldens/` (90 stale files, no reader), `analytics/sensitivity.py`, `frontend/components/common/ConfirmDialog.tsx`, 13 unused response models and 2 error models in `interfaces`.

## Owner decisions — decided 2026-12-11: the owner accepted every default below

| # | Decision | Decided |
|---|---|---|
| D1 | 37 Node routes with no fate, 36 with UI callers (`verify/routes-node.md`): research artifacts, scheduled runs, custom providers, session goals, uploads, alpha catalog, market overview / heatmap / sentiment / news / macro-volatility, expired contracts, rebalance, CSV export, pixel office | Port what feeds the plan chain (market overview, heatmap, news, expired contracts, research artifacts, CSV export); drop the rest |
| D2 | `deploy/` was to be untouched, but deleting the gateway breaks the Dockerfile and deploy tests | Minimal edits only, by INT |
| D3 | Add stops to the nine strategies that declare none (C4) | No: keep behaviour; add later per strategy with its own backtest |
| D4 | `gateway/portfolio.py` (broker holdings, positions, funds): keep as a runtime service, or delete because the desk reads the journal book | Keep as `runtime/broker_portfolio.py`; it is the reconciliation source |
| D5 | Which model provider(s) the one agent runtime keeps | Keep the two Python adapters; port the third only if used |
| D6 | TypeScript type generator as a dev dependency (W4A) | Yes |


---

# Part 2 — Fixes from the independent review (2026-12-11)

`review.md` beside this file is the review: verdict "not ready for wave 0", 14 must-fix items. This part resolves items 1–13. Item 14 (scope) is owner decisions D7–D11 at the end. **Where Part 2 differs from Part 1 or from the master plan, Part 2 wins.** Review sections A and B list further findings per verify file; each workstream brief (see "Before wave 0") must close the ones in its area.

## R1. Stage L0 additions

- **L0.8** Committing `domain/research.py` exposes a second `RiskDecision` (`research.py:1172`) and turns `tests/test_unique_toplevel_names.py` red. Rename the research one before the commit. `events.py:182` keeps its module and name, because the journal allowlist names it.

## R2–R4. Ownership (now in the manifest and `check_ownership.py`)

| Task | Owner fix |
|---|---|
| W0 creates `tests/golden/**` | `tests/golden/` is W0's; `check_ownership.py` grants directories a workstream creates (`NEW_DIRS`) |
| W0V writes `leads.md` | Granted the plan folder |
| W0 T4 loopback assert | Is an **INT** task (files are `fastapi_app.py`, `cli.py`). Must land before W4A strips auth dependencies; it is in the wave-0 gate |
| W0 T1 generator | `trading/scripts/seed_e2e_datalake.py` is kept (W1B, modify), not deleted |
| C8, C9 (browser overwrite; dead confirm path) | W1C now co-owns `frontend/pages/IntradayEdge.tsx` and `frontend/lib/api.ts` (then W4E) |
| W3A T12 (fill model into `SimulatedFillSource`) | W3A now co-owns `execution/fill_sources.py` (W1A → W3A → W3G → W5B) |
| Replay guard removal | W3D now co-owns `interfaces/replay_guard.py` and `routes/orders.py` |
| W3B T10 core market routes | W3B co-owns `routes/_market_helpers.py`, which grants it the routes directory; INT registers |
| W4C T2 options routes, W4B desk routes | Written by **W4A T7** after W4C and W4B merge. Wave 4a merge order becomes W4C, W4B, W4D, W4A (the schema snapshot must come last anyway) |
| W4A T1 on `routes/agent.py` | W4D adds the response models in its own file |
| W4A T4 one error shape in `fastapi_app.py` | INT task at the 4a merge |
| W2D T3 runtime dir | The code is `domain/paths.py`: moves into W2A T10 |
| Two dead manifest rules | Fixed (rule order). `sensitivity.py`, `ConfirmDialog.tsx`, `runtime/context.py`, `gateway/tests/test_auth.py` now delete; `feed_integrity.py` is W3B's |

**Shim rule (new, all waves).** A workstream that moves or renames a module leaves a re-export at the old path when any importer is outside its ownership. It lists each shim in its hand-off. The importer's owner removes the use in its own wave; INT deletes the shim when the last use is gone, and at the latest at the 4c merge. This covers `fastapi_app.py:362,376`, `routes/stream.py:115,904,1102`, `interfaces/_helpers.py:59-77` after W3B, and `BacktestEngine(` callers in `routes/chart.py:269`, `agent/tools.py:130` after W3A.

**Journal events (item 12).** New events are declared by the workstream that owns `domain/events.py` at that time, not by the consumer: W2A declares, in wave 2a, every event the later waves need — `DayAdvanced`, `DayTransitionBlocked`, `ProposalCreated/Confirmed/Expired/Uncertain`, `PlanPromotionRequested/Confirmed`, and the `fill_model` field. The allowlist guard derives its closure from `events.py` (0009 R06), so declaring is enough. An event discovered later is requested from INT, who adds it between waves.

## R5. Kill switch and live arming (wave 1)

Finding: W1A persists the kill switch, but today the only reset is a restart, `engine.shutdown()` sets the switch (`engine.py:577`), and no route or CLI exists to trip, reset or arm.

- **W1A T8** `ExecutionEngine.trip(reason)`, `.reset()`, `.arm_live()`, `.disarm_live()`; each writes its event. Shutdown stops order entry without journaling a trip. Tests: `test_shutdown_is_not_a_trip`, `test_reset_requires_explicit_command_after_restart`, `test_reset_and_arm_are_two_steps`.
- **W1E T10** `routes/safety.py`: `POST /safety/kill-switch` (trip, reset), `POST /safety/live-orders` (arm, disarm), `GET /safety`. Test per command. W1A merges before W1E (already the order).
- **W1E T11** route half of issue 9: the HTTP gates at `routes/orders.py:150-160` and `_helpers.py:98,117` call `orders_allowed()` and fail closed. `test_route_denies_when_engine_denies`.
- **W4E** renders a halt control from `GET /safety` (replaces Node's `global_halted`).

## R6. When live trading is allowed (decision D7)

| After | Live strategy orders (core) | Live orders through the Node desk |
|---|---|---|
| L0, waves 0–2b | At a tagged wave boundary, after the gate and the owner's out-of-sandbox run | Yes, after wave 1's gate |
| 3a, 3b | **No** — feed and wiring are being replaced | **No** — paper only |
| 3c gate passed | Yes, at the tag | No — paper only |
| 4a, 4b | Yes, at a tag | No — paper only |
| 4c gate passed | Yes | Desk is Python now: yes |

Between 3a and 4c the Node desk still needs quotes, bars and depth. **W3B T10 mounts the gateway's `/v1/*` paths in the core as a compatibility router** (same payloads), and the Node backend's gateway base URL is pointed at the core (INT, one setting). The gateway process stops at 3a; one broker session exists (C10 holds). The compatibility router is deleted in 4c.

## R7. Where `build_pipeline` lives

Part 1 said `application`. The review is right that this fails today's contracts: `application` forbids `tradex_analytics`, `tradex_market_data`, `tradex_config` (`pyproject.toml:409-417`), and `replay` forbids `tradex_application` (`:277-282`).

Decision: `build_pipeline` lives in `application/src/tradex_application/pipeline.py` with **two contract edits by INT at the start of wave 3b**, both checked by `lint-imports` before W3A begins:

1. `application` may import `tradex_strategy` and `tradex_analytics` (it composes the engines). It still may not import `market_data`, `brokers`, `config`, `runtime`, `interfaces`: those arrive as ports and plain values.
2. `replay` may import `tradex_application` (the backtest and replay drivers call the pipeline).

If either edit creates a cycle, the fallback is a new leaf package `tradex_pipeline` with the same rules. W4B's desk receives `MarketView`, indicator values and `RiskLimits` as arguments. W3F's `run_sharded` lives in `replay`. The guard in W3A T5 names `application/.../pipeline.py`.

**Live-only parts are explicit inputs, not common-denominator omissions.** `build_pipeline` takes a `Guards` value: idempotency guard, durable fill dedup, risk baseline store, feed-readiness port, durable-event requirement, fail-closed cash. Backtest passes in-memory versions; live passes the durable ones; none may be `None`. Error policy is one parameter: `on_handler_error = "abort"` (backtest, replay) or `"count_and_continue"` (paper, live), set by the composition root.

## R8. Gate tests added

| Wave | Test |
|---|---|
| 2b | `test_every_configured_limit_reaches_risk_manager` (INT wires `startup.py:1192`, `routes/chart.py:259` at the merge) |
| 3a | `test_live_and_paper_boot_bind_readiness_with_require_feed` (the gate at `engine.py:706` is skipped silently when the supervisor is `None`, `engine.py:698`); `test_ready_only_after_recovery`; `test_halted_feed_stays_halted`; the survivor hub publishes to the bus, feeds the tape and the integrity tracker (the gateway hub has none of these today) |
| 3b | `test_live_pipeline_has_every_guard` (enumerates `Guards`); `test_startup_reconciliation_runs_before_entry`; `test_oms_recovery_runs_on_boot`; four batch aggregators agree on one tape |
| 3c | `test_replay_does_not_block_live_orders` (moved here from 3b); `test_cancel_and_reduce_legal_in_every_day_state` (R13) |
| 4a | `test_loopback_assert_in_every_mode` passes before any auth dependency is removed |

## R9. Gates rewritten

- **2b.** Was "every indicator". Now: every indicator used by a registered strategy, a `StrategySpec` condition or the chart's default set has an incremental form equal to its golden; the rest stay batch behind the same protocol through a bounded-window adapter. The four hard ones (williams-fractals, ichimoku, seasonality and one other, `verify/exec-strategy-analytics.md`) are adapter-only. Indicator values stay `float`; the `Decimal` rule is for money and prices.
- **4a.** Fixtures are those captured at the end of wave 1 (C11). Fee parity is against the existing `fees.py` schedule; results carry `fee_schedule: unverified` until T13's evidence arrives. Waves 4a–4c do **not** wait on T13.
- **Wave 1.** Issue 6 (circuit mapping) is confirmed or refuted by W0V first. If it is not a defect, it is dropped and the gate does not count it.
- **2a.** "No caller changed" → "old names kept as aliases; the suite is green".

## R10. Correctness issues that lacked a task or test

| Issue | Task | Test |
|---|---|---|
| 1 two fee models | W1C T5 | `plan uses one fee model` |
| 5 open trade demoted on reload | W1C T4 | `active trade survives hydration` |
| 9 route half | W1E T11 (R5) | `test_route_denies_when_engine_denies` |
| 11 Python copy | **W1E T12**: `routes/lake_simulator.py:752,755` replaces a bad symbol with `RELIANCE.NS` and a bad strategy with `sma_crossover` → 400 | `test_simulator_rejects_unknown_symbol_and_strategy` |
| 12 defaults shown as data | W1C T5 | `missing volatility and regime are null` |
| 14 fallback broker keeps primary's limits | **W1B T9**: `SyncService` takes the limits of the broker actually used (`BaseBroker.limits`; W1D merges first) | `test_fallback_broker_uses_its_own_limits` |
| — 17 lake-route failures returned as HTTP 200 | **W1E T13** | one test per failure class |
| — one order, two status strings (`routes/orders.py:177,195` vs `:308,343`) | **W1E T14** | `test_order_status_is_one_vocabulary` |

Design requirements with no task, now assigned: `Fill.fees: Money` and dropping `Quote.metadata` (W2A T1); guard "one fee function" and guard "no wall clock in domain, strategy, execution" (INT, wave 2a); property tests for aggregator tick-split, cash conservation, idempotent re-apply and bracket geometry (W3B T5, W1A, W1A, W2C); `test_broker_timeout_keeps_record_and_trips` (W1A T3); day-state and job-status queries and a replay stop command (W3D); structured logs with correlation id and removal of `print` (W5A).

## R11. Deterministic hashes before wave 2a

Events default their timestamp to wall clock (`events.py:42`; also `execution.py:287`, `market.py:137`, `market_builder.py:109`). Until W2A removes those defaults (**W2A T12**), the W0 harness passes every timestamp from its clock and its digest fails loudly if an event carries a time later than the simulated day. After 2a the defaults are gone and construction without a timestamp is a type error.

## R13. Day machine cannot block exits

Cancels and risk-reducing orders are legal in every `DayState`. Only risk-increasing entries need `OPEN`. A restart with an open position and a failed reconcile holds in `PRE_OPEN` with exits and cancels allowed. Test in R8.

## Numbering and names fixed

- W2A: T7 = delete unread `StrategyContext` fields (from W2C T6); T11 = declare later-wave events; T12 = remove wall-clock defaults.
- W4D T4 is the one model port (decided D5). The tool lists in master plan §5 W4D T2 and §0.5 W4D T5 are one list: ports from Node first, new plan tools second.
- Contract suite path: `tests/contracts/` (manifest), not `brokers/tests/contract/`.
- The moved order gate class is `FeedReadiness` (`market_data/feed/readiness.py`); the gateway's is `RebalanceActor`. `Session.order_gate` keeps its name.
- `routes/chart.py:259` is the `RiskManager()` call; the engine is built at `:269`.
- Auth-only tests: 16 (not 11).

## Before wave 0: one brief per workstream

The plan is now three layers (master plan, Part 1, Part 2) plus 12 verify files and the review. No implementer should have to merge them. Before wave 0, each workstream gets one consolidated brief, `ws/<WS>.md`, generated from those sources: its files (from the manifest), what it consumes and produces, every task with its test, the shims it must leave, and the review section A/B findings in its area with a disposition for each. Briefs are generated in parallel, one agent per workstream, and reviewed against `review.md` sections B and C. The master plan then stays as the map; the briefs are what agents execute.

## Owner decisions on scope (review item 14) — decided 2026-12-11: the owner accepted D7–D11 as recommended

| # | The review says | Decided |
|---|---|---|
| D7 | Decide when live trading is allowed during the refactor | The table in R6: no live orders during 3a–3b; Node desk paper-only from 3a to 4c |
| D8 | Fast screen, shards and cache, modelled fills (W3E/F/G) and the AI tier (§0.5) are new product, not refactor | Keep them in the grand plan but move them out of wave 3c into **wave 6**, after the refactor is green. `PlanSpec` (W2A T6) and the stage chain (W3A T11) stay where they are, because the pipeline is cheaper to shape once. W0 T5's baseline decides how much of W3F is needed |
| D9 | Moving 571 test files (W5C) is churn with known breakage and no trading benefit | Drop W5C. Tests stay where they are; only tests of deleted modules are removed |
| D10 | Auth already fails open with no key; deleting it costs effort for nothing | Leave core auth code in place, unconfigured. Gateway auth goes with the gateway shell. Loopback assert still required |
| D11 | Fixing Node desk sizing and mappings (W1C T4–T6) and then porting them again | Keep W1C T1–T3, T5's two tests, C8, C9. Drop T4 and T6 fixes in Node; they are done once in the Python port (W4B) |
| — | Envelope versioning "both versions served" | Dropped: UI and backend ship together |
| — | Reviewer would drop all D1 ports | Not changed: the owner decided D1 |

### What D8–D10 change elsewhere

- **D8.** W3E, W3F, W3G and the §0.5 feature tasks (W2C T7, W4D T5–T7, W4E T8) are **wave 6**, with W6A and W6B. Wave 3c is W3C and W3D only. W4A T5 and W4E T7 take a `PlanSpec` but do not wait for wave 6. W0 T5 (baseline timings) stays in wave 0.
- **D9.** W5C is removed. Tests stay under `trading/tests/`; the manifest marks them modify, owned by the workstream whose package they test. Tests of deleted modules are deleted by the workstream that deletes the module, through the integrator when it does not own the test.
- **D10.** `interfaces/auth/` is untouched. W4A does not strip auth dependencies; W4F does not delete the package. `httputil` stays while core auth imports it. Gateway auth still goes with the gateway shell. The loopback assert in every mode is still required (wave 0).
