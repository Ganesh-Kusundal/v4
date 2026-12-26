# Zero-Drift Execution Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate every execution ordering, bracket-protection, warmup, restart-recovery, and lifecycle divergence between Backtest, Replay, Paper (`slippage_model` and `book_matching`), and Live modes—without modifying or migrating existing strategy implementations.

**Architecture:** Unify pull (`Pipeline.step`) and push (Paper/Live bar delivery) onto one deterministic per-event execution sequence owned by `Pipeline`; move `AnalyticsRuntime.ingest` to the pipeline boundary so paused strategies never starve indicators; make `ProtectiveExitModel` capability-driven, strategy-scoped, and recoverable from the SQLite event journal; make `TradingSession` own and cleanly close `Pipeline`; and prove parity with one true end-to-end 4-mode golden tape test suite wired through `startup.boot()` (no manual second `ReactiveStrategyEngine`).

**Tech Stack:** Python 3.13, `pytest`, SQLite event journal (`tradex_execution`), `tradex_application`, `tradex_strategy`, `tradex_replay`, `tradex_runtime`.

**Spec:** Derived from the 2026-12-18 architectural flow audit in this session; preserves all existing contracts (`trading/tests/contracts/test_ac22_single_path_to_venue.py`, `trading/tests/contracts/test_extension_contracts.py`, `trading/tests/contracts/test_strategy_parity_gate.py`).

## Global Constraints

- Do **not** modify or migrate any existing strategy classes under `strategy/src/tradex_strategy/extensions/strategies/`.
- Preserve AC-22: `ExecutionEngine.submit()` remains the sole order intake path; the bus never accepts order commands.
- Preserve leaf import boundaries: `tradex_strategy` extensions never import `tradex_execution`, `tradex_brokers`, `tradex_runtime`, or `tradex_interfaces`.
- Preserve `build_pipeline()` as the single construction site for `ReactiveStrategyEngine` (`application/tests/test_pipeline.py` guard).
- Every Python test command runs with `.venv/bin/pytest`.

## Review Focus

1. **Post-boot strategy registration ordering:** A strategy registered after `build_pipeline()` (e.g. `TradingSession.paper()` with `wire_strategies=False`) must still see each `Candle` *before* `ProtectiveExitModel.maybe_exit()` runs — pinned in Task 1.
2. **Paused strategies starving indicators:** When every registered strategy is paused for 5 bars and then resumed, `AnalyticsRuntime` must still contain all 5 bars with zero missing-bar drift — pinned in Task 2.
3. **Mixed `Quote`/`Fill` events inside warmup slice:** `Quote` and `Fill` events occurring before `warmup_count` must never emit orders, mutate cash/positions, or leave non-zero `_bar_count` after `end_warmup()` — pinned in Task 3.
4. **Paper `book_matching` + Paper crash/restart with open brackets:** `PaperBookFillSource` must trigger bracket stops/targets identically to `SimulatedFillSource`, and rebooting a Paper session from its SQLite journal must restore open brackets so stops still fire — pinned in Task 4.
5. **Live restart with pre-existing open order + `fees_enabled=False`:** `LiveFillBridge` must match broker WS fills for orders recovered from SQLite prior to boot, and `AppConfig(execution=ExecutionConfig(fees_enabled=False))` must not silently charge fees — pinned in Task 5.

## File Structure

