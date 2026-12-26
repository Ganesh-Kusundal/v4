# Backend architecture, correctness and Backtesting Lab review

Date: 2026-12-17. Status: review and design level refactor plan. No production code was changed for this review.

## 1. Scope and evidence

Reviewed against the approved lab design (`docs/superpowers/specs/2026-12-16-backtesting-lab-design.md`, including amendments 1 to 8) and its implementation plan (`docs/superpowers/plans/2026-12-16-backtesting-lab.md`).

Read and inspected:

- Canonical pipeline and composition: `application/src/tradex_application/pipeline.py`, `runtime/src/tradex_runtime/startup.py`, `runtime/src/tradex_runtime/replay_controller.py`.
- Execution core: `execution/src/tradex_execution/engine.py`, `fill_sources.py`, `risk.py`, `sqlite_event_store.py`.
- Drivers and result shape: `replay/src/tradex_replay/drivers.py`, `backtest.py`.
- Lab backend: `interfaces/src/tradex_interfaces/routes/research.py`, `chart.py`, `lake_simulator.py`, `lake_query.py`, `interfaces/src/tradex_interfaces/contracts.py`.
- Strategy and analytics: `strategy/src/tradex_strategy/core/square_off.py`, `sizing.py`, `brackets.py`, `analytics/src/tradex_analytics/_round_trips.py`, `trade_metrics.py`, `reports.py`.
- Frontend infrastructure: `vibe-trading/frontend/pages/BacktestingLab.tsx`, `RunDetail.tsx`, `lib/api.ts`, `lib/formatters.ts`, `lib/stream.ts`, `components/charts/{CandlestickChart,EquityChart,RiskDrawdownPanel,TopDrawdownsPanel}.tsx`, `components/chat/MetricsCard.tsx`.
- Guards and tests: `tests/test_thin_routes.py`, `trading/tests/parity/test_mode_clock_and_timestamps.py`, `interfaces/tests/test_research_lab_run.py`, `strategy/tests/test_square_off.py`, `analytics/tests/test_backtest_report.py`, `execution/tests/test_risk_budget_and_marks.py`.

Commands run in this review:

- `.venv/bin/python -m pytest tests/test_thin_routes.py tests/test_import_boundaries.py interfaces/tests/test_research_lab_run.py strategy/tests/test_square_off.py analytics/tests/test_backtest_report.py -q -p no:cacheprovider` gave 66 passed.
- `.venv/bin/python -m pytest trading/tests/parity/test_mode_clock_and_timestamps.py execution/tests/test_risk_budget_and_marks.py -q -p no:cacheprovider` gave 35 passed.
- `cd vibe-trading && npx vitest run frontend/pages/__tests__/BacktestingLab.test.tsx frontend/lib/__tests__/formatters.test.ts frontend/lib/__tests__/api.test.ts` gave 41 passed. Those tests cover the old minimal page only; Tasks 3 to 6 have not been started, so no test exists yet for the new lab UI.
- Full `interfaces/tests`, `analytics/tests`, `strategy/tests` and the whole frontend suite were not run in this review. Do not read the targeted runs as a full green baseline.

The working tree contains unrelated uncommitted work (broker, interfaces, market data, and several frontend files including `lib/api.ts` and `CandlestickChart.tsx`). It was left untouched. This review adds only this document.

## 2. Verdict

The direction is sound and the first two plan tasks landed good foundations: square off is a small pure wrapper, report math lives in `tradex_analytics`, and the canonical pipeline is the one construction site for backtests, replay, paper and live. The event journal is appended under a per-order lock before the outcome is published, and the deferred publish runs outside the lock. Execution risk caps were rechecked and are correct: `RiskManager.check` applies the account caps and the strategy caps as two sets and denies if either fails, so `_active_budget` returning only the strategy tuple does not weaken enforcement.

The work is not yet trustworthy as a lab product, for three separate reasons:

1. The lab backend has correctness defects that current tests do not cover, most visibly the warmup day being included in the run window and in every reported figure.
2. Most of the lab user surface (plan Tasks 3 to 6) does not exist yet. The page still hardcodes three strategies, forces daily bars, prints six raw `toFixed(4)` values, has no tabs, and its replay buttons reveal nothing.
3. The research route is still an orchestrator plus an in memory run store. It duplicates wiring from the chart and lake routes, imports another route's private helpers, and drops the run's strategy parameters from its own identity hash. The event driven target is implemented in the pipeline core but not yet extended to the research run boundary.

