# Full app correction plan

Date: 2026-12-17. Status: implementation-ready correction plan; no production code was changed while producing it.

Companion evidence: `docs/superpowers/plans/2026-12-17-backend-architecture-review-and-refactor-plan.md` (findings F1 to F8 and the Backtesting Lab review). This plan folds those findings into the whole application and adds the cross-cutting findings found in the current tree (F9 to F15). Read this document with the Backtesting Lab design amendments (`docs/superpowers/specs/2026-12-16-backtesting-lab-design.md`) and the existing Backtesting Lab implementation plan (`docs/superpowers/plans/2026-12-16-backtesting-lab.md`).

**Goal:** make the app trustworthy before adding more surface: no silent safety-test failures, no warmup leakage or unreproducible runs, one backtest/report path, restart-readable research runs, a complete Backtesting Lab UI, and no fake or plaintext state pretending to be durable.

**Architecture:** keep the existing canonical pipeline, analytics modules, SQLite event journal, `ResearchRunStore`, `WorkspaceStore`, FastAPI routes, and React modules. Add application services at the route boundary and delete duplicate route orchestration. Do not build a second execution path, run store, chart library, or frontend client.

**Tech stack:** Python 3.13, pytest, FastAPI/Pydantic, SQLite, the workspace packages; React, TypeScript, Vite, vitest for `vibe-trading/frontend`.

## 1. Working rules

1. **P0 before product polish.** A broken cash-fill contract, window leak, or unreproducible run is fixed before Tasks 3 to 6 of the lab UI are finished.
2. **Test first, one root at a time.** Add or rewrite the failing test, run it, implement the smallest change, rerun it and the directly affected suite, then commit.
3. **Run from the main checkout.** The shared `.venv` is editable and points at this checkout, so a worktree mutation is not exercised by a test run. Reproduce mutations in place; do not use a worktree as proof.
4. **Preserve unrelated work.** The tree currently has modified broker, market-data, interface, schema, and frontend files and untracked plans/artifacts. Stage files by name; never use `git add -A`. Edit shared dirty files in place and leave another owner's hunks untouched. In particular, `vibe-trading/frontend/lib/api.ts`, `components/charts/CandlestickChart.tsx`, `interfaces/contracts/schema.json`, and `shared/generated/api.ts` carry other work: sequence schema-dependent tasks after that work settles.
5. **No browser maths.** Metrics, drawdown, round trips, benchmark, bar counts and replay reveal points come from the server or from simple display filtering of server data.
6. **Ponytail:** the smallest complete change; delete misleading code instead of wrapping it; no new store/queue/auth framework; no new parallel client or chart. Everything explicitly skipped is listed in section 6.
7. **Do not claim green without output.** Record the full-suite baseline before the first edit (section 7). The earlier targeted runs (66, 35, 41, and the xfail probe) are not a full baseline.
8. **Commit rhythm.** One task is normally one commit. If a shared dirty file cannot be staged, commit all owned files and record the shared-file diff in the task report instead.

## 2. Verified findings and priority

| ID | Finding | Evidence | Priority |
|---|---|---|---|
| F1 | Warmup day is included in trades, metrics, curves and `open_at_day_end`. | `chart.py::_run_backtest_impl` and `research.py::_execute_backtested` load `start - 1 day` and never trim; tests only have bars on the requested day. | P0 |
| F2 | `spec_hash` ignores strategy params and square-off; execution does not run from the hashed object. | `research.py::_domain_plan` drops `body.strategy.params`; `StrategySpec`/`PlanSpec` have no params. | P0 |
| F3 | `SquareOff` marks a day exited before a fill exists and can strand an open position; trigger-bar bracket case is untested. | `strategy/src/tradex_strategy/core/square_off.py`. | P0 |
| F4 | Report maths lives in `chart.py`; it has a length/zip failure, one aggregate exit-reason map for every instrument, intraday CAGR, and two exposure definitions. | `chart.py::_report_extras`; `analytics/_round_trips.py` aggregate position shortcut. | P0 |
| F5 | Research run records, tasks and results are process-local; no durable run store, journal, manifest, bounded concurrency or cancellation. | `interfaces/routes/research.py::create_research_router` (`runs` dict, `asyncio.create_task`). | P1 |
| F6 | Backtest wiring is split across routes and private helper imports; the thin-route allowlist still includes them. | `research.py`, `lake_simulator.py`, `lake_query.py` import `chart.py`; `tests/test_thin_routes.py::KNOWN`. | P2 |
| F7 | Replay-never-trades guard scans only two modules by import; no behavioural check that replay places nothing or journals no fill. | `trading/tests/parity/test_mode_clock_and_timestamps.py::TestReplayNeverTrades`. | P1 |
| F8 | Lab Tasks 3 to 6 are unstarted; the payload lacks drawdown per point, drawdown episodes, bars used, source, and explicit square-off metadata. Existing modules cannot render the design yet. | Review section 3.2; `toRunData`, `EquityChart`, `RunDetail` `TradesTab`. | P1 |
| F9 | Non-strict xfails hide the cash-safety controls and most of the optimization tests. | `execution/tests/test_cash_ledger_lock_negative_control.py`, `test_seeded_ledger_cash_floor.py`, `test_inbound_fill_cash_atomicity.py`, `replay/tests/test_optimization.py` all have `strict=False`. | P0 |
| F10 | Provider API keys are persisted in plaintext SQLite. | `agent/src/tradex_agent/store.py` `agent_provider_keys`, owner-only `0o600` comment. | P0 |
| F11 | Desk proposals are journal-backed, but `Desk.source` returns `None`; `DeskState` is an in-process value lost on restart. | `interfaces/src/tradex_interfaces/fastapi_app.py` lines around `_desk` and `app.state.desk_state`. | P1 |
| F12 | The settings client fabricates unsupported fields (zeros/empty strings) and the generated contract is dirty. | `vibe-trading/frontend/lib/api.ts::llmSettingsView`; modified `schema.json`/generated client. | P1 |
| F13 | Remaining shortcut debt is real but mostly bounded; only some items leak correctness or memory. | `strategy/core/engine.py` never-pruned signal reasons, `brackets.py` deprecated metadata fallback, `sizing.py` flat 1% headroom, scanner single-timeframe/equalization, duplicate bracket validation. | P2 |
| F14 | Full test baseline is unknown; package suites are large and the current tree is dirty. | Prior review ran only targeted suites. | Gate |
| F15 | Lake trust has an open loose end from the separate sync plan (`SPLPETRO` empty series / possible wrong resolution, Dhan ceiling measurement). | `docs/superpowers/plans/2026-12-13-sync-speed-plan.md`. | Gate / follow-up |