- Modify: `application/src/tradex_application/pipeline.py` — Unified deterministic `Pipeline.step()` + push-mode routing (`record_backtest_fills: bool = True`), boundary-level `analytics.ingest`, complete warmup gating & reset, capability-gated `ProtectiveExitModel`, and recording-bridge `strategy_id` preservation.
- Modify: `strategy/src/tradex_strategy/core/engine.py` — Allow external boundary-driven `analytics.ingest` (skip duplicate ingest), add `reset_warmup_state()`, prune `_signal_reasons` on fill/cancel/reject.
- Modify: `execution/src/tradex_execution/fill_sources.py` — Declare `manages_brackets_on_venue: bool` on `FillSource` implementations; key `ProtectiveExitModel._active_brackets` by `(strategy_id, inst_id)`, stamp `strategy_id` on protective exit requests, remove single-lot-per-bar throttle / preserve trailing ratchet on sibling lots, prune `_order_legs` on terminal fill/cancel, add `recover_from_events(events)`.
- Modify: `runtime/src/tradex_runtime/paper_book_fill_source.py` — Declare `manages_brackets_on_venue = False`.
- Modify: `runtime/src/tradex_runtime/startup.py` — Wire `BarAggregator` / feed delivery through `pipeline.step()` (or unified push hook), honor `cfg.execution.fees_enabled` and all `ExecutionKnobs` fields, hydrate `ProtectiveExitModel` & `LiveFillBridge` from recovered OMS state, pass `pipeline` to `TradingSession`.
- Modify: `runtime/src/tradex_runtime/session_impl.py` — Hold `self._pipeline` and call `pipeline.close()` in `TradingSession.stop()`.
- Modify: `runtime/src/tradex_runtime/live_fill_bridge.py` — Add `hydrate_from_orders(orders)` for recovered pre-restart orders and prune `_engine_order_index` on terminal `OrderFilled`.
- Modify: `replay/src/tradex_replay/drivers.py` — Respect `warmup_count` in `ReplayRun`.
- Create: `trading/tests/parity/test_four_mode_boot_parity.py` — True 4-mode golden tape parity suite (Backtest, ReplayRun, Paper `slippage_model`, Paper `book_matching`, Live mock broker + `LiveFillBridge`) with brackets, warmup, restart recovery, and multi-strategy isolation.

---

### Task 1: Unify Push & Pull Candle Dispatch Order in `Pipeline`

**Files:**
- Modify: `application/src/tradex_application/pipeline.py:223-395,591-646,688-992`
- Modify: `runtime/src/tradex_runtime/bar_aggregator.py` (inspect callback signature if needed; wire push sink via `startup.py`)
- Test: `application/tests/test_pipeline_push_pull_parity.py`

**Interfaces:**
- Consumes: `Pipeline.step(event, *, warmup=False)` (`application/src/tradex_application/pipeline.py`).
- Produces:
  - `Pipeline.push_candle(candle: Candle) -> list[DomainEvent]` (calls `self.step(candle)` under push mode, executing the identical `clock -> CA -> flush_remainder -> bus.publish(candle) -> protection.maybe_exit` sequence regardless of when strategies were registered).
  - `build_pipeline(..., record_backtest_state: bool = True)` — disables unbounded `recorded_fills` / `recorded_fill_objects` / `equity_curve_dec` accumulation in long-lived Paper/Live sessions when `False`.

- [ ] **Step 1: Write failing tests pinning identical Pull vs Push ordering (including post-registration strategies) and bounded recording**

Create `application/tests/test_pipeline_push_pull_parity.py`:
```python
def test_push_candle_matches_step_ordering_even_when_strategy_registered_after_build():
    # Build two pipelines (one stepped via pipeline.step(), one fed via pipeline.push_candle()).
    # Register a bracket-producing strategy AFTER build_pipeline() on both.
    # Feed 4 candles: entry bar, next_open fill bar, stop-hit bar, trailing bar.
    # Assert identical order log: [entry fill at bar 1 open, protective stop exit on bar 2],
    # and assert strategy.on_bar ran BEFORE protection.maybe_exit on every bar in both modes.

def test_record_backtest_state_false_keeps_recorded_fills_bounded():
    # Build pipeline with record_backtest_state=False, execute a fill and a rejection.
    # Assert pipeline.recorded_fills == [] and pipeline.recorded_fill_objects == [].
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest application/tests/test_pipeline_push_pull_parity.py -v`
Expected: FAIL (`AttributeError: 'Pipeline' object has no attribute 'push_candle'` and `TypeError` for `record_backtest_state`).