## 3. Backtesting Lab: design versus implementation

### 3.1 What matches the design now

| Design item | State | Evidence |
|---|---|---|
| Square off default 15:00 IST, trigger one interval earlier, reduce only exit, one exit per instrument per day | Implemented | `strategy/src/tradex_strategy/core/square_off.py`, `strategy/tests/test_square_off.py` |
| `square_off_time` travels inside `strategy.params`, no contract change | Implemented | `research.py::_validate_submit` pops and validates it; `contracts.py` unchanged |
| Bad square off value is 422, square off on daily is 422 | Implemented and tested | `interfaces/tests/test_research_lab_run.py` |
| Standard metric keys, null for undefined trade stats | Mostly implemented | `chart.py::_report_extras`, `trade_metrics.trade_summary`, `_round_trips.py` |
| `round_trips` and `benchmark_curve` added to the run result | Implemented | `chart.py::_report_extras`, tested for equal time axes and for stop, target, signal and square off reasons |
| Per trade P&L is gross and labelled gross | Implemented | Responses carry `gross_pnl`; strategy fill rows have zero costs; `win_rate`, `profit_factor`, `expectancy` use the gross rows |
| Reuse `/api/analytics/strategies` instead of a new endpoint | Endpoint already existed | `chart.py::_list_strategies_impl` returns backtestable ids with param name, type and default |
| Reuse existing frontend modules (amendment 8, plan amendment) | Confirmed as the plan | `lib/api.ts`, `formatters.ts`, `MetricsCard`, chart components and `RunDetail` TradesTab are the intended pieces |
| Replay must never trade | Guard exists but is narrow | `TestReplayNeverTrades` scans imports of two modules only (see F9) |
| Old payload keys kept for chart, lake simulator and existing UI | Implemented and tested | `test_report_keys_leave_the_old_payload_untouched` |

### 3.2 What does not match or is not built yet

- Plan Tasks 3, 4, 5 and 6 are unstarted. `lib/backtestStyles.ts`, `components/backtest/SetupBar.tsx`, `ReplayPanel.tsx`, `components/run/TradesTab.tsx` do not exist. `RunData` has no `round_trips` or `benchmark_curve`; `toRunData` drops both. `formatMetricVal` returns `v.toFixed(4)` for unknown keys and does not accept `null`; there are no labels or groups for new keys. `CandlestickChart` has no `levels`, no `serverIndicatorsOnly`, no in place append path, and its props are unchanged from earlier work. `lib/api.ts` has no strategy list or indicator compute client calls and no round trip types. The old page still sends interval `"D"`, `window_days: 252`, and strategy params `{}`.
- `cagr` is computed for every interval, including intraday. Design section 3 says daily styles only. The backend has no notion of style; `interval` is the only signal, so the route or report helper needs a rule (daily timeframe only, or explicit request flag).
- The research result lacks the per bar drawdown series that `EquityChart` consumes. `equity_curve` points are `{time, value}`, while `EquityPoint` is `{time, equity, drawdown}` and `EquityChart` multiplies `drawdown` by 100 to plot it. `toRunData` maps missing drawdown to `""`, which `Number("")` turns into zero, so the drawdown band would be flat at zero. `RiskDrawdownPanel` consumes `risk_xray` episodes, which the research result does not include. Since no metric may be computed in the browser, the backend must add the drawdown curve and the episodes (or the page must use a different server supplied shape), and the plan's Task 3 and Task 5 need to say which.
- `EquityChart` takes a single series; design and plan allow adding a second series for buy and hold. That work is still pending.
- The design says the Trades tab header notes "P&L is before fees" and that clicking a row opens that day in Replay. Existing `TradesTab` renders fill style `runTrades(run)` (entry/exit columns are empty in this flow) and has no row click. Moving it "unchanged in behaviour" will not show the round trip table the design asks for; Task 5 has to adapt its data source and optional `onOpenDay` prop, not only move the file.
- The status line needs run id, status, data source, bars used and fill model. The research result carries `source` but no bars count. `toRunData` currently keeps neither `source` nor a bar count. Add them to the payload (additive) or show what exists. If "bars used" is a requirement, it is currently missing in the backend result.