## 3. Phase order

| Phase | Outcome | Tasks |
|---|---|---|
| **P0: make it true** | Cash-fill tests state the real contract; backtests use only the requested window; run identity matches execution; square-off cannot silently strand a position; report maths is one pure analytics function; secrets are not at rest. | 3.1 to 3.6 |
| **P1: make it usable** | Research runs survive restart and journal their orders; Backtesting Lab Tasks 3 to 6 are complete; replay is proven not to trade; desk state/candidates survive reload; client fields are real. | 4.1 to 4.5 |
| **P2: make it stay simple** | Remaining backtest routes use one service; thin-route debt shrinks; step/push pre-step ordering is shared; denial reasons become public; safe deletions and bounded shortcut fixes; typed result model once schema is settled. | 5.1 to 5.5 |
| **Skip/defer** | Explicitly not in this correction. | Section 6 |

## 4. P0 tasks — correctness and safety first

### Task 3.1: Make cash-safety tests assert the current contract, not xfail it

**Files:**
- Modify: `execution/tests/test_cash_ledger_lock_negative_control.py`
- Modify: `execution/tests/test_seeded_ledger_cash_floor.py`
- Modify: `execution/tests/test_inbound_fill_cash_atomicity.py`
- Modify: `replay/tests/test_optimization.py`
- Add: `tests/test_xfail_policy.py` (or extend an existing guardrail test if one already scans markers)
- Read: `execution/src/tradex_execution/engine.py` around the MP-4 inbound adoption branch, `cash_ledger.py`, `reconciliation.py`

**Interfaces / rule:**
- MP-4 is the contract for a venue-confirmed fill: an unaffordable venue fill is adopted, never dropped in subscriber isolation; the engine must still serialize the ledger/append/booking seam, emit `ErrorOccurred`, publish `DriftItem(kind="unaffordable_venue_fill")`, increment the metric, and allow the resulting overdraft.
- Placement-time affordability remains a separate refusal contract. Do not use fill adoption to weaken local submission checks.
- A test marked `strict=False` is not evidence. Do not leave a module-level xfail on files containing both passing and failing controls.

**Steps:**
- [ ] Run the four files with `-rxX` and record every `XPASS`/`XFAIL` in the task log.
- [ ] Remove the module-level xfail from the three execution files. Keep the direct `CashLedger` refusal and locking tests as normal assertions; they still pin the ledger's local proof/debit invariant.
- [ ] Rewrite the engine-level inbound-fill refusal tests as adoption tests: one unaffordable fill is booked, appears once in the journal, yields a negative cash snapshot, emits the flagged error and drift item, and loses no retry protection. Add a duplicate-delivery assertion so dedup still holds.
- [ ] Rewrite the seeded-ledger tests to cover both facts separately: a live seeded session refuses an unaffordable local placement through the normal path, while a venue-confirmed fill for the same account is adopted and flagged. Do not assert "nothing books" for the venue fill.
- [ ] Remove the module-level xfail from `replay/tests/test_optimization.py`; make the old failure-path tests assert `pytest.raises(...)` or the returned failed/skipped result. If a test duplicates a newer optimization test, delete it with a one-line reason in the file, not a marker.
- [ ] Add `test_xfail_policy.py`: discover Python test files under the repo's test roots and fail if any `pytest.mark.xfail` omits `strict=True` or sets `strict=False`. Accepted divergence rows must stay strict, as the existing golden-parity rule requires.
- [ ] Run the four files, the new policy test, and `execution/tests`; inspect any failure as a production bug, not a marker to restore.