- [ ] **Step 3: Implement `Pipeline.push_candle`, `record_backtest_state`, and remove fragile `_on_candle_push` ordering**

In `application/src/tradex_application/pipeline.py`:
- Add `record_backtest_state: bool = True` to `build_pipeline()` and `Pipeline.__init__()`. Guard appends to `recorded_fills`, `recorded_fill_objects`, and `equity_curve_dec` (in `_on_fill`, `_on_rejected`, `_record_mtm`) on `self._record_backtest_state`.
- Add `Pipeline.push_candle(self, candle: Candle) -> list[DomainEvent]` that delegates directly to `self.step(candle)` so Pull and Push execute the exact same sequence (`_set_clock -> _apply_ca_for -> flush_remainder -> bus.publish -> protection.maybe_exit`).
- Keep `_on_candle_push` as a guarded fallback ONLY for legacy callers that publish `Candle` directly onto `bus` without calling `push_candle()`, and document `push_candle()` as the canonical push sink wired by `startup.py` in Task 5.
- Fix `_bridge_signal()` (`pipeline.py:540-569`) to pass `strategy_id=sid` into `protective_request(...)` and avoid permanently blinding other recording strategies in `_capture_recorded()` by tracking claimed signals per strategy (`self._claimed_strategy_ids`) instead of disabling the whole bridge globally.

- [ ] **Step 4: Run new and existing pipeline tests**

Run: `.venv/bin/pytest application/tests/test_pipeline_push_pull_parity.py application/tests/test_pipeline.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/pipeline.py application/tests/test_pipeline_push_pull_parity.py
git commit -m "fix(pipeline): unify push/pull candle ordering and bound live fill recording"
```

---

### Task 2: Boundary-Level `AnalyticsRuntime` Ingestion & Bounded Engine Tables

**Files:**
- Modify: `application/src/tradex_application/pipeline.py:604-630,858-875`
- Modify: `strategy/src/tradex_strategy/core/engine.py:210-220,375-425,685-720`
- Test: `strategy/tests/test_analytics_ingestion_paused_strategies.py`

**Interfaces:**
- Consumes: `AnalyticsRuntime.ingest(candle)` (`tradex_analytics.runtime`).
- Produces:
  - `Pipeline` exposes `self.analytics` and ingests every `Candle` into `self.analytics.ingest(candle)` at the start of `step(Candle)` (both warmup and active), passing `analytics_managed_externally=True` to `ReactiveStrategyEngine` so double-ingestion cannot happen.
  - `ReactiveStrategyEngine._signal_reasons` pruned when the corresponding `OrderFilled`, `OrderCancelled`, or `OrderRejected` arrives.

- [ ] **Step 1: Write failing tests for paused-strategy indicator continuity and `_signal_reasons` pruning**

Create `strategy/tests/test_analytics_ingestion_paused_strategies.py`:
```python
def test_analytics_runtime_stays_warm_while_all_strategies_paused():
    # Build pipeline with one strategy, feed 5 warmup/active bars, pause strategy for 5 bars,
    # resume strategy and feed bar 11.
    # Assert analytics view at bar 11 matches an uninterrupted 11-bar run with zero missing bars.

def test_signal_reasons_pruned_after_terminal_order_event():
    # Submit signal through ReactiveStrategyEngine -> ExecutionEngine fill.
    # Assert engine._signal_reasons is empty after OrderFilled/OrderCancelled/OrderRejected.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest strategy/tests/test_analytics_ingestion_paused_strategies.py -v`
Expected: FAIL (analytics misses the 5 paused bars; `_signal_reasons` retains entries).

- [ ] **Step 3: Move `analytics.ingest(candle)` to `Pipeline.step()` and prune `_signal_reasons`**