## 4. Correctness findings

Ordered by impact. None of these were introduced by this review; they describe the current tree.

### F1. The warmup day is part of the run, its trades and its metrics (high)

`research.py::_execute_backtested` loads candles from `start - timedelta(days=1)` to `end` and hands all of them to `engine.run(strategy, candles)`. Nothing trims the result back to `[start, end)`. The chart backtest route (`chart.py::_run_backtest_impl`) does the same.

Effects:

- A run requested for day X includes day X-1. Trades, fills, `num_trades`, fees, equity curve, benchmark curve and round trips can all contain activity from before the requested window.
- `_report_extras` computes `days` for CAGR from `candles[0]` to `candles[-1]`, so the span is inflated by the warmup day. At the 30 day boundary this can turn a `null` CAGR into a number.
- `open_at_day_end` receives every candle timestamp, including the warmup day, so a position still open at the close of the warmup day is counted even though it lies outside the requested window.
- `toRunData` and any UI date picker that derives trading days from the run's bars will offer a day before the chosen from date.

Existing tests miss this because their scratch lake starts on the same day as the requested `from`, so the extra day has no bars.

Fix shape: load warmup, compute indicators over it, but mark the first in window timestamp and only count fills, marks, and days from that point. Keep indicator warmup explicit as a parameter of the run service. Add a test where the lake has bars on day X-1 and the run for day X must contain no fill before day X's first bar and a benchmark/CAGR span measured from the requested window.

### F2. `spec_hash` ignores strategy parameters and square off (medium)

`research.py::_domain_plan` builds `StrategySpec(id=body.strategy.id)` and drops `body.strategy.params`. `StrategySpec` has no params field and neither does `PlanSpec`. `spec_hash()` hashes `to_dict(self)`, so two runs with different lookbacks, or one with `square_off_time` and one without, get the same hash. Also, execution reads the request body directly and never uses the `plan` object for anything except the hash, so the recorded identity is not the thing that ran.

Fix shape: make the run identity cover the effective execution spec (strategy id, params after removing or normalising `square_off_time`, interval, window, capital, sizing, risk, fill model) and derive execution from that same object. Until a domain home exists for strategy params, a canonical request dict built once in a run service and hashed there is safer than `PlanSpec.spec_hash` over a partial object.

### F3. Square off one shot state can strand a position (medium)

`SquareOff.on_bar` adds `(instrument_id, day)` to `_exited` before the exit order is sized, submitted or filled. Consequences:

- If the exit is rejected (for example a risk deny, a day state deny, or an unfilled order because the data ends at the trigger bar), no retry is emitted that day. The position stays open.
- The missing trigger bar case (half day, data gap) is only surfaced as a count in `open_at_day_end`. The design review focus says the position must not silently ride overnight unreported. Today it is reported only if the caller reads that metric; the metric is not in the old payload and the page has no place for it yet.
- `open_at_day_end` counts any last bar with a non zero position, including the warmup day (see F1).
- A bracket strategy whose protective stop or target triggers on the same bar as square off needs an explicit test. `HeldClampSizer` refuses a late `reduce_only` signal when the position is already flat and clamps a smaller exit to the held size, and `on_fill` removes bracket lots when the position goes flat. That is promising, but the current bracket test data does not exercise a protective fill on or after the trigger bar. Add a test where the day's final bar pierces stop or target at the trigger bar and assert no extra fill, no flip and zero `open_at_day_end`.
- `_exited` is never pruned; for long multi year intraday runs it grows one entry per instrument per day. Minor, but easy to clear by day change.

Fix shape: track the day state per instrument, allow a re emission when the previous exit attempt is known rejected or unfilled (or simply do not mark until a fill confirms the position closed), and surface an explicit `square_off_failed` or `open_at_day_end` reason per day.

### F4. Report wiring is fragile and silently assumes one instrument (medium)

In `chart.py::_report_extras`:

- `closes = [.. candles[len(candles) - len(equity_points):]]`. If `len(equity_points) > len(candles)`, the start index goes negative and the slice returns a wrong tail or empty list. `zip(..., strict=True)` then raises and turns an otherwise completed run into a failed one with `run_failed`. Guard the length mismatch explicitly and fall back to no benchmark or a logged error.
- `exit_reasons_by_time` keys on timestamp only and tracks one aggregate position across the whole fill stream (its own shortcut comment says so). With one symbol this works. Any multi symbol run, or the shared payload used by lake simulator paths with multiple symbols, can attribute one instrument's reason to another trip that closes at the same time.
- `exit_reasons_by_time` prefers `exit_kind` over `reason`; tests cover stop, target, signal exit and square off. Worth a test for a partial exit followed by a final exit at different times, since the dict has only the first reducing fill per timestamp.
- `net_profit` compares last equity value to `capital`; if `initial_capital` is omitted, `capital` comes from the seed. That is consistent with the test, but the page should always send a stated capital so the figure cannot shift with engine defaults.
- `exposure` in the report comes from `result.exposure`, while `compute_statistics` defines another exposure (sum of holding periods divided by span from first entry to last exit). Pick one definition and document it, so two code paths do not report different numbers for the same word.

Fix shape: move `_report_extras` computation into `tradex_analytics` as a pure function over fills, candles, equity curve and run metadata, key exit reasons by instrument plus time (or by order id), and have routes only serialise. That also fixes the thin route violation.

### F5. Research run store and execution lifecycle are process local (medium)

`create_research_router` owns `runs: dict[str, dict]` guarded by a lock:

- All runs vanish on restart. A page polling a run after a reload gets 404, and results cannot be audited or reproduced.
- The dict never evicts. `list_runs` caps the listing at 100, but memory grows with every run forever.
- Every submit spawns an unbounded `asyncio.to_thread` job through an unreferenced task. There is no concurrency cap, queue, timeout or cancellation, and a task that is not kept referenced can be collected while still pending in some event loop situations.
- Runs are shared across all clients with no owner or session scope.
- Execution uses `BacktestEngine` with its default in memory event store, so the canonical journal is discarded for every lab run. The `run_backtest` reuse path via manifest and store is not used either.

Fix shape: a small `ResearchRunService` in `tradex_application` (or `tradex_runtime`) that owns submission, admission control, durable run records and event journal paths, and cancellation. The route becomes a thin adapter. If the product only needs recent runs in memory for now, cap the store, retain task references, add cancellation and fail explicitly on 404 after restart; still move the logic out of the route.

### F6. Route orchestration and duplicated economics paths (medium)

- `research.py` imports six private helpers from `chart.py` (`_STRATEGY_FACTORIES`, `_backtest_candles`, `_backtest_driver_payload`, `_backtest_engine`, `_build_strategy`, `_window`). It owns strategy construction, square off wrapping, engine construction, run execution and payload shaping.
- `lake_simulator.py` and `lake_query.py` also call the chart route's private backtest helpers, so there are several ad hoc entry points into the same economics.
- `tests/test_thin_routes.py` has `research.py: {"route:chart"}` and `lake_simulator.py` / `lake_query.py` entries in `KNOWN`. The allowlist is documented as "only shrinks", but nothing requires shrinking with the feature that added an entry. `research.py` passed the guard because the violation was already allowlisted.

Fix shape: define one `BacktestRunService` (or use case) in `tradex_application` that takes a request, resolves candles, builds the strategy and optional wrapper, runs the engine through the canonical pipeline, and asks `tradex_analytics` for the result shape. Have all routes, including chart backtest, research and lake simulator, call that service. Keep pure domain and analytics functions underneath. Then remove the `KNOWN` entries for those files and tighten the test so new entries fail review.

### F7. Replay never trades guard is narrower than the rule (low to medium)

`trading/tests/parity/test_mode_clock_and_timestamps.py::TestReplayNeverTrades` inspects imports of `runtime.replay_controller` and `replay.synthetic_ticks` only. The actual replay handlers and wiring live in `interfaces/src/tradex_interfaces/routes/stream.py` and related stream modules, and the future ReplayPanel will be TypeScript. A replay path could import an order helper indirectly through a route module and still pass this test. It also does not enforce that replay emits no `OrderFilled` or fill marker.