**Commit:** `test(execution): pin venue-fill adoption and remove non-strict safety xfails` (split runtime optimization/policy into a second commit if cleaner).

### Task 3.2: One canonical backtest run service; requested window only

**Files:**
- Create: `application/src/tradex_application/backtest_runs.py`
- Add: `application/tests/test_backtest_runs.py`
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` (`_run_backtest_impl`, `_backtest_driver_payload` callers)
- Modify: `interfaces/src/tradex_interfaces/routes/research.py` (`_execute_backtested`)
- Test: `interfaces/tests/test_research_lab_run.py`, `interfaces/tests/test_chart_backtest_off_loop.py` (or the existing chart-backtest test)

**Interfaces:**
- Define an application-level request object (for example `BacktestRunSpec`) holding the resolved instrument/universe, interval, requested start/end, warmup span, strategy id/params, capital, sizing, risk and fill model.
- Define `BacktestRunService.run(spec) -> BacktestRunOutput`; it resolves candles through the existing market-data/window loader, computes indicators over warmup, executes through the existing backtest driver/`BacktestEngine`/canonical pipeline, and returns the in-window result plus metadata (`bars_used`, `window_start`, `source`, `warmup_bars`). It must not construct a raw `ExecutionEngine` or `ReactiveStrategyEngine` outside `build_pipeline`.
- The requested-window boundary is explicit. Warmup bars may feed indicator state but must not produce fills, marks, benchmark points, round trips, day-close checks or day counts.

**Steps:**
- [ ] Write a failing service test with bars on day `X-1` and day `X`, requesting only day `X`: assert no fill timestamp before the first `X` bar, equity/benchmark timestamps and count cover only `X`, CAGR span uses the requested window, and `open_at_day_end` ignores `X-1`.
- [ ] Add a golden indicator check on the first requested bar so trimming does not accidentally discard indicator warmup.
- [ ] Implement the service and make `research.py` and `chart.py` call it. Keep the existing chart response keys and the research result shape; old callers must not see a contract break.
- [ ] Add a route-level test that the same request through chart and research paths returns the same in-window metrics.
- [ ] Run `application/tests/test_backtest_runs.py`, the two interface tests, `tests/test_thin_routes.py` (it may temporarily still list a route violation until Task 5.1), and `tests/test_import_boundaries.py`.

**Commit:** `fix(backtest): run only the requested window through one application service`.

### Task 3.3: Hash the effective spec that actually executes

**Files:**
- Modify: `application/src/tradex_application/backtest_runs.py`
- Modify: `interfaces/src/tradex_interfaces/routes/research.py` (`_domain_plan`, `_validate_submit`, submit response)
- Test: `application/tests/test_backtest_runs.py`, `interfaces/tests/test_research_lab_run.py`

**Interfaces:**
- `EffectiveRunSpec` (immutable dataclass or canonical mapping) contains: strategy id and full params (normalised square-off value included), interval, requested start/end or window days, initial capital, sizing, risk, fill model, and any execution toggle that can change results.
- `effective_spec_hash(spec) -> str` hashes canonical JSON of that object. `ResearchRunService`/`BacktestRunService` executes that same object, not a second parse of the HTTP body.

**Steps:**
- [ ] Write failing tests: two requests differing only in a strategy parameter (for example lookback) get different `spec_hash`; two requests differing only in `square_off_time` get different hashes; parameter dict key order and omitted default values normalise to the same hash where semantics are identical.
- [ ] Assert the recorded effective spec is sufficient to rebuild the run request and reproduce the result (round-trip the canonical spec through the builder).
- [ ] Replace `_domain_plan`'s partial hash input with the effective spec produced by the service. Keep the `spec_hash` field name and response shape unchanged.
- [ ] Remove any branch that hashes one object but executes another.
- [ ] Run the application and research tests.

**Commit:** `fix(research): hash and execute the same effective run spec`.

### Task 3.4: Square off cannot silently strand a position

**Files:**
- Modify: `strategy/src/tradex_strategy/core/square_off.py`
- Test: `strategy/tests/test_square_off.py`
- Modify: `analytics/src/tradex_analytics/reports.py` or the report builder in Task 3.5 for end-of-day reporting
- Test: `interfaces/tests/test_research_lab_run.py`

**Interfaces / behaviour:**
- Keep `SquareOff(inner, square_off_time, interval_seconds)` and the `parse_square_off` validation.
- Do not add `(instrument, day)` to an `_exited` set when the exit signal is merely emitted. Treat the position as flat only when `context.position` says so; keep per-day state bounded and clear it on a date roll.
- At or after the trigger, allow a retry on the next bar when the previous attempt was rejected or remained unfilled and the position is still open. Emit at most one exit attempt per instrument per bar. Never place an entry from the inner strategy at or after the trigger.
- Surface an explicit end-of-day result count/reason (at minimum `open_at_day_end`, plus a clear `square_off_unfilled`/reason if the product has a place to carry it). A missing trigger bar (gap or half day) must be reported, not silently treated as success.

**Steps:**
- [ ] Write failing tests: rejected exit attempt followed by another bar emits a second reduce-only exit; unfilled attempt retried; two attempts on the same bar do not duplicate; trigger-bar bracket stop/target produces no extra fill, no flip, and zero `open_at_day_end`; missing trigger bar reports an open position; day roll clears state; long multi-day loop keeps state bounded.
- [ ] Implement the state change and retry rule.
- [ ] Wire the explicit open-at-end data into the report service from Task 3.5, counting only the requested window.
- [ ] Run `strategy/tests/test_square_off.py`, relevant replay bracket tests, and the lab route tests.

**Commit:** `fix(strategy): retry square-off until the position is actually flat`.

### Task 3.5: One pure analytics report builder and complete run metadata

**Files:**
- Modify: `analytics/src/tradex_analytics/reports.py` (add `build_backtest_report(...)`; reuse `_round_trips.py`, `trade_metrics.py`, `drawdown_episodes`)
- Modify: `analytics/src/tradex_analytics/_round_trips.py` (group positions/trips by instrument, not one aggregate stream)
- Test: `analytics/tests/test_backtest_report.py` (new or existing equivalent)
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` (delete `_report_extras` body; delegate)
- Modify: `application/src/tradex_application/backtest_runs.py`
- Test: `interfaces/tests/test_research_lab_run.py`, chart/lake payload tests

