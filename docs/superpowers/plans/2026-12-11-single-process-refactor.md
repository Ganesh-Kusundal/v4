# Single-Process Trading Core Refactor — Multi-Agent Master Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn three services and 25 scripts into one deterministic Python trading process with a render-only React UI, without changing trading behaviour except where the design lists a correctness fix.

**Architecture:** Ports and adapters. One `build_pipeline` function is driven four ways (backtest, replay, paper, live). Every state change is a journal event; the UI is a projection of one event stream. Work is split into 24 workstreams with disjoint file ownership per wave, so agents in the same wave never edit the same file.

**Tech Stack:** Python 3.12, uv workspace, FastAPI, SQLite, pyarrow/DuckDB, pytest (+ hypothesis), React 19 + Vite + vitest, TypeScript.

**Spec:** `docs/architecture-review/2026-12-11-refactor-design.html` (design) and `docs/architecture-review/2026-12-11-platform-review.html` (evidence). Section numbers below (§1–§10) refer to the design.

**Scope decision:** The design covers several subsystems. This document is the master plan: workstreams, dependency graph, file ownership, the interfaces each workstream produces, and the tests that prove it. Each workstream lead expands its own tasks into red/green steps with `superpowers:writing-plans` before coding, saved as `docs/superpowers/plans/2026-12-11-single-process-refactor/<WS>.md`.

## Global Constraints

- Single operator. No authentication is required; the process binds to loopback only, asserted at start in every mode. Deployment is out of scope: under `deploy/` only the minimal edits of decision D2.
- Real-money system: correctness over cleverness, determinism over convenience, deletion over refactoring.
- `ExecutionEngine.submit` stays the only path to a venue.
- No `mode ==` check below the composition root. No wall clock, randomness or environment read in `domain`, `strategy`, `execution`.
- Money and prices are `Decimal`. One fee function (`execution/src/tradex_execution/fees.py`).
- Invalid input is rejected; missing data is `None` with a reason; nothing is defaulted into a number.
- Import contracts in `pyproject.toml` `[tool.importlinter]` must stay at 0 violations and 0 `ignore_imports`.
- Lint and type ratchets may not rise (`.ruff_baseline`, `.mypy_baseline`). Coverage floor 85%.
- A change that alters a golden-day journal hash ships with a written reason and updated fixtures in the same commit.
- No new runtime dependency without the owner's approval. One is proposed: a TypeScript type generator (dev dependency) in W4A.
- Never edit a file your workstream does not own (`check_ownership.py`). Wiring files belong to the integrator.

## Review Focus

1. **Restart mid-day with an open position and a working order.** Expected: positions, orders and kill-switch state are rebuilt from the journal and reconciled with the broker before order entry reopens. Test: W3C `test_restart_mid_day_rebuilds_state`.
2. **Journal write fails while an order outcome is unknown.** Expected: order entry stops and the unknown submission is still recorded for reconciliation. Test: W1A `test_append_failure_on_unknown_outcome_stops_entry`.
3. **Feed stalls or the socket backend is missing while a strategy is running.** Expected: no new entries, an explicit `feed` event, never a silent no-subscription. Tests: W1D `test_subscribe_without_backend_raises`, W3B `test_stale_feed_blocks_entries`.
4. **A proposal is confirmed after the price has moved or a gate has changed.** Expected: rejected with the reason. Tests: W1C `confirm rechecks gates and price`, W4B `test_confirm_rejects_on_drift`.
5. **A lake partition is written while a backtest reads it.** Expected: the reader sees the old or the new file, never a partial one; two writers serialize. Test: W1B `test_concurrent_writer_and_reader_see_whole_partitions`.

---

## 0. This is the one plan (supersedes the 0009 execution plan)

**Decision, 2026-12-11 (owner):** the 0009 parallel execution is stopped and everything is replanned here. `2026-12-11-replan-parallel-execution.md` and `2026-12-11-wave3-replay-stream.md` are superseded; the line in the second file declining the single-loop redesign is reversed. Specs 0008 and 0009 stay as the source of each card's acceptance criteria; this plan decides where and when each card is done.

**Two 0009 positions this plan overrides, and how far.**
- *"No new engine"* (0009 §8). Kept in substance: `build_pipeline` constructs the existing `ReactiveStrategyEngine`, `ExecutionEngine` and `RiskManager` in one place. It adds no engine; it removes the second wiring in `backtest.py`.
- *"The two feed supervisors stay separate"* (0009 §8). Kept as two responsibilities (one gates orders, one chooses a broker), now in one package with distinct names (R20). W3B T2 merges the two feed *stacks*, not these two roles.

**Still blocked on external evidence, not replaced with defaults:** T13 (fee schedules), T05 (historical membership), the circulars half of R14. Everything that depends on them (T14, T15, W4B fee parity) waits.

### 0.1 Stage L0 — land what is already in the working tree (serial, before wave 0)

The stopped session left 0009 Waves 1–2 and the start of T11/T12 uncommitted (about 160 paths), verified only by per-package runs inside a sandbox. Nothing below starts until this is one clean commit series.