Fix shape: keep the import check for replay modules, and add a behavioural test over the stream replay endpoints asserting no order submission port is called and no order or fill event enters the journal during replay start, seek, step and stop. Add a dependency rule that replay modules may not import `tradex_execution`, `tradex_strategy` or broker packages transitively where practical.

### F8. Frontend plan gaps that hide backend shape problems (high for the product goal)

Details in section 3.2. The two most important are that `EquityChart` needs a backend supplied drawdown series and benchmark series, and that the existing `TradesTab` does not read round trips. Both need backend payload additions before Task 5 can reuse the modules as required by amendment 8. Because Tasks 3 to 6 are unstarted and their tests do not exist, the old frontend tests passing says nothing about the design.

### 4.1 Checked and not a defect

- Risk cap conjunction: `RiskManager.check` builds `cap_sets` from the account caps and appends the strategy caps when they differ, then every limit loop checks every set. The docstring of `_active_budget` says it returns the strategy caps "or the global caps", which is accurate for that helper alone, but enforcement in `check` is the conjunction. The name and comment are slightly confusing; no safety bug.
- Bracket lot cleanup after a reducing fill: `fill_sources.on_fill` shrinks or removes active bracket lots for a plain reducing fill and clears them when the position reaches zero. Still add the trigger bar test from F3.
- Journal before publish: `_durable_append_locked` appends under the order lock and defers publish to `_drain_deferred` after the lock is released. Checked in `engine.py`.
- Reduced `reduce_only` exit: `HeldClampSizer` clamps a reduce only exit to held size and refuses it when the position is already flat. Still add the bracket trigger bar test from F3.
- Old payload keys: preserved for the chart and lake callers, tested.

## 5. Architecture assessment against the event driven target

### 5.1 What holds

- One pipeline construction site: `application/src/tradex_application/pipeline.py::build_pipeline` builds bus, cache, risk, engine, accountant, sizer, indicator runtime, strategies, scan and mark to market for every mode. Drivers and routes pass adapters instead of building engines themselves.
- Commands and events are separated in the execution engine: `OrderRequest` comes in through the risk, idempotency, journal and fill source path; `OrderPlaced`, `OrderFilled`, `OrderRejected` and errors go onto the reactive bus.
- Durable journal safety: journal is mandatory in `build_pipeline`, order commits append before cache write and publish, failed live appends fail closed, and the safety state rebuilds from the journal.
- Pure core math: `square_off`, `sizing`, `decision_pipeline`, `brackets` and the report helpers in `tradex_analytics` are independent of I/O and mostly well tested.
- The reactive bus delivers synchronously and sequentially, and lanes only partition subscription dispatch.

### 5.2 Where it falls short of the target contracts

1. Research runs bypass the durable journal and manifest path. `BacktestEngine` defaults to `InMemoryEventStore`, and `_execute_backtested` does not supply a store or manifest. The canonical pipeline exists but its audit trail is thrown away at the lab boundary. This is the biggest architectural gap relative to C01 to C12's "journal as source of truth" and reproducibility goals.
2. The run boundary has no application service. Planning, validation, strategy construction, square off wrapping, execution, result shaping and run storage are spread across route modules. The pipeline is the single execution path; the layer above it is not.
3. Mode differences are partly encoded as accepted exceptions rather than composed behavior: `Pipeline.step` and `_on_candle_push` run pre strategy steps (corporate actions, protective flush, resting order advance) in different orders. The parity test holds boot to turning all of them off, which is safe today, but the difference remains a future trap when one is enabled. Prefer moving the shared pre step sequence into a single helper called by both paths, with the only difference being push vs pull delivery.
4. Order intake gates and preview risk checks live inside the execution engine. Some of that is deliberate (the engine is the last line of defense), but the tests read engine internals (`_risk_manager`, `_last_deny_reason`) and routes rely on private attributes to map failures to HTTP codes. Expose a small read model for denial reason counts instead.
5. Route thinness is enforced with a shrinking allowlist that is not actually shrinking: `research.py`, `lake_simulator.py`, `lake_query.py`, `chart.py` and `market_overview.py` remain listed. The guard needs a companion rule or review gate that forbids adding entries and requires removing them with the service extraction.
6. Run record shape is split between `ResearchRunResponse.result` (untyped dict) and `RunData` in the frontend. New keys must be added by hand on both sides. The contract is intentionally untyped to avoid a schema regeneration in this change, which is acceptable for the lab now, but a typed result schema with additive optional fields would prevent payload drift, for example the missing drawdown series and missing bar count found here.