**Output shape (additive for research runs; old chart/lake keys preserved):**
- `metrics`: existing keys plus `num_round_trips`, `win_rate`, `profit_factor`, `expectancy`, `avg_win`, `avg_loss`, `largest_win`, `largest_loss`, `avg_holding_minutes`, `max_consecutive_losses`, `net_profit`, `benchmark_return`, `cagr`, `volatility`, `sortino`, `calmar`, `exposure`, `open_at_day_end` (and square-off status if added).
- `round_trips`: per-instrument rows with the existing gross fields and `exit_reason`.
- `equity_curve`: existing `{time, value}` plus a server-computed fractional `drawdown` at each point; `benchmark_curve` has the same time axis and drawdown.
- `bars_used`, `source`, `fill_model`, `square_off_applied`.
- Drawdown episodes for the existing `RiskDrawdownPanel` contract (`risk_xray.drawdown.episodes` or the agreed server field), computed from the same server equity series. If the existing episode analytics only returns aggregates, extend that pure function; do not compute episodes in the browser.

**Rules:**
- `cagr` is `null` for intraday intervals (daily only), not a fabricated number.
- One documented exposure definition; use the position-result exposure consistently and label it in one place.
- Exit reasons are keyed by instrument and time (or order id), never one timestamp map across instruments. Round trips must not use one aggregate position for a multi-symbol stream.
- Guard curve/candle length mismatches explicitly: return no benchmark/`None` metric and log/record the reason; never let `zip(..., strict=True)` turn a completed run into `run_failed`.
- Keep per-trade P&L gross and labelled; fees stay a run total.

**Steps:**
- [ ] Write failing analytics tests for empty trades, null metrics, mismatched curve length, two instruments closing at the same timestamp with different reasons, intraday CAGR `null`, drawdown points/episodes, and one exposure definition.
- [ ] Implement `build_backtest_report` and the per-instrument trip grouping.
- [ ] Make routes/service call the pure function; `chart.py` should only serialise.
- [ ] Verify old chart/lake keys are byte-for-byte equivalent where they existed.
- [ ] Run analytics, interface lab/chart tests, and thin-route tests.

**Commit:** `fix(analytics): compute the run report in one pure function`.

### Task 3.6: Stop persisting provider API keys in plaintext

**Files:**
- Modify: `agent/src/tradex_agent/store.py` (`agent_provider_keys` migration, `set_provider_key`, `get_provider_key`)
- Modify: `interfaces/src/tradex_interfaces/routes/agent.py` (`_llm_settings`, settings response)
- Modify: `vibe-trading/frontend/pages/Settings.tsx` and `lib/api.ts` (copy only; coordinate shared dirty file)
- Test: `agent/tests/test_agent_store.py` (or existing store test), `interfaces/tests/agent/`, Settings test if present

**Smallest safe contract:**
- No provider key bytes in SQLite or runtime files. Prefer environment variables (`*_API_KEY`, using the existing provider env names in `agent/llm_openai.py`) as the durable store. A key submitted through Settings may live only in process memory for the current app process, or be rejected with a clear instruction to set the env var. Pick process-memory save so the existing Settings form remains usable, and label it explicitly as process-only.
- On opening an existing database, migrate away from `agent_provider_keys`: delete the plaintext rows (or drop the table if unused) and log a one-line warning that saved keys must be re-entered. Do not silently keep the old table.
- `GET /api/agent/settings/llm` reports configured/hint from env or current process only. Never log a key or return it in a response.
- Do not add a new secrets framework, cloud KMS, or cross-platform keychain dependency in this correction; that is a later product choice if persistence is required.