- [ ] **L0.1** Confirm the other session is idle and nothing is queued in it.
- [ ] **L0.2** Owner, outside the sandbox: `.venv/bin/python -m pytest trading/tests -q` and `cd vibe-trading && npm run test:backend`. Record results.
- [ ] **L0.3** Independent review of the uncommitted diff per package (this is 0009's G2, widened): brokers stream fold (R12, R13, subscription API), runtime R01/R02, strategy R03/R04/R08, execution R05/R06/R11, lake scripts R10/R15, scanner R16/R17, gateway G1, BFF R07/A5.
- [ ] **L0.4** `replay/src/tradex_replay/backtest.py` carries an unfinished T11 edit (115 lines added, 89 removed) beside the R09 label. Run `replay/tests`. Green → keep. Red → keep the R09 hunk and the two new test files, drop the T11 hunks; the tests become W3A's acceptance.
- [ ] **L0.5** Find the cause of the failing `test_an_unaffordable_order_is_422_with_the_typed_envelope` (0009 §2.1 lists it as unexplained). Fix or record.
- [ ] **L0.6** `git rm analytics/src/tradex_analytics/screening.py analytics/tests/test_screening.py`; delete the dead `WS_RETRY_CONFIG`; add the R01 runbook entry.
- [ ] **L0.8 (do before L0.7)** Rename the second `RiskDecision` in `domain/research.py:1172`; committing that file otherwise turns `tests/test_unique_toplevel_names.py` red.
- [ ] **L0.7** Commit per package, bring `ruff check` to the baseline (preconditions P2), re-run `manifest.py` from the repo root, tag `refactor-base`.

### 0.2 Where every 0008 / 0009 item now lives

State is 0009 §2.1's claim, to be confirmed in L0.3, not a fact.

| Item | State in tree | Home in this plan | Form |
|---|---|---|---|
| R01, R02 feed recovery, boot tape | done, uncommitted | L0, then W3B | Tests carry over to `FeedService`; the patched file is deleted |
| R03, R04, R08 strategy engine | done, uncommitted | L0, then W3A | Three tests re-asserted on `build_pipeline` |
| R05, R06, R11 execution | done, uncommitted | L0 | Stays as is |
| R07, A5 Node backend | done, uncommitted | L0, deleted in W4F | Rule moves to core: REJECTED is HTTP 422 (W1E T6) |
| R09 gross labels | done, uncommitted | L0, then W3A | Net metrics arrive with T15 |
| R10, R15 lake scripts | done / partial | L0, then W1B T3 | Scripts become `LakeWriter` operations |
| R12, R13, subscription API | done, uncommitted | L0, then W1D | Contract suite covers them |
| R14 calendar | not started | W2A T4 + W3B T9 | Multi-year calendar, one session predicate; circulars blocked |
| R16 causal scanner | partial | W1B T7 | Parity test against `history_as_of` |
| R17 | partial | L0.6 | — |
| R18 one bar aggregation | not started | W3B T5 | — |
| R19 root resolver, runtime dir | not started | W1B T2, W2D T3, INT (pytest root pin, T31) | — |
| R20 duplicate names | not started | W2A T5 (`RiskDecision`), W3B T6 (`FeedState`) | — |
| G1 | done, uncommitted | L0 | — |
| G2 | not started | L0.3 | — |
| T01 schemas | partial | W2A, W4A | — |
| T02, T05, T13 evidence | blocked | held | No fabricated inputs |
| T03 ingestion | partial | W1B T3 | — |
| T04 causal history | partial | W1B T7, W3B (`HistoryService`) | — |
| T06 calendars | not started | W2A T4 | — |
| T07 scanner refusals as 500 | partial | W1E T7 | — |
| T08 screener, Top N | partial | W2C T4, W1E T8 (`lake_query.py`) | — |
| T09 attributed ownership | not started | W2C T5 | `Signal.strategy_id`, per-strategy position view |
| T10 selection → bindings | not started | W3A T6 | `StrategyBinding` in `build_pipeline` |
| T11, T12 logical orders, terminal policy | tests written, patch unfinished | W3A T2 | Acceptance tests on the backtest driver; no separate remainder loop |
| T14, T15 fee conservation, net metrics | blocked on T13 | W3A T7 | After evidence |
| T16 rest, T17, T18 | not started | W1A T5–T7 | — |
| T19 | done by R01 | L0 | — |
| T20 experiment store | exists, no producer | W3A T8 | Backtest driver writes it |
| T21 reference pipeline | not started | W3A T1–T2 | It is `build_pipeline` + backtest driver |
| T22 route migration, 202 envelope | not started | W4A T5 | — |
| T23 walk-forward | not started | W3A T9 | Repeated driver runs |
| T24 captured-session parity | not started | W0 T2, W3A T3 | Golden-day hashes |
| T25 research journey in the UI | not started | W4E T7 | — |
| T26, T27, T28, T40 acceptance gates | not started | wave gates (§4) | — |
| T29 retire duplicate economics | not started | W4A T6, W4F | `lake_simulator` economics, SQL backtest CTEs |
| T30 research worker | not started | W3A T3 | A replay or backtest run in its own run scope |
| T31 runtime root | partial | INT | — |
| T32–T34 | done / partial | W3B T7 | Two direct state writes; supervisor before first switch |
| T35–T39 gateway lane | partial | W3B T7–T8 | Done after the move into `market_data`; socket budget is one process now |
| A1 `mark_filled` on real fills | lead | W0V, then W3B | — |
| A2–A4 backtest/live divergence | lead | W3A T10 | One sizer equity source, no negative cash, fill time from `Clock` |
| A6 browser indicators | deferred | W4E T3 | — |
| A7 `check_order` test-only | lead | W0V, then W2D T4 | — |
| A8 dead context fields, stale diagrams | lead | W2C T6, W5D | — |
| A9 `DIVERGENCE.md` rows | lead | W0V | Each confirmed row goes to its file's owner |
| 0009 §3.2 brokers: shared circuit breaker; depth ignores disconnect; no Dhan unsubscribe frame | plausible | W0V, then W1D T6–T7 | — |
| 0009 §3.2 execution: daily-loss guard resets on restart | confirmed | W1A T5 | — |
| 0009 §3.3 runtime and gateway leads | unverified | W0V, then W3B | — |
| 0009 §3.3 API: replay disables cancel/modify process-wide | unverified | W0V, then W3A T3 | `test_replay_does_not_block_live_orders` |
| 0009 §3.3 API: simulate aligns by position; equity one bar late | unverified | W0V, then W4A T6 | Deleted with T29 if confirmed |
| 0009 §3.3 CNC sizing uses the intraday schedule | unverified | W0V, then W4B T1 | — |
| 0009 §7.6 auth on read endpoints | — | dropped | Loopback-only, no auth (Global Constraints) |

### 0.3 Tasks this adds to the workstreams in §5

Each workstream's task list is its block in §5 **plus** its rows here. Acceptance for a `T`/`R` row is that card's acceptance in spec 0008 / 0009.

| Workstream | Added task | Proof |
|---|---|---|
| **W0V** (new, wave 0, read-only, runs beside W0) | Confirm, refute or narrow every lead in §0.2 marked W0V, with file and line. Output: `docs/superpowers/plans/2026-12-11-single-process-refactor/leads.md`. Fixes nothing | Each lead has a verdict |
| W1A | **T5** durable account baseline; daily-loss guard survives restart (T16 rest) | `test_daily_loss_guard_survives_restart` |
| W1A | **T6** one admission: reserve, then dispatch, in-flight registry, halt check after ACK (T17) | `test_halt_between_reserve_and_ack_leaves_no_orphan` |
| W1A | **T7** recovery reads dispatch intents; venue adoption is a durable event (T18) | `test_recovery_replays_uncertain_dispatch` |
| W3B | **T9** drop the weekday-only rule in `parquet_storage.py` for the calendar's session predicate (R14; needs W2A T4) | `test_special_session_survives_write_and_read` |
| W1B | **T7** scanner reads through the causal door; parity with `history_as_of` (R16, T04) | `test_scanner_never_sees_forming_bar` |
| W1D | **T6** separate circuit breakers for history, quotes and order mutations (if W0V confirms) | `test_history_failures_do_not_open_order_breaker` |
| W1D | **T7** depth socket handles disconnect frames; Dhan sends unsubscribe frames (if confirmed) | contract suite cases |
| W1E | **T6** a REJECTED receipt is HTTP 422 with the typed envelope | `test_rejected_receipt_is_422` |
| W1E | **T7** scanner refusals map to 4xx, not 500 (T07) | one test per refusal |
| W1E | **T8** SQL screener uses the same predicates and tie-break as the engine (T08) | `test_sql_and_engine_screeners_agree` |
| W4A | **T6** delete `lake_simulator` economics and SQL backtest CTEs; the routes serve W3A's driver (T29) | route returns driver results |
| W2A | **T4** multi-year NSE calendar with special sessions; `is_session(ts)` is the one predicate (R14, T06) | `test_calendar_covers_2027` ; circular-sourced dates blocked on T02 |
| W2A | **T5** one `RiskDecision` (R20) | import guard |
| W2C | **T4** `ScannerEngine` evaluates `ScreenSpec`; Top N by score, stable tie-break (T08 core) | `test_top_n_is_by_score_not_name` |
| W2C | **T5** attributed ownership: a strategy sees its own lots; unowned fills go to none (T09) | `test_two_strategies_one_symbol_see_own_position` |
| W2C | **T6** delete `StrategyContext.positions` / `balance` if unread (A8) | — |
| W2D | **T3** `AppConfig.runtime_dir` anchored, never cwd-relative (R19) | `test_runtime_dir_is_absolute_from_any_cwd` |
| W2D | **T4** delete `RiskManager.check_order` if test-only (A7) | — |
| W3A | **T2 (extended)** `replay/tests/test_recorded_order_lifecycle.py` and `test_recorded_terminal_calendar.py` pass on the backtest driver (T11, T12) | those 15 tests |
| W3A | **T6** selection → `StrategyBinding`, entry-only draining; R03/R04/R08 tests re-run on the pipeline (T10) | the three strategy tests + `test_binding_drains_entries_only` |
| W3A | **T7** fee conservation, timestamped equity, net metrics (T14, T15) — blocked on T13 | fold of fills equals reported fees |
| W3A | **T8** backtest driver writes the immutable experiment store (T20) | `test_run_result_is_immutable` |
| W3A | **T9** walk-forward as repeated driver runs (T23) | `test_walk_forward_windows_do_not_overlap` |
| W3A | **T10** backtest and paper agree on sizer equity, cash floor and fill timestamp (A2–A4) | `test_backtest_and_paper_same_journal_on_golden_day` |
| W3B | **T5** one bar aggregation; real fills freeze their bar (R18, A1) | `test_fill_freezes_bar` |
| W3B | **T6** one `FeedState` vocabulary; no direct state writes (R20, T33) | guard test |
| W3B | **T7** supervisor before first switch; HALF_OPEN; probe every broker (T34, T37) | cards' tests |
| W3B | **T8** feed-state gauge and tick-age metrics; soak on the shipped timing table (T38, T39) | soak report |
| W4A | **T5** research routes return 202 + run id; results by run (T22) | `test_backtest_route_returns_run_id` |
| W4E | **T7** research journey: screen → backtest → walk-forward → result, all server values (T25) | reducer tests on a recorded stream |
| INT | pytest root pin for per-package runs so tests never write the operator runtime tree (T31) | `test_package_run_uses_tmp_runtime_dir` |

**Rules kept from 0009 for every workstream.** A regression that cannot be made to fail is reported BLOCKED. Existing test assertions are not edited; a test that pins a defect is named in the report. A lead is confirmed with file and line before work is built on it. The integrator's gate includes one owner run of `trading/tests` outside the sandbox.

### 0.4 What the platform is for, and what that adds (owner, 2026-12-11)

**Purpose.** A trade is a system, not a strategy: universe → screener (is this worth trading) → scanner (is there a setup now) → strategy (entry, exit) → risk and trade plan → execution. The platform must let one person define each stage, test the whole chain on history quickly, replay it bar by bar, and run the same chain on paper and live with no difference in decisions. Stocks first; futures and options next, cross-referenced with their underlying.

**Six requirements this adds, and what already exists for each.**

| # | Requirement | Exists today (code) | Gap |
|---|---|---|---|
| Q1 | The chain is one declared object, versioned and hashed | `ScreenSpec` and research shapes in `domain/research.py`; `ExperimentManifest` in `strategy/artifacts.py:149` | No single spec naming all stages; results not keyed by it |
| Q2 | Every stage runs the same code in backtest, replay, paper, live | Scanner engine, strategy engine, risk manager | Screener and scanner sit outside the order pipeline; SQL screener is a second implementation |
| Q3 | Fast research over the lake (Nifty 500, 1-minute) | Parquet lake, DuckDB reader, `walk_forward.py`, `optimization.py` | No set-based evaluation of screen and scan stages; every run recomputes indicators; runs are single-process |
| Q4 | Exact results always come from the one pipeline | — | Today three places compute economics (backtest, lake simulator, SQL CTEs) |
| Q5 | Fills from modelled depth when history has only OHLCV | `SlippageModel` family incl. market impact (`execution/slippage.py`), `SimulatedFillSource`, `PaperBookFillSource`, tape recorder | No spread/queue model from OHLCV; results do not say which fill model produced them |
| Q6 | Futures and options with their underlying, in one run | `Future`, `Option`, `OptionChain` in `domain`; expired-contract history in `gateway/.../expired.py` | Lake is equity-only; no derivative→underlying link used by strategies; no cross-instrument view at a timestamp |

**Two-speed rule (how "fast" and "zero parity" both hold).**
- *Fast path* answers "which symbols, which bars": screen and scan stages evaluated set-wise over the lake (DuckDB / arrays), using the **same** `ScreenSpec` predicates and the **same** indicator definitions as the pipeline. It never computes fills, fees or PnL. Its output is a candidate set, labelled `screened`.
- *Exact path* answers "what would have happened": `build_pipeline` over the candidate set, sharded by day and symbol group across processes. Only this path produces trades and metrics.
- The two are held together by tests, not by convention: for every stage, the set-wise result equals the pipeline stage's result on the same bars (extends W2B's fold-equals-batch test and W1E T8).
- "Zero parity gap" means: same data in → same signals, orders and journal hash in backtest, replay and paper. Live fills differ by slippage and partial fills; that difference is measured and reported, not assumed away.