## 6. Prioritized design level refactoring plan

Each item names the outcome, the seam, the tests that prove it and the main risk. Do the P0 items before or alongside the remaining plan Tasks 3 to 6, because the UI would otherwise render wrong windows and missing drawdown.

### P0. Correctness before surface

| ID | Change | Seam | Acceptance tests | Risk |
|---|---|---|---|---|
| P0.1 | Exclude warmup from results. Load warmup candles for indicator state, then only emit fills, marks, benchmark, round trips and day counts from the requested window onward. Apply to research and chart backtests via one run service. | `BacktestRunService` in `tradex_application`; analytics takes an explicit `window_start` | Lake with prior day bars: no fill before requested first bar; benchmark and equity start at requested window; CAGR uses requested span; `open_at_day_end` ignores warmup; date picker offers only in window days | Indicator values at the first requested bar could change if warmup slicing is done at the wrong boundary; pin with a golden indicator test |
| P0.2 | Make the run identity cover what ran. Build one canonical effective spec (strategy id and params including or excluding square off time, interval, window, capital, sizing, risk, fill model), hash it, and execute from it. | `BacktestRunService` plus domain level request object | Two runs differing only in `square_off_time` or a lookback get different `spec_hash`; the stored spec reproduces the result | Touches run identity; keep existing `spec_hash` field and response shape |
| P0.3 | Move report computation out of `chart.py` into `tradex_analytics` as one pure function over fills, candles, equity curve, capital and metadata. Fix the length guard, gate CAGR by interval (daily only), define exposure once, and key exit reasons by instrument and time. | `tradex_analytics.reports` (or new `backtest_report` module) | Hand computed fixture still passes; mismatched curve length does not raise; two symbol fills at one timestamp keep distinct reasons; intraday run has `cagr` null | Chart and lake routes must switch to the same function; keep old keys identical |
| P0.4 | Harden square off state. Do not mark the day exited before a fill confirms flat; retry on later bars when the previous attempt failed or stayed unfilled; prune per day; surface an explicit day end open reason. Add the bracket trigger bar test and the missing trigger bar test. | `strategy/core/square_off.py` and a small strategy context hook or fill feedback; alternatively move flattening into a pipeline level end of day guard | Rejected exit retried; gap or half day with no trigger bar reported clearly in result and status; bracket stop or target hitting on the trigger bar produces no extra fill or flip; no state growth | Feedback from engine fills to a strategy wrapper reopens the "strategy sees execution" question; a pipeline level square off rule keyed by instrument and day may be the cleaner design |
| P0.5 | Add the missing result fields the existing UI needs: per point drawdown for the benchmark and strategy curves, drawdown episodes for `RiskDrawdownPanel` (or a declared substitute), bars used, data source, and an explicit `square_off_applied` flag. All additive. | Result mapping in the report module | Contracts tests assert the keys; `toRunData` can fill `EquityPoint` without computing a number; risk panel renders from server data | Do not break `BacktestResponse` which forbids extra keys; add to research result only, as with `report=True` today |

### P1. Run boundary and lab completion

| ID | Change | Seam | Acceptance tests | Risk |
|---|---|---|---|---|
| P1.1 | Introduce `ResearchRunService`. Route only validates the HTTP shape and delegates. The service owns effective spec, validation, admission control, execution through the canonical pipeline, report shaping, run record and cancellation. | `tradex_application` service with injected clock, lake reader, engine factory and run store | Route thinness test passes with the `research.py: route:chart` allowlist entry removed; concurrent submits bounded by a semaphore; cancel stops a queued run; failed run records the error once | Do not break `POST /api/research/runs` 202 and polling shapes |
| P1.2 | Make the run store explicit and bounded. Choose one: durable SQLite run table with journal paths, or a bounded in memory store with retention and explicit restart loss. Keep task references, add timeout and cancellation, and expose the journal stream path for audit. | `RunStore` port with in memory and SQLite adapters | Restart test for durable adapter; eviction test for bound; no unbounded thread growth under 100 submits; journal has order events for a run | Durable adapter adds schema and file lifecycle work; keep it behind a port so routes and UI are unaffected |
| P1.3 | Complete lab Tasks 3 to 6 in the repo's order, folding in P0.5 and the TradesTab data change. Keep shared files edited in place, never staged, and keep other session hunks intact. | Existing frontend modules per plan amendment | New tests from the plan: formatters, `toRunData`, styles, chart helpers, page flow, replay panel; old formatter and RunDetail tests stay green; lint clean | Shared files carry uncommitted work; review diffs by hunk. `EquityChart` second series and drawdown source must exist before Task 5 |
| P1.4 | Tighten replay never trades. Add behavioural guard over stream replay endpoints that no order port is called and no order or fill event is journalled during replay; extend import rule to all replay route modules. | `trading/tests/parity` plus an interface level test with fake execution port | Starting, seeking and stepping a replay leaves order and fill counts unchanged | Need a test double that would fail loudly if called |