**Steps:**
- [ ] Write failing tests: saving a key does not place its bytes in the SQLite file; reopening the store in a second instance does not recover the key; env-provided key is reported configured; clearing removes the process key; an old database with a row migrates without leaving plaintext.
- [ ] Implement the process-memory/env contract and migration.
- [ ] Add the Settings copy that says "kept for this process only; set `<PROVIDER>_API_KEY` to persist" and keep `api_key_hint` truthful.
- [ ] Run agent store/routes tests and the frontend Settings tests/lint once the shared `api.ts` is safe to touch.

**Commit:** `fix(agent): stop storing provider API keys at rest`.

## 5. P1 tasks — complete the product and make state survive

### Task 4.1: Durable `ResearchRunService` using the existing run store and journal

**Files:**
- Create: `application/src/tradex_application/research_runs.py`
- Add: `application/tests/test_research_runs.py`
- Modify: `interfaces/src/tradex_interfaces/routes/research.py` (HTTP validation and serialisation only)
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (construct and inject the service; keep a test seam)
- Read/use: `execution/src/tradex_execution/research_run_store.py` (`ResearchRunStore`), `strategy/src/tradex_strategy/artifacts.py` (`ExperimentManifest`), `execution/src/tradex_execution/sqlite_event_store.py`, `replay/src/tradex_replay/drivers.py::run_backtest`