- In `strategy/src/tradex_strategy/core/engine.py`:
  - Add optional `analytics_managed_externally: bool = False` to `ReactiveStrategyEngine.__init__()`. When `True`, `_wrap_on_bar` skips `self._analytics.ingest(candle)` (still passes `context.analytics` view to strategies).
  - Prune `self._signal_reasons.pop(cid, None)` inside fill/cancel/reject handlers after recording/dispatching.
- In `application/src/tradex_application/pipeline.py`:
  - Store `self.analytics = analytics` on `Pipeline`, pass `analytics_managed_externally=True` to `ReactiveStrategyEngine(...)`, and call `self.analytics.ingest(event)` once per `Candle` inside `Pipeline.step()` before warmup/active dispatch (and in `_on_candle_push` fallback).

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest strategy/tests/test_analytics_ingestion_paused_strategies.py strategy/tests/test_strategy_engine.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/pipeline.py strategy/src/tradex_strategy/core/engine.py strategy/tests/test_analytics_ingestion_paused_strategies.py
git commit -m "fix(strategy): ingest analytics at pipeline boundary and prune signal reasons"
```

---

### Task 3: Close All Warmup Boundary Leaks (`Pipeline`, `ReactiveStrategyEngine`, `ReplayRun`)

**Files:**
- Modify: `application/src/tradex_application/pipeline.py:286-307,591-645`
- Modify: `strategy/src/tradex_strategy/core/engine.py:235-250`
- Modify: `replay/src/tradex_replay/drivers.py:298-382`
- Test: `replay/tests/test_warmup_boundary_parity.py`

**Interfaces:**
- Produces:
  - `ReactiveStrategyEngine.reset_warmup_state() -> None` (resets `_bar_count`, `_bar_count_by_instrument`, and clears any `_pending` orders accumulated during warmup).
  - `Pipeline.step(event, *, warmup=True)` suppresses order submission for `Quote` and `Fill` events as well as `Candle` events.
  - `ReplayRun` honors `getattr(data, "warmup_count", 0)` identically to `run_backtest()` (both on forward run and on `seek()`).

- [ ] **Step 1: Write failing warmup boundary tests**

Create `replay/tests/test_warmup_boundary_parity.py`:
```python
def test_quote_and_fill_events_during_warmup_emit_zero_orders():
    # Pass a quote-driven strategy (BuyAndHoldStrategy) with warmup_count=3 containing Quotes.
    # Run through pipeline.step(ev, warmup=True) + end_warmup(), then active bars.
    # Assert zero orders/fills occurred during warmup and bar_count starts at 0 post-warmup.

def test_replay_run_respects_warmup_count_identically_to_backtest():
    # Feed BacktestTape(warmup + window, warmup_count=len(warmup)) to both run_backtest()
    # and ReplayRun. Assert identical fills and final cash.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest replay/tests/test_warmup_boundary_parity.py -v`
Expected: FAIL (warmup quotes execute orders; `ReplayRun` trades during warmup bars).

- [ ] **Step 3: Implement warmup guards, `reset_warmup_state()`, and `ReplayRun` warmup support**

- In `strategy/src/tradex_strategy/core/engine.py`: add `reset_warmup_state(self) -> None` resetting `_bar_count = 0`, `_bar_count_by_instrument.clear()`, `_pending.clear()`.
- In `application/src/tradex_application/pipeline.py`:
  - In `Pipeline.step(event, *, warmup=False)`: gate `Quote` and `Fill` branches when `warmup=True` (for `Quote`, set clock and publish under `strategy_engine.begin_warmup()/end_warmup()` without recording/bridging; for `Fill`, ignore during warmup).
  - In `Pipeline.end_warmup()`: call `self.strategy_engine.reset_warmup_state()` and reset `self._bar_count_by_instrument.clear()`.