### P2. Architecture convergence

| ID | Change | Seam | Acceptance tests | Risk |
|---|---|---|---|---|
| P2.1 | Collapse chart, research and lake backtest entry points onto `BacktestRunService`. Delete private helper imports from `lake_simulator.py`, `lake_query.py` and `research.py`. | Service plus thin routes | `tests/test_thin_routes.py` entries for those three files removed; per route contract tests unchanged | Lake simulator multi symbol path needs an explicit multi symbol identity story (ties into P0.3) |
| P2.2 | Unify pre step ordering between `Pipeline.step` and `_on_candle_push`. Extract the clock, corporate action, resting order advance and protection sequence into one helper with a documented order; keep only delivery style different. Remove the ordering exception test and replace it with an equivalence test on a shared fixture. | `Pipeline` helper plus replay parity suite | Same fill sequence and PnL for equivalent candle streams in push and step modes with features enabled | Behaviour change if any caller already depends on the current order; boot has these off today, so land with feature flags default off and an equivalence test first |
| P2.3 | Replace private risk reads with a small denial metrics snapshot on the engine or risk manager and use it in routes and health surfaces. | `RiskManager` public read model | Route tests stop reaching into `_risk_manager` and `_last_deny_reason` | Low |
| P2.4 | Add a typed, additive research result model (or schema export) covering the metrics dict, round trips, curves and source metadata, so frontend and backend cannot drift on keys. Regenerate contract artifacts in the same change as the model. | `interfaces/contracts.py` and generated schema | Contract test round trips the result; frontend client compiles against generated type | Schema generation touch can conflict with the other session's uncommitted contract file; sequence after that work settles, or keep the result model internal and hand maintain a single shared constant until then |
| P2.5 | Make the thin route allowlist monotonic in practice: fail when a new file is listed, and add an explicit expiry note per remaining entry tied to a task. | `tests/test_thin_routes.py` | Adding a new violation fails; a fixed violation left in the list fails as today | None |

### Suggested sequence

1. P0.1 to P0.5, with the tests first for the warmup window, spec hash, report guard and square off retry.
2. P1.1 and P1.2 together, because moving the route logic and making the store explicit are easier in one service boundary.
3. P1.3 in parallel with or right after P0.5, so the UI is built against the corrected payload.
4. P1.4 as part of the replay tab work.
5. P2.1, P2.2, P2.3 after the lab ships.
6. P2.4 and P2.5 once uncommitted contract work is settled.

## 7. Open decisions for you

1. Square off ownership: keep it as a strategy wrapper that needs fill or rejection feedback, or move the flatten rule into the pipeline as an end of session guard? The second is easier to make reliable for rejected exits and half days and applies to every strategy without wrapping, but it changes where a trading rule lives.
2. Run storage: durable SQLite run records now, or a bounded in memory store with explicit loss on restart? The design says results read back from a server run record; it does not yet say the record must survive a restart.
3. Intraday CAGR: set it to `null` for intraday intervals as the design says, or show an annualised figure for every interval? The current code shows one for intraday.
4. Exposure definition: use position result exposure or trade holding span? Pick one and put it in the metric label or help text.
5. Drawdown panel: add server drawdown episodes to the research result, or let the lab's Equity tab use a simpler equity plus drawdown plot fed by a server drawdown curve?