**Interfaces:**
- `ResearchRunService` owns validation of the effective spec, admission control, task references, cancellation, run records, result persistence, and journal path selection. The route calls `submit/body -> record`, `get(run_id)`, `list(limit)`, `cancel(run_id)` and shapes HTTP errors; it does not import route helpers or build an engine.
- Persist run records under the existing runtime root via `ResearchRunStore` (honouring `TRADEX_RUNTIME_DIR`; no second store). Build an `ExperimentManifest` from the effective spec plus lake snapshot/data provenance. Pass `store` + `manifest` to the existing backtest driver so the journal/manifest path is used.
- Store a durable per-run order journal (SQLite event store under the run's directory) and expose its path/count in the completed record or an audit field. `run_backtest` must not discard it.
- Bound concurrent execution with a small configured limit (default 2). Keep strong references to tasks. On boot call `reconcile_interrupted()`: unfinished runs become failed/interrupted records, not vanished IDs.
- A running cancellation is best-effort and must not report a cancelled run as completed. A queued cancellation must never execute.

**Steps:**
- [ ] Write failing tests with a temp runtime root and fake executor: submit returns 202 shape; a second service instance can read a completed result after "restart"; interrupted runs surface as failed; `list_runs` reads durable records; 100 submits stay within the concurrency bound and create no unbounded thread/task set; queued cancel does not execute; failed execution records one error and no result.
- [ ] Add a test that the run's order journal contains the fills/orders for the run and reopens after restart.
- [ ] Implement the service and switch the route. Preserve `POST /api/research/runs` 202 body and `GET /api/research/runs/{id}` response keys.
- [ ] Keep the per-process active-task map only as a cache; `ResearchRunStore` is the source of truth. Do not add automatic deletion of completed runs in this task; document retention as an operator concern.
- [ ] Run application tests, existing research route tests, and startup/boot tests.

**Commit:** `feat(research): run research jobs through a durable application service`.

### Task 4.2: Complete Backtesting Lab Tasks 3 to 6 against the corrected payload

**Files:** follow the existing `2026-12-16-backtesting-lab.md` Tasks 3 to 6, with these required payload adjustments from Task 3.5:
- Modify: `vibe-trading/frontend/lib/api.ts` (`RunData`, `toRunData`, `BacktestMetrics`, `RiskDrawdownEpisodes` pass-through; preserve uncommitted hunks)
- Modify: `vibe-trading/frontend/lib/formatters.ts`; create `lib/backtestStyles.ts`
- Modify: `vibe-trading/frontend/components/charts/CandlestickChart.tsx` with `levels`, `serverIndicatorsOnly` and in-place append; preserve uncommitted hunks
- Modify: `vibe-trading/frontend/components/charts/EquityChart.tsx` for an optional benchmark series and server drawdown
- Create: `components/backtest/SetupBar.tsx`, `components/backtest/ReplayPanel.tsx`, `components/run/TradesTab.tsx`
- Modify: `pages/BacktestingLab.tsx`, `pages/RunDetail.tsx`
- Tests: `lib/__tests__/formatters.test.ts`, `lib/__tests__/api.test.ts`, `lib/__tests__/backtestStyles.test.ts`, `components/charts/__tests__/...`, `pages/__tests__/BacktestingLab.test.tsx`, `components/backtest/__tests__/ReplayPanel.test.tsx`

**Acceptance:**
- Intraday default (`5m`, square-off `15:00`); Swing/Positional daily with no square-off; strategy list and params come from `GET /api/analytics/strategies`; no hardcoded three-strategy list.
- Standard metrics render through `MetricsCard` with null as "—", not 0 or raw `toFixed(4)`; status shows run id, status, bars used, source and fill model.
- Chart uses the existing `CandlestickChart` with trade markers, server levels and indicators; `EquityChart` gets server drawdown and benchmark; `RiskDrawdownPanel` gets server episodes.
- Trades tab reads `round_trips`, states "P&L is before fees", and a row opens that day in Replay. Do not move the old fill-based `TradesTab` unchanged.
- Replay tab uses the existing stream client; day picker only offers run trading days; play/pause/step/speed/scrub/stop work; stop on unmount/day change/new run; no order is placed.
- `toRunData` preserves `round_trips`, `benchmark_curve`, drawdown, `risk_xray`, `bars_used`, `source`, and `square_off_applied`; no browser-computed metric.
- Old `RunDetail`/formatter/chart tests stay green; `npm run lint` and the targeted vitest files pass. If `api.ts`, `CandlestickChart.tsx`, or generated schema files are still owned by another uncommitted change, leave your hunks un-staged and report them rather than staging their work.

**Commit:** `feat(ui): finish the Backtesting Lab on corrected server data` (shared files committed only when ownership is clear).

### Task 4.3: Prove replay never trades behaviourally

**Files:**
- Modify: `trading/tests/parity/test_mode_clock_and_timestamps.py` (keep/extend import rule)
- Add: `interfaces/tests/test_replay_never_trades.py` (or extend existing stream tests)
- Read: `interfaces/src/tradex_interfaces/routes/stream.py`, replay controller/stream modules

**Steps:**
- [ ] Write a failing test with a fake execution/broker port that raises if called: start a replay, seek/step/play/pause/stop, and assert zero order submissions and zero `OrderPlaced`/`OrderFilled` events in the journal. Use an in-memory journal seeded with a known count.
- [ ] Extend the import check to all replay route/stream modules, not only `runtime.replay_controller` and `replay.synthetic_ticks`; keep the existing rule passing.
- [ ] If the behavioural test finds a replay path that reaches execution, fix that path in `stream.py`/replay controller rather than weakening the test.
- [ ] Run the parity suite and the new interface test.

**Commit:** `test(replay): prove replay commands never reach execution`.

### Task 4.4: Wire desk candidates and persist DeskState

**Files:**
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (remove `source=lambda _cid: None` and `app.state.desk_state` in-memory shortcut)
- Modify: `interfaces/src/tradex_interfaces/routes/desk.py` / `application/src/tradex_application/desk/` if a small read/write adapter is needed
- Modify/reuse: `interfaces/src/tradex_interfaces/workspace_store.py` (existing SQLite blob store; do not add another database)
- Test: `interfaces/tests/test_desk_options_routes.py`, `interfaces/tests/test_desk_state_bound.py`, plus a restart test

**Steps:**
- [ ] Write failing tests: proposing a known candidate resolves a real `DeskCandidate` from the loaded desk workspace and creates a journal proposal; an unknown candidate still returns 404; heatmap sync/state write is readable after constructing a new app over the same workspace DB; a fresh DB yields a default state, not 503.
- [ ] Build `Desk.source` from the same workspace state that feeds `/desk/state`. Require real `Candidate`, `MarketEvidence`, and `BracketOrderRequest`; do not fabricate missing market evidence or a request.
- [ ] Persist `DeskState` through the existing `WorkspaceStore` blob (reserved layout key or explicit adapter with revision check), loading at boot and saving on `state_sink`. Keep route logic in `application` so `desk.py` stays thin.
- [ ] Confirm proposal events still fold from the journal on restart; do not move proposal state into the workspace blob.
- [ ] Run desk route/state tests and startup tests.

**Commit:** `fix(desk): wire proposals and persist workspace state`.

### Task 4.5: Remove fabricated client fields and close the API path gap

**Files:**
- Modify: `vibe-trading/frontend/lib/api.ts` (`llmSettingsView` and types; coordinate dirty file)
- Modify: `vibe-trading/frontend/pages/Settings.tsx` if its UI currently expects fabricated zeros
- Add/extend: `interfaces/tests/test_frontend_api_paths.py` or existing `tests/test_api_namespace.py`
- Modify: `interfaces/contracts/schema.json`, `vibe-trading/shared/generated/api.ts` only in a dedicated schema commit after existing dirty work settles; run `npm run gen:api` from `vibe-trading` and review the full diff

**Steps:**
- [ ] Write a failing frontend test that `llmSettingsView` returns only server-supported fields and does not invent `base_url`, `temperature`, timeout, retry or reasoning values; Settings renders missing values as absent/unknown rather than zero.
- [ ] Fail a boundary test when an `api.ts` path literal does not resolve to a FastAPI route (normalise path params). Exempt only a documented generated-client URL if needed.
- [ ] Fix the settings adapter and any page that depends on fabricated fields. Do not add new fields to the API just to preserve a fake default.
- [ ] Once `schema.json`/generated client ownership is clear, regenerate and run `interfaces/tests/test_schema_snapshot_matches.py`, `test_contract_versioning.py`, `npm run lint`, and the frontend API tests.

**Commit:** `fix(api): stop fabricating LLM settings and check client paths`.

## 6. P2 tasks — architecture convergence and bounded cleanup

### Task 5.1: Collapse lake/chart/research backtest routes onto `BacktestRunService`

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py`, `lake_simulator.py`, `lake_query.py`, `market_overview.py`, `research.py`
- Modify: `tests/test_thin_routes.py`
- Test: existing lake simulator/query and chart route tests

**Steps:**
- [ ] Move remaining backtest construction/planning/report calls out of routes into `BacktestRunService` + `tradex_analytics`. Routes may parse HTTP, resolve request scope, call the service, and serialise.
- [ ] Remove private helper imports from `research.py`, `lake_simulator.py`, and `lake_query.py`; remove their `route:chart` entries from `KNOWN` and any now-unused entries.
- [ ] Make the allowlist monotonic in practice: set a violation budget equal to the reduced post-task total and fail if a change increases it; require a task/expiry comment on each remaining entry.
- [ ] Verify multi-symbol lake simulator results use per-instrument trips/reasons from Task 3.5.
- [ ] Run `tests/test_thin_routes.py`, chart/lake/research tests, and `tests/test_import_boundaries.py`.

**Commit:** `refactor(interfaces): route all backtests through the application service`.

### Task 5.2: One pre-step ordering for step and push modes

This converges the separate `2026-12-15-backtest-live-parity-gaps.md` Tasks 1 to 2 into the main plan. Do not run two competing pipeline patches.

**Files:**
- Modify: `application/src/tradex_application/pipeline.py`
- Test: `application/tests/test_pipeline_drive_parity.py` (or the existing parity test file)
- Modify: `docs/DIVERGENCE.md` and the accepted-row parity test once the ordering exception is gone

**Steps:**
- [ ] Write failing parity tests: a strategy sees the bar's own timestamp in both step and push modes; a split on the bar is applied before the strategy sees the position; step and push produce the same fill stream for a bracket entry/stop fixture; push records mark-to-market for unprotected runs as well.
- [ ] Extract the shared pre-strategy sequence (set clock, corporate actions, protective remainder flush/resting-order advance as applicable) into one helper with a documented order; push delivery calls it before strategies, step mode keeps its explicit call once. Keep delivery style, not business ordering, as the difference.
- [ ] Ensure later-registered strategies subscribe after the pre-handler. Remove the per-bar ordering exception from `DIVERGENCE.md` and replace it with the equivalence test.
- [ ] Run application tests and `trading/tests/parity`.

**Commit:** `fix(pipeline): share pre-strategy ordering between step and push modes`.

### Task 5.3: Replace private risk-denial reads with a public read model

**Files:**
- Modify: `execution/src/tradex_execution/risk.py` and/or `engine.py`
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` (remove `_last_deny_reason`/`_risk_manager` private reads)
- Test: execution risk tests, chart error-mapping tests, health/safety surfaces if they read the same state

**Steps:**
- [ ] Write failing tests that a denied order exposes a public snapshot/counter containing the denial reason and that the chart route maps it without touching private attributes.
- [ ] Add a small public read-only denial summary to the risk manager/engine. Keep the engine's last-line-of-defense checks; only publicise the read side.
- [ ] Replace route checks and remove the shortcut comment. Do not expose secrets or raw account data in health responses.
- [ ] Run affected execution/interface tests.

**Commit:** `refactor(risk): expose denial reasons through a public read model`.

### Task 5.4: Bounded shortcut cleanup and safe deletions

Only do items that are cheap and remove a real bug/leak in this pass:
- Prune `_signal_reasons` entries when their order reaches a terminal state or on session roll; add a bounded-size test in `strategy/tests`.
- Remove the deprecated metadata price fallback in `brackets.py` only after `git grep` confirms no writer remains; otherwise keep it and add a migration note. Do not break stored signals.
- Consolidate the duplicate bracket validity check between `execution/fill_sources.py` and `strategy/core/brackets.py` into one pure domain helper (or use the existing `BracketOrderRequest` validation path); test both callers.
- Leave the scanner single-timeframe/equalization and flat 1% headroom shortcuts in place for now, with explicit notes in section 6; do not pretend they are fixed.

**Commit:** `refactor(execution): prune bounded state and share bracket validation`.

### Task 5.5: Typed additive research result model and regenerated contract

Do this only after the existing dirty contract/schema work is resolved, as a dedicated commit.
- Move the result shape documented in Task 3.5 into a typed additive model (Pydantic or one shared schema) with optional/new fields; keep `extra` compatibility for old payload keys.
- Regenerate `interfaces/contracts/schema.json` and `shared/generated/api.ts` together from one command; review the diff as part of the commit.
- Replace hand-maintained duplicates in `RunData` where generated types already cover the field; retain only display views.
- Add contract round-trip tests for `round_trips`, curves, drawdown episodes and metadata, then run schema snapshot, interface, and frontend type/lint tests.

**Commit:** `feat(contracts): type the additive research result shape`.

## 7. Verification and release gates

### Baseline before editing

Run and record in the implementation log (fix only unrelated env failures separately; do not hide failures behind xfail):
- `.venv/bin/python -m pytest -q -p no:cacheprovider` (full root suite; if too long, run each package suite listed in `pyproject.toml` and record each result; never call a partial run a full baseline)
- `cd vibe-trading && npm run lint && npm run test:frontend`
- targeted checks named in each task above
- `git status --short` before and after each task

### Gate after P0

- Cash/xfail tests: all pass normally; `tests/test_xfail_policy.py` finds zero non-strict xfails.
- New/updated tests for Task 3.2 to 3.5 pass; `tests/test_import_boundaries.py` stays green.
- Provider key test proves no key bytes in SQLite and migration is clean.
- No interface lab/chart test gained a new failure; old chart/lake payload keys unchanged.

### Gate after P1

- Durable run test: submit, complete, construct a second service on the same runtime root, read the same result and journal; interrupted run is visible; bounded submit stress has no unbounded task growth.
- `BacktestingLab` tests, `RunDetail`/formatter/chart tests, `npm run lint`, and full frontend suite pass.
- Replay behavioural test shows zero order/fill events.
- Desk restart test shows persisted workspace state and working proposal lookup; unknown candidate still 404.
- Manual smoke in the running app: run intraday and swing backtests, reload/reopen a completed run after API restart, open a traded day in Replay and switch tabs mid-replay, check Trades tab header and row click, check Settings key is process-only and absent from the SQLite file. Use a scratch lake/temp runtime, not the real lake or live account, for destructive checks.

### Gate after P2 / final

- `tests/test_thin_routes.py` passes with the reduced `KNOWN` and lower budget; no private route-helper imports or `_last_deny_reason` reads remain.
- Step/push parity tests replace the ordering exception row in `docs/DIVERGENCE.md`.
- Contract snapshot matches generated files; frontend builds/lints and full test suites pass.
- `git diff --check`; inspect `git status --short` to confirm no unrelated file was staged or reverted.
- Operational data check if the real lake is being used for a demo: run `tradex lake audit` and resolve any `SPLPETRO`-class resolution finding before trusting universe results. Treat this as a data gate, not a code change in this plan.

## 8. Explicitly skipped or deferred (ponytail)

These are not missing parts of this correction; they are deliberately outside it:

- **No new run/queue/database framework.** Reuse `ResearchRunStore`, `SQLiteEventStore`, `WorkspaceStore`, and existing FastAPI background primitives.
- **No auth/multi-user redesign.** The app is locally hosted behind host checks; do not invent accounts or per-user run ownership now. Revisit only if it is exposed beyond loopback.
- **No parallel chart/client/library.** Reuse `CandlestickChart`, `EquityChart`, `RiskDrawdownPanel`, `MetricsCard`, `TradesTab`, `lib/api.ts` and `lib/stream.ts`; additions stay optional props/methods.
- **No external key-management dependency.** Task 3.6 chooses env/process-memory over plaintext SQLite; keychain/KMS is a later decision.
- **No scanner multi-timeframe or warmup-convergence project.** `scanner.py` shortcuts remain documented; they are not needed to make the lab/backtest/report path true.
- **No full fee-schedule headroom rewrite.** `sizing.CASH_HEADROOM` stays a conservative flat 1%; add a test only if a fee leg can exceed it, otherwise leave it.
- **No sync platform work.** POSIX `flock`, budget overrun, post-wait worker behaviour, Dhan ceiling measurement and sync-speed step 4 belong to the separate sync plan.
- **No broad `api.ts` domain split or frontend redesign.** Only fix behaviour/contracts needed by this plan; the blueprint's P6 cleanup is separate.
- **No auto-pruning of durable research runs.** It risks deleting audit history; expose retention as an operator task and bound memory/tasks instead.
- **No migration of existing accepted divergence exceptions** beyond the pre-step ordering row fixed in Task 5.2; other accepted rows stay pinned by their tests.

## 9. Main risks and mitigations

| Risk | Mitigation |
|---|---|
| Dirty shared files are overwritten or staged accidentally. | Edit in place, stage by name, defer schema tasks until ownership settles, inspect `git diff` hunks before each commit. |
| Warmup trimming changes indicator values at the first bar. | Test warmup against a full-series golden before/after trimming; only execution/report marks are clipped. |
| Square-off retry duplicates exits for a bracket position. | Per-bar cap, observed-position state, trigger-bar stop/target tests, and no extra fill/flip assertion. |
| Moving report maths changes old chart/lake payloads. | Keep old keys asserted unchanged; add report tests for missing values and multi-instrument timestamps. |
| Durable runs grow disk without bound. | Document retention; do not silently delete; keep task count bounded and expose journal/result paths for cleanup. |
| Process-only API keys surprise users after restart. | Explicit Settings copy and env-var guidance; migration warning; tests pin the new contract. |
| Full suite has pre-existing failures or env-sensitive tests. | Record baseline before editing, separate environment failures from regressions, never mask with non-strict xfail. |