- In `replay/src/tradex_replay/drivers.py`: update `ReplayRun` to step `data[:warmup_count]` with `warmup=True` followed by `pipeline.end_warmup()` before stepping active events (including inside `seek()`).

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest replay/tests/test_warmup_boundary_parity.py replay/tests/test_drivers.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/pipeline.py strategy/src/tradex_strategy/core/engine.py replay/src/tradex_replay/drivers.py replay/tests/test_warmup_boundary_parity.py
git commit -m "fix(warmup): gate quote/fill warmup, reset counters, and support warmup in ReplayRun"
```

---

### Task 4: Capability-Driven, Strategy-Scoped, Recoverable `ProtectiveExitModel`

**Files:**
- Modify: `execution/src/tradex_execution/fill_sources.py:385-620,785-1266`
- Modify: `runtime/src/tradex_runtime/paper_book_fill_source.py:130-150`
- Modify: `application/src/tradex_application/pipeline.py:821-835`
- Test: `execution/tests/test_protective_exit_isolation_and_recovery.py`

**Interfaces:**
- Produces:
  - `FillSource` class attribute `manages_brackets_on_venue: bool`: `False` on `SimulatedFillSource`, `PaperFillSource`, `PaperBookFillSource`; `True` on `BrokerFillSource`.
  - `build_pipeline()` instantiates `ProtectiveExitModel` whenever `not getattr(fill_source, "manages_brackets_on_venue", False)` (fixing `PaperBookFillSource` silently losing stops/targets).
  - `OpenBracket.strategy_id: str | None`; `ProtectiveExitModel._active_brackets` keyed by `(strategy_id, inst_id)`; protective exit `OrderRequest` stamped with `strategy_id=lot.strategy_id`; trailing stops ratchet on all non-triggered lots even when another lot triggers on the same bar; `_order_legs` pruned once an order reaches terminal fill/cancel/reject.
  - `ProtectiveExitModel.recover_from_events(events: Iterable[DomainEvent]) -> int` — replays `OrderPlaced` / `OrderFilled` / `OrderCancelled` from the SQLite journal so Paper restarts keep every open stop/target/trail intact.

- [ ] **Step 1: Write failing tests for `PaperBookFillSource` brackets, multi-strategy isolation, and restart recovery**

Create `execution/tests/test_protective_exit_isolation_and_recovery.py`:
```python
def test_paper_book_fill_source_gets_protective_exit_model_in_pipeline():
    # Build pipeline with PaperBookFillSource, submit bracketed entry, step stop-hit candle.
    # Assert pipeline.protection is not None and stop exit executes.

def test_two_strategies_same_instrument_brackets_stay_isolated_and_attributed():
    # Two strategies open bracketed LONGs on RELIANCE with different stop prices.
    # Trigger strat_a stop only; assert strat_a exit fill carries strategy_id=="strat_a",
    # strat_b bracket remains open, and strat_b trailing stop still ratchets on that bar.

def test_protective_exit_model_recovers_open_brackets_from_journal_events():
    # Record OrderPlaced(stop=95, target=110) + OrderFilled into SQLiteEventStore.
    # Construct fresh ProtectiveExitModel, call recover_from_events(store.read_all()).
    # Feed candle hitting low=94; assert stop exit fires with original strategy_id.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest execution/tests/test_protective_exit_isolation_and_recovery.py -v`
Expected: FAIL (`pipeline.protection is None`; `strategy_id is None`; `recover_from_events` missing).

- [ ] **Step 3: Implement capability flag, `(strategy_id, inst_id)` keying, trailing ratchet fix, `_order_legs` pruning, and `recover_from_events()`**