**New and changed work.**

| Where | Task | Proof |
|---|---|---|
| W2A **T6** | `PlanSpec(universe, screen, scan, strategy, risk, sizing, fill_model)` — frozen, with `spec_hash()`; reuses `ScreenSpec`; no new stage types where one exists | `test_plan_spec_hash_is_stable_and_order_independent` |
| W3A **T11** | `build_pipeline(..., plan: PlanSpec)`: stages run inside the pipeline in order; the scan stage produces the `StrategyBinding`s (this is T10's mechanism). `strategies=` becomes derived from `plan` | `test_stage_order_is_universe_screen_scan_strategy_risk`; golden hash includes screen and scan events |
| W3A **T8 (extended)** | Experiment store keys results by `spec_hash` + lake snapshot id + fill model | `test_same_spec_same_data_reuses_result` |
| **W3E** (new, wave 3b) fast screen | `tradex_analytics.research.evaluate_screen(spec, lake, window) -> CandidateSet`, `evaluate_scan(...)` over DuckDB/arrays. Files: new `analytics/src/tradex_analytics/research/` | `test_setwise_screen_equals_pipeline_stage` on golden days |
| **W3F** (new, wave 3b) shards and feature cache | `tradex_replay.shards.run_sharded(plan, window, workers) -> BacktestResult` (merge is deterministic: same hash as one process). Indicator feature cache in the lake keyed by indicator spec hash, written through `LakeWriter`. Files: new `replay/src/tradex_replay/shards.py`, new `market_data/src/tradex_market_data/features.py` | `test_sharded_hash_equals_single_process`; `test_feature_cache_hit_equals_recompute`; wall-clock baseline recorded in W0 and compared |
| **W3G** (new, wave 3b) modelled fills | `ModelledDepthFillSource(spread_model, participation_cap, slippage)` built from the existing slippage models; every fill event carries `fill_model`. Files: `execution/src/tradex_execution/fill_sources.py`, `slippage.py` | `test_fill_never_better_than_bar_range`; `test_result_labels_fill_model`; property: tighter spread never worsens PnL |
| W4A **T5 (extended)** | Research routes take a `PlanSpec`; response says `screened` or `backtested`, and the fill model | schema snapshot |
| W4E **T7 (extended)** | UI: build a plan stage by stage; fast screen first, then exact run; results show path and fill model | reducer tests |
| W0 **T5** | Baseline timings on today's code: one strategy, Nifty 500, a fixed window. Recorded, not targeted — the targets are set from this | `tests/golden/baseline_timings.json` |
| **W6A** (new, wave 6, own sub-plan) derivatives | `Instrument.underlying`; lake partitions for futures and options (incl. expired contracts); `MarketView.at(ts)` giving causally aligned bars across linked instruments; options math from W4C. Starts with a read-only check of what each broker serves historically | sub-plan |
| **W6B** (wave 6, **deferred** by owner 2026-12-11) point-in-time universe | T05. Deferred approach: rebuild dated Nifty 500 membership by starting from today's list and replaying the index provider's published inclusion/exclusion notices backwards; spot-check known dates against old factsheets. Source and coverage unverified — confirm before relying on it. Until done, every result records the universe snapshot date and is labelled survivorship-biased | label test now (W3E); data when un-deferred |

**Not adding.** No vectorised backtest engine with its own fills (it would be a second economics implementation — the thing Q4 removes). No new dependency for the fast path: DuckDB, pyarrow and numpy are already installed. No tick-level or L2 historical store beyond what the tape recorder already captures.

### 0.5 The intelligent tier: chat that builds and tests plans (owner, 2026-12-11)

**Aim.** Stop hand-writing a script or strategy class for each idea. The operator describes the idea in chat; the assistant turns it into a `PlanSpec`, tests it, explains the result, and can take it as far as paper. A person arms live.

**How the tiers stack.**

```mermaid
graph TD
  UI[UI: chat + workbench, render-only] --> AG[Agent runtime, one, in Python]
  UI --> API[REST + one event stream]
  AG --> TOOLS[Typed tools]
  TOOLS --> APP[Application services: research, desk, lake]
  API --> APP
  APP --> PIPE[build_pipeline: universe, screen, scan, strategy, risk, execution]
  APP --> FAST[Fast set-wise screen over the lake]
  PIPE --> J[Journal + experiment store, keyed by spec hash]
  FAST --> J
```

The agent has no path of its own: every tool calls the same application service the UI's REST route calls. Anything the chat can do, the workbench can do, and both produce the same journal events.

**The rule that keeps it safe and repeatable: the assistant writes specs, not code.**
- Its output is a `PlanSpec` (JSON), checked by the schema and by `validate_strategy_spec` (`strategy/core/spec_validator.py:20`) before anything runs. The strategy stage is the existing declarative `StrategySpec` / `Condition` (`domain/strategy.py`) over registered indicators, or the name of a registered strategy class.
- The model is never in the trading loop. It runs before a run (to draft) and after (to explain). The same spec hash gives the same result whoever or whatever wrote it.
- If an idea cannot be expressed with registered components, the assistant says which component is missing. Adding a component is a code change by a person, with tests. No generated Python is executed.

**What exists today (code), and the gap.**

| Piece | Exists | Gap |
|---|---|---|
| Agent loop, tools, store, two model adapters | `interfaces/.../agent/` (`loop.py`, `tools.py`, `llm_anthropic.py`, `llm_openai.py`, `store.py`) — tools: backtest, list strategies, history, coverage | No screen, scan, walk-forward, compare, explain; tool args untyped |
| Second agent loop | `vibe-trading/backend/services/geminiAgent.ts` (1,160 lines) | Deleted with the Node backend; its tools ported first (W4D T2) |
| Chat UI | `vibe-trading/frontend/components/chat/` (timeline, composer, run and metrics cards, order proposal card) | Cards render Node-computed values; no shared draft between chat and forms |
| Declarative strategies | `StrategySpec`, `Condition`, `ScannerDefinition`, `StrategyDefinition`, components (`RegimeFilter`, `LossCooldown`, `TimeExit`) | The ten shipped strategies are hand-written classes; no generic interpreter proven equal to one of them |

**Promotion ladder (each step is a journal event; the assistant can request, the gate decides).**

| Step | Who may trigger | Gate |
|---|---|---|
| draft → validated | assistant or person | schema + spec validator |
| validated → screened | assistant or person | fast path; data coverage sufficient |
| screened → backtested | assistant or person | exact pipeline; fill model and universe date recorded |
| backtested → walk-forward validated | assistant or person | out-of-sample windows; thresholds from `RiskLimits`, not from the prompt |
| validated → paper | assistant proposes, **person confirms** | desk `confirm` |
| paper → live | **person only** | live armed in the engine; the assistant has no tool for it |

**Tasks this adds.**

| Where | Task | Proof |
|---|---|---|
| W2C **T7** | One generic `RuleStrategy` that runs a declarative `StrategySpec` (conditions → signals with `bracket`) | `test_rule_strategy_equals_sma_cross_on_golden_day` (same journal hash as the hand-written class) |
| W4D **T5** | Tools over the plan: `list_components`, `data_coverage`, `draft_plan`, `validate_plan`, `run_screen`, `run_backtest`, `run_walk_forward`, `compare_runs`, `explain_trade` (reads the journal). Each takes and returns typed models and a run id | `test_every_tool_calls_an_application_service` (import guard: tools import no engine, store or broker module) |
| W4D **T6** | Ladder events and gates; `propose_order` and `propose_promotion` only | `test_agent_has_no_tool_that_confirms_or_arms` (enumerates the tool registry) |
| W4D **T7** | Recorded-conversation tests: fixed prompts with recorded model replies produce a valid `PlanSpec`; a reply with an unknown component is rejected with the component named | deterministic, no network |
| W4D **T4 (decision)** | One model port. Python has two adapters; the Node side uses a third provider. Owner chooses which to keep | — |
| W4E **T8** | Chat and workbench edit the same `PlanSpec` draft; cards render from run ids over the event stream; nothing in a card is computed in the browser | reducer tests on a recorded stream |

**Not adding.** No code generation or execution of generated code. No multi-agent "swarm" runtime in the core (the UI has swarm cards; they stay only if a tool-backed use appears). No model call inside the pipeline.

### 0.6 Corrections from the per-file verification

**Read `2026-12-11-single-process-refactor/corrections.md` before §5. It overrides §5 wherever they differ.** Part 2 of that file resolves the independent review (`review.md`: not ready for wave 0 until its must-fix list is closed) and overrides Part 1. Before wave 0, each workstream gets one consolidated brief `ws/<WS>.md`; agents execute the briefs, not this document. Nine read-only checks compared this plan with the code and found a file marked delete that is the live order gate, contracts that contradict existing rules, about ten missing pipeline inputs, 37 Node routes with no fate, and that wave 3 must be a sequence. The corrections, the new tasks and owner decisions D1–D11 (all accepted 2026-12-11; D7–D11 and review fixes R1–R13 are in Part 2) are there; the evidence is in `verify/`. Wave 3c is W3C+W3D only; W3E/F/G and the §0.5 AI tier are wave 6 per D8.

## 1. Preconditions (owner decisions, before any agent starts)

- [ ] **P0 — Stage L0 complete** (§0.1): the working tree is committed and tagged `refactor-base`.
- [ ] **P1 — Clean tree.** The working tree has about 150 uncommitted paths in `brokers/`, `gateway/`, `execution/`, `interfaces/`, `market_data/` and others. Commit or shelve them; every workstream branches from one commit.
- [ ] **P2 — Lint baseline.** `ruff check` reports 156 errors in the working tree against a baseline of 111 (measured 2026-12-11; none from `docs/`). Bring it to ≤ 111 or reset the baseline deliberately.
- [ ] **P3 — Remote.** Local `main` is 547 commits ahead of `origin/main`. Push, so the CI gate runs on the base commit.
- [ ] **P4 — Approve or decline** the one proposed dev dependency (W4A).

## 2. Agent team protocol

**Roles.** One integrator (the lead session) and up to five workstream agents per wave. Each workstream also gets a fresh reviewer (`superpowers:requesting-code-review`) before merge.

**Isolation — read this first.** The shared `.venv` is an editable install whose `.pth` files point at the main checkout. A test run from a worktree imports the main checkout's source, so a change made in a worktree is silently not exercised. Each agent therefore builds its own environment:

```bash
git worktree add ../wt-W1B -b refactor/W1B <base-commit>
cd ../wt-W1B && uv sync --frozen
.venv/bin/python -c "import tradex_domain, pathlib; p = pathlib.Path(tradex_domain.__file__).resolve(); assert str(pathlib.Path.cwd()) in str(p), p"
```

The last line must pass before the first test run. If it fails, stop.

**Per-workstream loop.**
1. Expand this plan's tasks into red/green steps (`<WS>.md`).
2. For each task: write the failing test, see it fail, implement, see it pass, commit.
3. Before hand-off, all of these pass in the worktree:

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py <WS> <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest <owned test paths> tests/golden -q -m "not live"
```

4. Fresh reviewer reads the diff against this plan's Interfaces block for the workstream.

**Integrator, between waves (serial).** Merge the wave's branches in the order listed in §4. Edit the wiring files only the integrator owns (`pyproject.toml`, `uv.lock`, `conftest.py`, `interfaces/.../fastapi_app.py`, `interfaces/.../cli.py`, `.github/`, root `tests/`). Run the full suite and the golden-day hashes. Regenerate the manifest (`manifest.py --check`) after any move or delete. Tag `refactor-wave-N`.

**New files.** A workstream may create files inside directories it owns. A new route or CLI module is created by its workstream and registered by the integrator.

**Stop conditions.** A golden hash changes without a listed reason; an import contract fails; a task needs a file another workstream owns in the same wave. Report to the integrator; do not work around it.

## 3. File ownership — every tracked file

`file-manifest.csv` (beside this plan) lists all 2,144 files (tracked and untracked) with the workstreams allowed to change each one, in order, its final action, checked target path, target layer and a note. It is generated by `manifest.py`; `manifest.py --check` fails on an unassigned file, on two owners of one file in the same wave, or on two files with one target. Result at writing: 0 of each. The check is by file ownership, not by import (see corrections.md). `dir-summary.md` is the same data at directory depth 3. The table below is the original rule-level summary; where it differs from the CSV, the CSV is right.

Final actions: 1,699 modify · 70 move · 257 delete · 118 untouched. (Regenerated after Part 2: W5C dropped per D9, `httputil/` untouched per D10.)

| Top-level area | Files | Owners in order | Final action |
|---|---|---|---|
| `domain/` | 59 | W1A (`events.py`), W2A | modify |
| `config/` | 15 | W1A (`env.py`), W2D | modify |
| `execution/` | 42 | W1A, W2D (`risk.py`), W5B | modify |
| `brokers/` | 119 | W1D, W5B | modify |
| `market_data/` | 40 | W1B, W3B | modify |
| `analytics/` | 149 | W2B, W4C | modify |
| `strategy/` | 44 | W2C, W5B | modify |
| `reactive/` | 9 | W5B | modify |
| `observability/` | 10 | W5A | modify |
| `application/` | 6 | W3A, W4B | modify |
| `replay/` | 19 | W3A | modify |
| `runtime/` | 38 | W1A (`startup.py`), W3A, W3B (6 feed files), W3C (3 lifecycle files), W5B | modify / move |
| `interfaces/` | 73 | W1E, W3D (`stream*.py`, contracts), W4A, W4D (`agent/`), INT (`fastapi_app.py`, `cli.py`); `auth/` untouched per D10 | modify / delete |
| `gateway/` | 84 | W3B (feed, history, router), W4F (service shell) | move / delete |
| `httputil/` | 4 | — (D10: stays; untouched core auth imports `tradex_http`) | untouched |
| `services/duckdb-analytics/` | 23 | W4D | modify |
| `vibe-trading/backend/` | 108 | W1C, W4F | delete |
| `vibe-trading/frontend/` | 261 | W4E | modify (3 math files deleted) |
| `vibe-trading/shared/` | 6 | W4A, W4E | modify |
| `vibe-trading/` other | 45 | W4F; `public/` untouched | modify |
| `trading/tests/` | 571 | package owner (W5C dropped per D9: tests stay where they are) | modify |
| `trading/scripts/`, 5 root lake scripts | 19 | W1B | delete |
| `tests/` (root guards) | 32 | INT; `tests/domain` W2A | modify |
| `docs/`, `README.md`, `CLAUDE.md` | 162 | W5D | modify |
| `pyproject.toml`, `uv.lock`, `conftest.py`, `.github/`, baselines | 8 | INT | modify |
| `deploy/`, `benchmarks/`, `Dependencies/`, `data/`, agent-tool folders | 96 | — | untouched |

## 4. Dependency graph and waves

```mermaid
graph TD
  P[L0 land the tree, preconditions] --> W0[W0 Oracle: golden days, fixtures]
  P --> W0V[W0V Verify leads, read-only]
  W0V --> W1D
  W0V --> W1E
  W0 --> W1A[W1A Execution safety]
  W0 --> W1B[W1B Lake single writer]
  W0 --> W1C[W1C Desk safety in Node]
  W0 --> W1D[W1D Broker adapters]
  W0 --> W1E[W1E Route correctness]
  W1A --> W2A[W2A Domain types and ports]
  W1D --> W2A
  W1E --> W2A
  W2A --> W2B[W2B Incremental indicators]
  W2A --> W2C[W2C Typed bracket in strategies]
  W2A --> W2D[W2D Risk limits]
  W2B --> W3A[W3A build_pipeline and drivers]
  W2C --> W3A
  W2D --> W3A
  W1B --> W3B[W3B One feed, one history]
  W3B --> W3A
  W2A --> W3B
  W3A --> W3C[W3C Trading-day lifecycle]
  W3B --> W3C
  W3A --> W3D[W3D Event envelope and stream]
  W3B --> W3D
  W5B --> W3E[W3E Fast set-wise screen, wave 6]
  W5B --> W3F[W3F Shards and feature cache, wave 6]
  W5B --> W3G[W3G Modelled-depth fills, wave 6]
  W5B --> AI[AI tier tasks, wave 6]
  W5B --> W6A[W6A Derivatives, own sub-plan]
  W3D --> W4A[W4A Contracts and generated client]
  W1C --> W4B[W4B Desk in Python]
  W3A --> W4B
  W2B --> W4C[W4C Options math in Python]
  W3A --> W4D[W4D One agent runtime]
  W4A --> W4E[W4E UI as projection]
  W4B --> W4E
  W4C --> W4E
  W4D --> W4E
  W4E --> W4F[W4F Delete Node backend, gateway shell; core auth stays per D10]
  W4F --> W5A[W5A Observability]
  W4F --> W5B[W5B Broad-handler ratchet]
  W4F --> W5D[W5D Docs]
```

| Wave | Runs in parallel | Agents | Merge order | Gate to leave the wave |
|---|---|---|---|---|
| 0 | W0, W0V | 2 | — | Golden days produce the same hash on two runs and after a process restart |
| 1 | W1A, W1B, W1C, W1D, W1E | 5 | W1D, W1A, W1B, W1E, W1C | Each §1 correctness item has a test that failed before and passes now; golden hashes unchanged except listed reasons |
| 2a | W2A | 1 | — | Full suite green; ports importable; old names kept as aliases, each removed by the wave owning its callers (R9) |
| 2b | W2B, W2C, W2D | 3 | W2D, W2B, W2C | Every indicator *used by a registered strategy, a `StrategySpec` condition or the chart default set*: fold equals golden; hard ones adapter-only; `test_every_configured_limit_reaches_risk_manager` (R8/R9) |
| 3a | W3B | 1 | — | One feed owner; stale feed still blocks entries; one session per broker |
| 3b | W3A | 1 | — | Backtest equals replay on stored bars; one construction site for the engines |
| 3c | W3C, W3D | 2 | W3C, W3D | Taped paper day replays to the same journal hash; restart mid-day passes; cancels and reductions legal in every day state |
| 4a | W4A, W4B, W4C, W4D | 4 | W4C, W4B, W4D, W4A | Python desk and options outputs equal the W0 fixtures (or a ruled difference); schema snapshot committed |
| 4b | W4E | 1 | — | UI runs against a recorded stream with no backend; lint finds no arithmetic on price or quantity |
| 4c | W4F | 1 | — | Suite green with the Node backend and gateway shell removed; core auth retained untouched per D10; loopback assert holds in every mode |
| 5 | W5A, W5B, W5D | 3 | W5B, W5A, W5D | Stage latencies recorded on a golden day; broad-handler count lower than at W0 |
| 6 | W3E, W3F, W3G, AI tier (§0.5), W6A | 4 | — | Set-wise screen equals pipeline stage; sharded hash equals single process; own sub-plans. W6B deferred |

Longest path: W0 → W1 → W2A → W2B → W3B → W3A → W3D → W4A → W4E → W4F → W5 (eleven serial steps). Peak parallelism is five agents (waves 1 and 3c). The 0-overlap check is by file ownership only; see corrections.md.

Why some things are serial: W2A changes types every package imports, so it runs alone. W4E consumes four interfaces at once. W4F deletes what W4E still reads until it lands.

## 5. Workstreams

Each workstream's tasks are its block here plus its rows in §0.3. Each workstream lists the files it owns (see the manifest for the leaf-level list), what it consumes and produces, its tasks, and the tests that prove it. Signatures are the contract between agents; do not rename them without the integrator.

### W0 — Oracle: golden days and parity fixtures (wave 0)

**Files:** create `tests/golden/harness.py`, `tests/golden/days/*.json`, `tests/golden/test_determinism.py`, `tests/golden/fixtures/ts_parity/*.json`, `vibe-trading/backend/__tests__/captureParityFixtures.test.ts`.

**Produces:**
- `run_golden_day(day: str, *, driver: Literal["backtest", "replay", "paper"]) -> JournalDigest`
- `JournalDigest(sha256: str, events: int)` — hash over the ordered journal, serialized canonically.
- Fixtures: `fees.json`, `sizing.json`, `gates.json`, `indicators.json`, `options.json` — inputs and current TypeScript outputs.

- [ ] **T1** Six golden days as candle files: trend, gap through stop, circuit, half day, feed drop, restart mid-day. Use the existing E2E seeding helper (`trading/scripts/seed_e2e_datalake.py`) as the generator.
- [ ] **T2** `run_golden_day` on today's backtest path with a run-scoped event store. Test `test_same_day_same_hash_twice` and `test_hash_survives_process_restart`.
- [ ] **T3** Capture TypeScript outputs for `priceRoundTrip`, `calculateNseIntradayCharges`, `calculatePositionPlan`, `evaluateCandidateFilters`, `sessionVwap`, `wilderAtr`, `olsBeta`, and the Black–Scholes functions over a fixed input table. Record where the two fee models disagree in `fees.json` under `"known_disagreements"`.
- [ ] **T4** Startup assertion: the API refuses a non-loopback bind. Test `test_refuses_non_loopback_bind`.

### W1A — Execution safety (wave 1)

**Files:** `execution/**`, `domain/src/tradex_domain/events.py`, `config/src/tradex_config/env.py`, `runtime/src/tradex_runtime/startup.py`, `trading/tests/execution/**`.

**Produces:**
- Events `KillSwitchTripped(reason, at)`, `KillSwitchReset(at)`, `LiveOrdersArmed(at)`, `LiveOrdersDisarmed(at)`.
- `ExecutionEngine.orders_allowed() -> OrderGate` where `OrderGate(allowed: bool, reason: str | None)`.
- `default_persistence_path(mode: str, broker: str) -> Path` — a path in every mode.
- `JournalUnavailable(SDKError)`.

- [ ] **T1** Journal on in every mode. Test `test_paper_boot_has_event_store`.
- [ ] **T2** Kill switch as events, rebuilt on boot. Test `test_kill_switch_survives_restart`.
- [ ] **T3** Append failure on the unknown-outcome path stops entry (Review Focus 2). Test `test_append_failure_on_unknown_outcome_stops_entry`.
- [ ] **T4** One live-orders gate, in the engine. Test `test_orders_allowed_is_false_when_disarmed_or_tripped`.

### W1B — Lake single writer (wave 1)

**Files:** `market_data/**`, `trading/scripts/**`, the five root lake scripts, `trading/tests/datalake/**`, `trading/tests/scripts/**`; create `interfaces/src/tradex_interfaces/cli_lake.py`.

**Produces:**
- `lake_lock(root: Path)` — cross-process and re-entrant; taken inside `ParquetStorage.upsert` and `SyncService.converge`.
- `datalake_root() -> Path` — the only resolver, evaluated at call time.
- `LakeWriter.clean_phantom(symbols: Sequence[str] | None) -> CleanReport`, `LakeWriter.rename_symbol(old: str, new: str) -> RenameReport`, `LakeWriter.reconcile(symbols, *, apply: bool) -> ReconcileReport`.
- `SyncService(..., broker_name: str)` — limits come from the adapter named.

- [ ] **T1** Lock inside the writer (Review Focus 5). Tests `test_upsert_takes_lake_lock`, `test_concurrent_writer_and_reader_see_whole_partitions`.
- [ ] **T2** One root resolver; delete the cwd-relative `'data'` defaults. Test `test_root_follows_env_set_after_import`.
- [ ] **T3** Clean, rename, reconcile, backfill as `LakeWriter` operations exposed through `cli_lake.py`; delete the scripts.
- [ ] **T4** Budget expiry and rate-gate timeout reported as failed symbols. Test `test_budget_expiry_reports_failed_not_skipped`.
- [ ] **T5** Guard `tests/test_single_lake_writer.py` (integrator adds): parquet write calls exist only in `parquet_storage.py` and `fundamentals/store.py`.

### W1C — Desk safety in the Node service (wave 1, interim)

**Files:** `vibe-trading/backend/**`.

This code is deleted in W4F. The fixes land now because real orders pass through it until then.

- [ ] **T1** Confirm rechecks gates and price; reject on drift (Review Focus 4). Test `confirm rechecks gates and price`.
- [ ] **T2** `PUT /api/intraday/state` accepts intents only; computed fields are ignored. Test `client cannot set restrictions or plan`.
- [ ] **T3** One confirm path; the second route calls it. Test `orders confirm route marks the candidate active`.
- [ ] **T4** Empty default state, not the demo scenario. An active trade is never demoted on hydration.
- [ ] **T5** One fee model in `calculatePositionPlan` (`priceRoundTrip`); invalid symbol or strategy returns 400; missing volatility and regime are `null`.
- [ ] **T6** Circuit-prone mapping: write the test from known symbols first, then fix or confirm the mapping.

### W1D — Broker adapters (wave 1)

**Files:** `brokers/**`, `trading/tests/contracts/**`, `trading/tests/sdk/**`.

**Produces:**
- `StreamBackendMissing(SDKError)` raised by `subscribe_quotes` / `subscribe_depth`.
- `BaseBroker.limits -> BrokerIntradayLimits`.
- `brokers/tests/contract/test_adapter_contract.py`, parametrized over `["dhan", "upstox", "paper"]`.

- [ ] **T1** Raise when no socket backend is bound (Review Focus 3). Test `test_subscribe_without_backend_raises`.
- [ ] **T2** Lift the repeated adapter methods (`subscribe_quotes`, `unsubscribe`, `unsubscribe_instruments`, `from_fetch` skeleton) into `BaseBroker`.
- [ ] **T3** Shared contract suite from recorded fixtures: order lifecycle, rejection mapping, partial fill, token expiry and one replay, rate-limit response, reconnect and resubscribe.
- [ ] **T4** Delete `ReconnectingStreamBackend`; start or delete `TokenRefreshScheduler` (decide in the task plan and state why).
- [ ] ~~T5~~ Removed (corrections.md).

### W1E — Route correctness (wave 1)

**Files:** `interfaces/**` except `fastapi_app.py`, `cli.py`, `agent/` (other than `agent/tools.py`), `auth/`, `routes/stream*.py`, `models.py`; `trading/tests/interface/**`.

**Produces:**
- `BacktestConfig` (typed) in `contracts.py`; `run_backtest(strategy, candles, config: BacktestConfig)` with costs and risk on by default.
- One strategy registry: `tradex_strategy.extensions.all_definitions()` used by chart and agent paths.

- [ ] **T1** Bracket route maps key-reuse mismatch to 409. Test `test_bracket_key_reuse_is_409`.
- [ ] **T2** Modify resolves the instrument exactly or rejects. Test `test_modify_rejects_ambiguous_symbol`.
- [ ] **T3** Backtest with no bars is an error, not 200 with empty metrics. Test `test_backtest_without_bars_is_404`.
- [ ] **T4** One backtest entry with typed config; unknown keys rejected. Test `test_agent_backtest_applies_costs_by_default`.
- [ ] **T5** Socket snapshot no longer writes paper quotes — tracked for W3D; here only add the failing-test marker and the issue note.

### W2A — Domain types and ports (wave 2a, alone)

**Files:** `domain/**`, `tests/domain/**`.

**Produces (exact names):**
- `Bracket(stop: Price, target: Price, trail: Price | None)` — stop and target are a pair (corrections C3)
- `Signal.bracket: Bracket | None`, `Signal.strategy_id`, `Signal.candle_ts` (old `metadata` price keys still read for one wave, with a deprecation test).
- `Candle.closed: bool`, `Candle.session_date: date`
- `Trade` (round trip) in `tradex_domain.trades`; `pair_round_trips(fills) -> list[Trade]`
- `RiskLimits` (frozen), `TradingDay`, `DayState` (`PRE_OPEN`, `OPEN`, `CLOSING`, `CLOSED`, `RECONCILED`), `KillState`
- Ports in `tradex_domain.ports`: `Clock`, `MarketDataPort`, `BrokerOrdersPort`, `JournalPort`, `LakePort`, `EventSource`
- Clocks: `LiveClock`, `SimClock`, `ReplayClock` only.

- [ ] **T1** Add the types and ports with tests; nothing else changes.
- [ ] **T2** Property tests: position equals fold of fills; `pair_round_trips` conserves quantity and PnL net of fees.
- [ ] **T3** Remove `SystemClock`; leave `FakeClock` for W3A (it lives in `replay/`).

### W2B — Incremental indicators (wave 2b)

**Files:** `analytics/**`, `trading/tests/analytics/**`.

**Consumes:** `Candle` (W2A). **Produces:**
- `Indicator` protocol: `warmup: int`, `update(c: Candle) -> IndicatorValue | None`, `snapshot() -> bytes`, `restore(state: bytes) -> None`
- `build_indicator(spec: IndicatorSpec) -> Indicator`; `fold(indicator: Indicator, candles: Iterable[Candle]) -> list[IndicatorValue | None]`
- One `IndicatorSpec` (in `registry.py`).

- [ ] **T1** Equivalence harness: for every registered indicator, `fold(build_indicator(spec), candles)` equals the golden fixture. Start red for indicators with no incremental form.
- [ ] **T2** Implement incremental forms until the harness is green; list any indicator that cannot be incremental and keep a bounded-window fallback for it.
- [ ] **T3** Snapshot/restore mid-series gives the same tail. Property test.
- [ ] **T4** Delete the duplicate spec class and the version-keyed recompute path once strategies read from the pipeline (after W3A; leave a marker test).

### W2C — Typed bracket in strategies (wave 2b)

**Files:** `strategy/**`, `trading/tests/strategy/**`.

- [ ] **T1** `protective_request()` reads `Signal.bracket`. Test `test_protective_request_uses_bracket`.
- [ ] **T2** Strategies that declare levels emit `bracket`; the other nine keep their behaviour unless decision D3 says otherwise (corrections C4). One table-driven fixture per strategy.
- [ ] **T3** Write a `StrategyDefinition` for every strategy the chart and agent offer (only `sma_cross` has one today).

### W2D — Risk limits (wave 2b)

**Files:** `config/**`, `execution/src/tradex_execution/risk.py`, `trading/tests/execution/**` (risk tests only).

- [ ] **T1** `load_risk_limits(env: Mapping[str, str]) -> RiskLimits`. No defaults: a missing limit refuses boot, as today (corrections C5).
- [ ] **T2** `RiskManager` takes `RiskLimits`. Property test: no approval above any limit.

### W3A — `build_pipeline` and drivers (wave 3b)

**Files:** `runtime/**` except the feed and lifecycle files, `replay/**`, `application/**`, `trading/tests/{replay,parity,runtime,application}/**`.

**Consumes:** W2A ports, W2B indicators, W2C strategies, W2D limits, W1A journal.
**Produces:**
- `build_pipeline(*, source: EventSource, clock: Clock, fill_source: FillSource, journal: JournalPort, limits: RiskLimits, strategies: Sequence[StrategyBinding]) -> Pipeline` in `runtime/src/tradex_runtime/pipeline.py`
- `Pipeline.step(event) -> list[DomainEvent]`, `Pipeline.run() -> None`, `Pipeline.snapshot() -> bytes`, `Pipeline.restore(state: bytes) -> None`
- `tradex_replay.drivers.run_backtest(pipeline) -> BacktestResult`
- `tradex_replay.drivers.ReplayRun(run_id: str)` with `play()`, `pause()`, `set_speed(x: float)`, `seek(ts: datetime)`

- [ ] **T1** `build_pipeline` wired from the parts `startup.py` and `backtest.py` build today. Test `test_backtest_and_paper_use_same_pipeline_object_graph`.
- [ ] **T2** Backtest as a driver. Golden hashes equal W0's.
- [ ] **T3** Replay as a driver in its own run; seek = restore snapshot and fold forward. Tests `test_replay_equals_backtest_on_stored_bars`, `test_replay_does_not_block_live_orders`.
- [ ] **T4** Delete `FakeClock`, the process-wide replay guard, and the second wiring in `backtest.py`.
- [ ] **T5** Guard (integrator adds): `ReactiveStrategyEngine(` is constructed in `pipeline.py` only.

### W3B — One feed, one history (wave 3a)

**Files:** `gateway/src/**` except the service shell, `gateway/tests/**`, `market_data/**`, six runtime feed files, `trading/tests/datalake/**`.

**Consumes:** `MarketDataPort` (W2A), `lake_lock` (W1B).
**Produces:**
- `tradex_market_data.feed.FeedService` — `subscribe(instruments, sink) -> Subscription`, `health() -> FeedHealth`
- `tradex_market_data.history.HistoryService.history(instrument, timeframe, start, end, *, source: Literal["auto", "lake", "broker"] = "auto") -> HistoricalSeries`

- [ ] **T1** Move the gateway's hub, router, connection manager and history service into `market_data/feed/` and `market_data/history.py` with their tests.
- [ ] **T2** Core consumes `FeedService`; `runtime/market_feed.py` merges into it. The runtime `FeedSupervisor` is the order gate: it moves to `feed/readiness.py` and is renamed, never deleted (corrections C1).
- [ ] **T3** Stale feed blocks entries (Review Focus 3). Test `test_stale_feed_blocks_entries`.
- [ ] **T4** Measure tick-to-bus latency before and after on a recorded tape; record both in the task plan. If it worsens, stop and report.

### W3C — Trading-day lifecycle (wave 3c)

**Files:** `runtime/src/tradex_runtime/{session_close,master_lifecycle,reconciliation_monitor}.py`; create `runtime/src/tradex_runtime/day.py`.

- [ ] **T1** `TradingDayMachine.advance(to: DayState) -> DayEvent`; a failed precondition raises `DayTransitionBlocked` and holds the state.
- [ ] **T2** Monitors become tasks owned by the machine.
- [ ] **T3** Restart mid-day (Review Focus 1). Test `test_restart_mid_day_rebuilds_state`.

### W3D — Event envelope and stream (wave 3c)

**Files:** `interfaces/.../routes/stream.py`, `stream_indicators.py`, `contracts.py`, `models.py`, `fastapi_app.py` (with the integrator).

**Produces:**
- `Envelope(v: int, stream: str, seq: int, type: EventType, ts_event: datetime, ts_emit: datetime, source: Literal["live", "paper", "replay", "backtest"], payload: dict)`
- Socket `/stream?stream=<id>&from_seq=<n>`; `GET /snapshot?stream=<id>`
- Replay commands as REST: `POST /runs`, `POST /runs/{id}/clock`.

- [ ] **T1** Split `stream.py` into connection, subscription registry and serializer.
- [ ] **T2** Same envelope for live and replay. Test `test_replay_and_live_streams_validate_against_one_schema`.
- [ ] **T3** Snapshot plus resume from sequence; a gap forces a re-snapshot. Test `test_resume_from_seq_has_no_gap`.
- [ ] **T4** Snapshot is read-only. Test `test_snapshot_does_not_write_quotes`.

### W4A — Contracts and generated client (wave 4a)

**Files:** `interfaces/**` (routes, contracts), `vibe-trading/shared/**`.

- [ ] **T1** Response model on every route; delete the 13 unused models or use them. Guard: no route returns a bare dict.
- [ ] **T2** `python -m tradex_interfaces.export_schema` writes `contracts/schema.json`; committed. Test `test_schema_snapshot_matches`.
- [ ] **T3** Generate `vibe-trading/shared/generated/api.ts` from the schema (needs P4).
- [ ] **T4** One error shape: `code`, `message`, `correlation_id`.

### W4B — Desk in Python (wave 4a)

**Files:** `application/**` — create `application/src/tradex_application/desk/`.

**Produces:**
- `plan_position(candidate: Candidate, limits: RiskLimits) -> PositionPlan`
- `evaluate_gates(candidate: Candidate, market: MarketView) -> GateResult`
- `propose(candidate_id: str) -> Proposal`; `confirm(proposal_id: str) -> OrderReceipt`

- [ ] **T1** Port sizing and gates against `sizing.json` and `gates.json`; fees from `fees.py`. Each difference from the fixture is fixed or ruled on in writing.
- [ ] **T2** Proposals as journal events with expiry.
- [ ] **T3** Confirm rechecks (Review Focus 4). Test `test_confirm_rejects_on_drift`.

### W4C — Options math in Python (wave 4a)

**Files:** create `analytics/src/tradex_analytics/options/`.

- [ ] **T1** Black–Scholes price, Greeks and payoff against `options.json`. Property tests: put-call parity; delta bounds.

### W4D — One agent runtime (wave 4a)

**Files:** `interfaces/.../agent/**`, `services/duckdb-analytics/**`.

- [ ] **T1** Typed argument schema per tool; unknown keys rejected before any constructor. Test `test_tool_rejects_unknown_config_key`.
- [ ] **T2** Port the Node tools that have no core equivalent; `propose_order` calls `desk.propose` and cannot confirm.
- [ ] **T3** SQL checked by DuckDB's own statement parser on a read-only connection. Tests with multi-statement, comment-hidden and file-function inputs.
- [ ] **T4** One model port; a rejected tool call is an error, never a silent model swap.

### W4E — UI as projection (wave 4b)

**Files:** `vibe-trading/frontend/**`, `vibe-trading/shared/**`.

- [ ] **T1** One client (generated) and one stream connection; delete the raw fetches.
- [ ] **T2** `reduce(state, envelope)` per stream; tests replay a recorded stream.
- [ ] **T3** Delete `lib/indicators.ts` and `lib/tearsheet.ts`; remove the browser math listed in corrections C7; `lib/intradayEdge.ts` is the API client and stays until T9 replaces it.
- [ ] **T4** Browser storage holds theme and layout only.
- [ ] **T5** Lint: no arithmetic on price or quantity fields; no hand-declared wire types.
- [ ] **T6** Replay controls send clock commands with a run id and use the live reducer.

### W4F — Deletions (wave 4c)

**Files:** `vibe-trading/backend/**`, `vibe-trading/server.ts`, gateway service shell. (`httputil/**` and `interfaces/.../auth/**` are **not** deleted: D10 leaves core auth in place, unconfigured; gateway auth goes with the gateway shell.)

- [ ] **T1** The Python app serves the built UI.
- [ ] **T2** Delete the Node backend and the gateway service shell (incl. gateway auth). Integrator removes those packages from `pyproject.toml`, the import contracts and CI. Core auth and `httputil` stay.
- [ ] **T3** Extend `tests/test_removed_surfaces.py` (integrator) to hold the deletions.

### W5A–W5D — Performance, handlers, test layout, docs (wave 5)

- [ ] **W5A** (`observability/**`): per-stage latency histograms and counters for dropped frames, rejected stages, journal lag; budget asserted on a golden day.
- [ ] **W5B** (package `src/` trees, ratchet scripts): `scripts/broad_handler_ratchet.py` modelled on `ruff_ratchet.py`; clear the order path first (`engine.py`, `stream` modules, `pipeline.py`).
- **W5C dropped (D9):** moving 571 test files beside their packages is churn with known breakage and no trading benefit. Tests stay under `trading/tests/`; only tests of deleted modules are removed, by the deleting workstream via the integrator.
- [ ] **W5D** (`docs/**`, `README.md`, `CLAUDE.md`): rewrite to the new structure; every path in `CLAUDE.md` checked with `git grep`.

## 6. Self-review notes

- **Spec coverage.** §1 correctness items 1–15 map to W1A (7, 8, 9), W1B (13, 14), W1C (1–6, 11, 12), W1D (15), W1E (10, 11). §2 → W2A. §3 → all, enforced by import contracts and W4E lint. §4 → W2B, W3A. §5 → W4E. §6 → W1D, W3B, W3C, W4B, W4D, W4F. §7 → W3D, W4A. §8 → W0 and each workstream's tests. §9 → waves. §10 rules → Global Constraints.
- **Not expanded here.** Red/green steps per task are written by each workstream lead (see Scope decision). This document fixes ownership, order, interfaces and proofs.
- **Assumptions to prove early.** W2B T1 (every indicator has an incremental form) and W3B T4 (shared process does not slow the order path) each have a stop-and-report step.
- **Manifest rules are path-prefix rules**, not a reading of each file. A workstream that finds it needs a file it does not own reports it; the integrator changes `manifest.py` and re-runs `--check`.