- Set `manages_brackets_on_venue = False` on `SimulatedFillSource`, `PaperFillSource`, `PaperBookFillSource`, and `manages_brackets_on_venue = True` on `BrokerFillSource`.
- Update `build_pipeline()` (`pipeline.py:826`) to check `not getattr(fill_source, "manages_brackets_on_venue", False)`.
- In `ProtectiveExitModel`:
  - Add `strategy_id: str | None = None` to `OpenBracket`, key `_active_brackets` by `(strategy_id, inst_id)`, cap per-strategy position quantity (not account-wide blind cap), stamp `strategy_id=lot.strategy_id` on exit `OrderRequest`.
  - Allow all triggered lots across distinct `(strategy_id, inst_id)` keys to evaluate on the same bar, and always ratchet trailing stops on surviving lots.
  - Prune `_order_legs` when an order is fully filled/cancelled/rejected.
  - Implement `recover_from_events(events)` folding `OrderPlaced` -> `on_placed`, `OrderFilled` -> `on_fill`, `OrderCancelled` -> remove order legs.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest execution/tests/test_protective_exit_isolation_and_recovery.py trading/tests/parity/test_bracket_backtest_parity.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add execution/src/tradex_execution/fill_sources.py runtime/src/tradex_runtime/paper_book_fill_source.py application/src/tradex_application/pipeline.py execution/tests/test_protective_exit_isolation_and_recovery.py
git commit -m "fix(execution): capability-gate, isolate, and recover ProtectiveExitModel"
```

---

### Task 5: Fix `startup.py`, `TradingSession` Lifecycle, and `LiveFillBridge` Restart Hydration

**Files:**
- Modify: `runtime/src/tradex_runtime/startup.py:1191-1258,1551-1725,1880-1960`
- Modify: `runtime/src/tradex_runtime/session_impl.py:280-416`
- Modify: `runtime/src/tradex_runtime/live_fill_bridge.py:345-450`
- Test: `runtime/tests/test_boot_lifecycle_and_recovery.py`

**Interfaces:**
- Produces:
  - `LiveFillBridge.hydrate_from_orders(orders: Iterable[Order]) -> int` (populates `_engine_order_index` for active pre-restart orders) + prunes `_engine_order_index` on terminal `OrderFilled`.
  - `TradingSession` stores `self._pipeline` and calls `self._pipeline.close()` in `stop()`.
  - `startup._boot_tail()` passes `fees=fee_calculator or ZeroFeeCalculator()`, forwards all `ExecutionKnobs` fields from `cfg.execution`, passes `record_backtest_state=False` in Paper/Live, calls `pipeline.protection.recover_from_events(...)` after OMS recovery in Paper, calls `fill_bridge.hydrate_from_orders(cache.all_orders())` in Live, and routes `BarAggregator` closed candles through `pipeline.push_candle()`.

- [ ] **Step 1: Write failing tests for `fees_enabled=False`, `Pipeline.close()` on stop, and `LiveFillBridge` pre-restart order hydration**

Create `runtime/tests/test_boot_lifecycle_and_recovery.py`:
```python
def test_boot_honors_fees_enabled_false():
    # Boot PAPER session with ExecutionConfig(fees_enabled=False), execute one fill.
    # Assert session.engine.cash_snapshot().total_fees == Decimal("0").

def test_session_stop_closes_pipeline_and_disposes_strategy_engine():
    # Boot PAPER session with a strategy, call session.stop().
    # Assert strategy subscriptions are disposed and pipeline.close() ran.

def test_live_fill_bridge_hydrates_recovered_open_orders_and_prunes_on_fill():
    # Seed TradingCache with an active pre-restart Order(correlation_id=cid, order_id=oid).
    # Construct LiveFillBridge, call hydrate_from_orders(cache.all_orders()).
    # Assert cid in bridge.order_index; deliver FILLED broker update -> assert OrderFilled
    # resolves engine order_id and cid is pruned from bridge.order_index.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest runtime/tests/test_boot_lifecycle_and_recovery.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the `startup.py`, `session_impl.py`, and `live_fill_bridge.py` fixes**

- In `live_fill_bridge.py`: add `hydrate_from_orders(orders)` indexing active orders with non-null `correlation_id`, and subscribe to `OrderFilled` (or prune inside `_on_order` when `order.status == OrderStatus.FILLED`) to pop completed `cid` entries.
- In `session_impl.py`: accept `pipeline: Any = None` on `TradingSession`, expose `pipeline` property, and call `self._pipeline.close()` inside `stop()` before bus dispose.
- In `startup.py`:
  - Honor `fee_calculator` when `cfg.execution.fees_enabled` is `False` (use zero-fee calculator instead of hardcoded `FeeCalculator()`).
  - Pass `record_backtest_state=False` for `Mode.PAPER`/`Mode.LIVE`.
  - Forward all `ExecutionKnobs` fields present on `cfg.execution`.
  - After `_recover_oms_from_events()`, call `pipeline.protection.recover_from_events(recovered_events)` when `pipeline.protection is not None`, and `fill_bridge.hydrate_from_orders(engine.cache.all_orders())` when `fill_bridge is not None`.
  - Route `BarAggregator` closed candles into `pipeline.push_candle` so Paper/Live execute the exact Pull candle sequence.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest runtime/tests/test_boot_lifecycle_and_recovery.py runtime/tests/test_live_strategy_wiring.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add runtime/src/tradex_runtime/startup.py runtime/src/tradex_runtime/session_impl.py runtime/src/tradex_runtime/live_fill_bridge.py runtime/tests/test_boot_lifecycle_and_recovery.py
git commit -m "fix(runtime): own pipeline lifecycle, honor fee config, and hydrate recovery state"
```

---

### Task 6: True 4-Mode End-to-End Golden Tape Parity Gate

**Files:**
- Create: `trading/tests/parity/test_four_mode_boot_parity.py`

**Interfaces:**
- Consumes: `BacktestEngine`, `ReplayRun`, `startup.boot()` (Paper `slippage_model`, Paper `book_matching`, Live mock broker + `LiveFillBridge`), existing `BracketBreakoutStrategy` (unmodified).
- Produces: Executable CI parity gate proving zero execution drift across all 4 modes through the real production boot path (no hand-built second `ReactiveStrategyEngine`).

- [ ] **Step 1: Write the 4-mode golden tape parity test suite**

Create `trading/tests/parity/test_four_mode_boot_parity.py` with 3 tests:
```python
def test_four_modes_produce_identical_fills_with_brackets_and_warmup():
    # Shared deterministic 1m bar tape (warmup + entry + bracket stop + re-entry + target).
    # Run BracketBreakoutStrategy unmodified across:
    #   1. BacktestEngine
    #   2. ReplayRun (including mid-run seek() + resume)
    #   3. startup.boot(Mode.PAPER, fill_path="slippage_model") via pipeline.push_candle()
    #   4. startup.boot(Mode.PAPER, fill_path="book_matching", spread_bps=0) via pipeline.push_candle()
    #   5. startup.boot(Mode.LIVE) with deterministic MockBroker filling at bar open & bracket legs via LiveFillBridge
    # Assert identical list of (timestamp, instrument_id, side, qty, price, strategy_id),
    # identical final positions, and identical net cash across all 5 runs.

def test_paper_restart_preserves_open_bracket_parity_with_backtest():
    # Stop Paper session mid-position, reboot on same SQLite DB, finish tape.
    # Assert identical fills and final cash vs uninterrupted BacktestEngine run.

def test_multi_strategy_pause_resume_and_bracket_isolation_parity():
    # Run two strategies on RELIANCE; pause one mid-tape and resume.
    # Assert zero indicator drift and exact per-strategy fill/position attribution.
```

- [ ] **Step 2: Run the new parity suite + existing contract/parity suites**

Run: `.venv/bin/pytest trading/tests/parity/test_four_mode_boot_parity.py trading/tests/contracts/test_strategy_parity_gate.py trading/tests/contracts/test_ac22_single_path_to_venue.py trading/tests/contracts/test_extension_contracts.py -v`
Expected: PASS (0 failures, 0 skipped assertions).

- [ ] **Step 3: Commit**

```bash
git add trading/tests/parity/test_four_mode_boot_parity.py
git commit -m "test(parity): add true 4-mode boot parity gate with brackets and restart recovery"
```
