# Backtest/Live Parity Gaps Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the gaps that decide whether a backtest result can be trusted for live trading, and remove the dead strategy-registry code, without rebuilding the framework.

**Architecture:** The framework already has one pipeline for every mode (`build_pipeline` in `application/src/tradex_application/pipeline.py`), the same principle NautilusTrader uses. This plan keeps that. It pins the two places where backtest and live still drive that pipeline differently, replaces one parity test that proves nothing, and deletes code no production path reaches.

**Tech Stack:** Python 3.13, pytest, the workspace packages (`tradex_application`, `tradex_strategy`, `tradex_replay`, `tradex_runtime`, `tradex_execution`).

**Spec:** None. This plan implements the findings below, verified against the tree on 2026-12-15.

## Findings this plan rests on

1. `Pipeline.step()` (backtest) runs, per candle: set clock → corporate actions → bridge flush → `protection.flush_remainder` → publish to strategies → `protection.maybe_exit` → mark-to-market.
2. Paper and live never call `step()`. Candles arrive on the bus, and `Pipeline._on_candle_push` is subscribed *after* the strategies. So the live order is: strategies → set clock → corporate actions → `flush_remainder` → `maybe_exit`. The clock and corporate actions are applied after the strategy has already seen the bar, and mark-to-market is never recorded.
3. `trading/tests/parity/test_backtest_live_tape_parity.py` feeds both paths the same *bars*. Its docstring states it does not prove that a live path filling on *ticks* lands on the same price.
4. `runtime/tests/test_zero_parity_source_agnostic.py::test_bar_aggregator_is_single_entry_point` only asserts `hasattr(BarAggregator, "on_quote")`.
5. `tradex_strategy.registry` carries a decorator registry (`register_simple` and aliases) that no production code populates. Its only consumer is `EnvironmentFactory.create_with_strategy`, whose only caller is its own test.
6. Two classes are named `StrategyRegistry`: `tradex_strategy/registry.py` (runtime lifecycle, used by boot) and `tradex_strategy/core/signal_builder.py` (a module-private name→instance dict).
7. `trading/tests/parity/test_projection_is_api_contract.py` fails with 404 on `/positions` because uncommitted work in `interfaces/src/tradex_interfaces/routes/portfolio.py` replaced that route.

## Not in this plan

- **Wiring `ReplayRun` to a route.** It is tested but has no production caller. Wiring it is a feature decision, not a parity fix.
- **`BacktestEngine`.** It is a thin facade with live callers (`interfaces/.../agent/tools.py`, golden harness). Leave it.
- **The pipeline signal bridge.** `tests/golden/harness.py` depends on it.
- **Order-book matching, derivatives, other venues.**

## Global Constraints

- Do not construct `ReactiveStrategyEngine(` or `ExecutionEngine(` outside `build_pipeline` in `src/` (guarded by `application/tests/test_pipeline.py::test_one_construction_site`).
- The shared `.venv` is an editable install pointing at the main checkout. Run every test from the main checkout, never from a worktree (CLAUDE.md, standing lesson 1).
- Run trading tests as: `cd trading && PYTHONPATH=.. ../.venv/bin/python -m pytest <path> -q --rootdir .`
- Run package tests as: `.venv/bin/python -m pytest <package>/tests/<file> -q` from the repo root.
- Tests that boot a session read `.env.local`; they fail with `InsecureSecretFileError` inside a sandbox that hides it. That is not a code failure.
- When a module path or public name changes, `git grep` the docs and `CLAUDE.md` for the old name in the same commit (standing lesson 2).

## Review Focus

- A strategy that reads the clock inside `on_bar` in live mode: it must see the bar's own timestamp, as it does in a backtest (Task 2 pins this).
- A split whose ex-date is the current bar in live mode: the strategy must see the position already re-based (Task 2 pins this).
- A live order whose bar never closes because the feed stalls: the deferred `next_open` order must not fill at a stale price. Already governed by `pending_max_age_bars`; Task 3's test asserts the unfilled count is reported, not silent.
- A tape with a gap of several minutes between ticks: tick-driven and bar-driven runs must still agree on fill count and side (Task 3).
- An external script importing `tradex_strategy.registry.register`: after Task 5 it gets `ImportError`, not a silent empty registry. Acceptable; nothing in the tree does this.

---

### Task 1: Get the parity suite green on the current tree

**Files:**
- Modify: `trading/tests/parity/test_projection_is_api_contract.py`
- Read: `interfaces/src/tradex_interfaces/routes/portfolio.py` (the route that replaced `/positions`)

**Interfaces:**
- Produces: a parity suite with no failures other than `.env.local` sandbox errors. Later tasks rely on this baseline.

- [ ] **Step 1: Record the baseline**

Run: `cd trading && PYTHONPATH=.. ../.venv/bin/python -m pytest tests/parity tests/contracts/test_strategy_parity_gate.py tests/integration/test_boot_parity.py -q --rootdir .`
Expected: `test_the_api_route_actually_calls_the_canonical_projection` and `test_positions_endpoint_serves_the_canonical_projection` fail with `assert 404 == 200`.

- [ ] **Step 2: Re-point both tests at the replacement endpoint**

Read `portfolio.py` to find the route whose docstring says it "Replaces `/positions`". Change the two `TestClient(app).get("/positions")` calls to that path and adapt the response parsing to its shape. Keep both assertions' meaning unchanged: the response agrees with `execution_projection`, and patching `portfolio_route.execution_projection` is observed by the route. If the new route no longer calls `execution_projection`, stop and report it: that is a regression in the route, not in the test.

- [ ] **Step 3: Run the suite**

Run: the Step 1 command.
Expected: both tests pass.

- [ ] **Step 4: Commit**

```bash
git add trading/tests/parity/test_projection_is_api_contract.py
git commit -m "test(parity): point projection contract at the /api positions route"
```

---

### Task 2: One candle ordering for step mode and push mode

**Files:**
- Create: `application/tests/test_pipeline_drive_parity.py`
- Modify: `application/src/tradex_application/pipeline.py` (`build_pipeline`, `Pipeline._wire_handlers`, `Pipeline._on_candle_push`)

**Interfaces:**
- Consumes: `_pipeline(**overrides)` and `_plan()` helpers in `application/tests/test_pipeline.py` (import them); `Pipeline.step(event)`; `pipeline.bus.publish(event)`.
- Produces: `Pipeline._on_candle_pre(candle: Candle) -> None`, subscribed to `Candle` on the bus **before** any strategy is registered.

- [ ] **Step 1: Write the failing tests**

```python
class _ClockProbe:
    """Records the pipeline clock at the moment on_bar runs."""
    strategy_id = "clock-probe"
    version = "1.0.0"
    def __init__(self, clock): self._clock, self.seen = clock, []
    def on_start(self, context): return None
    def on_stop(self): return None
    def on_bar(self, context, bar):
        self.seen.append((bar.timestamp, self._clock.now()))
        return None
    def on_quote(self, context, quote): return None
    def on_fill(self, context, fill): return None


def test_strategy_sees_the_bars_own_timestamp_in_step_mode():
    # drive 3 one-minute candles through pipeline.step
    assert all(bar_ts == clock_ts for bar_ts, clock_ts in probe.seen)


def test_strategy_sees_the_bars_own_timestamp_in_push_mode():
    # drive the same 3 candles through pipeline.bus.publish
    assert all(bar_ts == clock_ts for bar_ts, clock_ts in probe.seen)


def test_step_and_push_produce_the_same_fill_stream():
    # bracket_breakout_definition.instantiate(instrument) on each of two
    # pipelines built with identical arguments; one stepped, one published,
    # over a series that enters and then hits the stop.
    assert [(f["side"], f["qty"], f["price"], f["exit_kind"])
            for f in stepped.recorded_fills] == \
           [(f["side"], f["qty"], f["price"], f["exit_kind"])
            for f in pushed.recorded_fills]
    assert stepped.recorded_fills  # the series must actually trade


def test_mark_to_market_is_recorded_in_push_mode():
    assert len(pushed.equity_curve_dec) == len(stepped.equity_curve_dec)
```

Match the probe's method set to `tradex_strategy/core/protocols.py` so it passes the `Strategy` protocol check. Build the candle series with `tradex_domain.make_candle`.

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest application/tests/test_pipeline_drive_parity.py -q`
Expected: `..._in_step_mode` passes. `..._in_push_mode` fails (clock lags one bar). `test_mark_to_market_is_recorded_in_push_mode` fails. If `test_step_and_push_produce_the_same_fill_stream` passes, keep it as a regression pin.

- [ ] **Step 3: Implement the pre-strategy handler**

Add `Pipeline._on_candle_pre(self, candle: Candle) -> None`. It returns immediately when `self._in_step` is true; otherwise it runs, in this order: `_set_clock(candle.timestamp)`, `_apply_ca_for(candle.timestamp)`, and `protection.flush_remainder(candle)` when `protection` is not `None`.

In `build_pipeline`, subscribe it to `bus.of_type(Candle)` before the loop that calls `strategy_engine.register(strategy)`. The `Pipeline` object does not exist yet at that point, so subscribe a small closure over a one-element holder that `build_pipeline` fills after constructing the `Pipeline`.

Reduce `_on_candle_push` to the post-strategy half: return when `self._in_step`; call `protection.maybe_exit(candle)` when `protection` is not `None`; then `_record_mtm(candle.timestamp)`. Remove its early return on `protection is None` so mark-to-market is recorded for unprotected runs too.

Strategies registered later through `Pipeline.register_strategy` subscribe after the pre-handler, so the order holds for them as well.

- [ ] **Step 4: Run the new tests and the existing suites**

Run: `.venv/bin/python -m pytest application/tests -q` and the Task 1 Step 1 command.
Expected: all pass. If a paper or live test now sees extra mark-to-market points and fails, read the failure: an equity curve that was empty in live and is now populated is the intended change; update that assertion and say so in the commit message.

- [ ] **Step 5: Commit**

```bash
git add application/tests/test_pipeline_drive_parity.py application/src/tradex_application/pipeline.py
git commit -m "fix(pipeline): push mode applies clock and corporate actions before strategies, as step mode does"
```

---

### Task 3: Measure and pin tick-versus-bar fill drift

**Files:**
- Create: `trading/tests/parity/test_tick_vs_bar_fill_parity.py`
- Read: `trading/tests/parity/test_backtest_live_tape_parity.py` (reuse `_write_tape`, `_bars_from_tape`, `_run_backtest`, `_run_live` by import)

**Interfaces:**
- Consumes: the helpers above; `read_tape` from `tradex_market_data.feed.tape`; `BarAggregator` from `tradex_runtime.bar_aggregator`.
- Produces: module constant `MAX_TICK_BAR_DRIFT_BPS: Decimal` and helper `_run_live_on_ticks(ticks) -> _Run`.

- [ ] **Step 1: Write the test**

`_run_live_on_ticks` differs from `_run_live` in one way: the pipeline receives every `Quote` from the tape as well as the bars the aggregator closes from them, so `PaperFillSource` fills at the LTP in the cache when the deferred order is released, not at a bar open.

```python
def test_tick_driven_live_matches_backtest_on_count_side_and_quantity(bt_run, tick_run):
    assert [(f.side, f.quantity) for f in bt_run.fills] == \
           [(f.side, f.quantity) for f in tick_run.fills]


def test_tick_driven_fill_price_drift_is_bounded(bt_run, tick_run):
    drifts = [abs(t.price.value - b.price.value) / b.price.value * 10_000
              for b, t in zip(bt_run.fills, tick_run.fills, strict=True)]
    print("tick-vs-bar drift bps:", [str(d) for d in drifts])
    assert max(drifts) <= MAX_TICK_BAR_DRIFT_BPS


def test_unfilled_signals_are_counted_on_the_tick_path(tick_run):
    assert tick_run.unfilled is not None
```

Set `MAX_TICK_BAR_DRIFT_BPS = Decimal("0")` for the first run.

- [ ] **Step 2: Run and read the measured drift**

Run: `cd trading && PYTHONPATH=.. ../.venv/bin/python -m pytest tests/parity/test_tick_vs_bar_fill_parity.py -q -s --rootdir .`
Expected: the count/side/quantity test passes; the drift test prints the per-fill drift and fails if any is above zero.

If the count/side/quantity test fails, stop and report: that is a parity defect, not a tolerance to set.

- [ ] **Step 3: Pin the measured bound and document the cause**

Set `MAX_TICK_BAR_DRIFT_BPS` to the largest printed value rounded up to the next whole basis point. In the module docstring, state the measured value, the date, and the cause: a backtest fills a `next_open` order at the next bar's open, while live releases it when that bar *closes* and fills at the LTP then. Remove the sentence in `test_backtest_live_tape_parity.py`'s docstring that defers this proof to "lane 2d" and point to the new file.

- [ ] **Step 4: Run the parity suite**

Run: the Task 1 Step 1 command.
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add trading/tests/parity/test_tick_vs_bar_fill_parity.py trading/tests/parity/test_backtest_live_tape_parity.py
git commit -m "test(parity): pin tick-driven live fill drift against the bar-driven backtest"
```

---

### Task 4: Make the zero-parity test prove something

**Files:**
- Modify: `runtime/tests/test_zero_parity_source_agnostic.py`
- Read: `replay/src/tradex_replay/synthetic_ticks.py`, `runtime/src/tradex_runtime/replay_controller.py:830-860` (how the controller builds the generator and feeds the aggregator)

**Interfaces:**
- Consumes: `SyntheticTickGenerator` (`tradex_replay.synthetic_ticks`), `BarAggregator` (`tradex_runtime.bar_aggregator`).

- [ ] **Step 1: Replace `test_bar_aggregator_is_single_entry_point`**

```python
def test_replayed_bars_equal_the_source_bars():
    """Bars -> SyntheticTickGenerator -> BarAggregator must return the same
    OHLCV bars, so a strategy sees identical input live and in replay."""
    # 5 one-minute candles with distinct open/high/low/close/volume
    assert [(b.timestamp, b.ohlc.open.value, b.ohlc.high.value,
             b.ohlc.low.value, b.ohlc.close.value, b.volume)
            for b in rebuilt] == \
           [(b.timestamp, b.ohlc.open.value, b.ohlc.high.value,
             b.ohlc.low.value, b.ohlc.close.value, b.volume)
            for b in source]
```

Construct the generator and aggregator the way `replay_controller.py` does. Keep `test_strategy_on_bar_takes_candle_not_source` unchanged.

- [ ] **Step 2: Run it**

Run: `.venv/bin/python -m pytest runtime/tests/test_zero_parity_source_agnostic.py -q`
Expected: PASS. If it fails on volume or on the last bar, the replay path changes what a strategy sees; stop and report the differing field instead of loosening the assertion.

- [ ] **Step 3: Commit**

```bash
git add runtime/tests/test_zero_parity_source_agnostic.py
git commit -m "test(runtime): zero-parity test round-trips bars through the replay tick path"
```

---

### Task 5: Delete the dead decorator registry and the duplicate class name

**Files:**
- Modify: `strategy/src/tradex_strategy/registry.py` (delete everything below `StrategyRegistry`: `_SIMPLE_REGISTRY`, `register_simple`, `get_simple`, `create_simple`, `list_simple_strategies`, `clear_simple`, and the five aliases)
- Modify: `runtime/src/tradex_runtime/environments.py` (delete `create_with_strategy`)
- Modify: `runtime/tests/test_cross_env.py` (delete `test_create_with_strategy`)
- Modify: `strategy/src/tradex_strategy/core/signal_builder.py` (rename the class `StrategyRegistry` to `_SignalOwners`; `register_strategy` and `get_strategy` keep their names and signatures)
- Modify: `strategy/src/tradex_strategy/extensions/__init__.py` (docstring: remove the `tradex_trading.strategy` reference; that package no longer exists)

**Interfaces:**
- Produces: exactly one class named `StrategyRegistry` in the tree, in `tradex_strategy/registry.py`.

- [ ] **Step 1: Confirm nothing else uses the names**

Run: `git grep -nE "register_simple|get_simple|create_simple|list_simple_strategies|clear_simple|create_with_strategy|from tradex_strategy.registry import (register|create|get|clear|list_strategies)" -- '*.py' '*.md'`
Expected: hits only in the four files listed above. Any other hit must be handled in this task before deleting.

- [ ] **Step 2: Write the guard test**

Add to `trading/tests/strategy/test_registry.py`:

```python
def test_exactly_one_class_is_named_strategy_registry():
    import ast, pathlib
    root = pathlib.Path(__file__).resolve().parents[3]
    found = [
        str(p.relative_to(root))
        for pkg in ("strategy", "runtime", "application", "execution", "replay")
        for p in (root / pkg / "src").rglob("*.py")
        for node in ast.walk(ast.parse(p.read_text()))
        if isinstance(node, ast.ClassDef) and node.name == "StrategyRegistry"
    ]
    assert found == ["strategy/src/tradex_strategy/registry.py"]


def test_decorator_registry_is_gone():
    import tradex_strategy.registry as m
    assert not hasattr(m, "register_simple") and not hasattr(m, "create")
```

- [ ] **Step 3: Run to verify they fail**

Run: `cd trading && PYTHONPATH=.. ../.venv/bin/python -m pytest tests/strategy/test_registry.py -q --rootdir .`
Expected: both new tests fail.

- [ ] **Step 4: Make the deletions and the rename listed under Files**

- [ ] **Step 5: Run the affected suites**

Run: the Step 3 command, then `.venv/bin/python -m pytest runtime/tests/test_cross_env.py -q`, then the Task 1 Step 1 command.
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add strategy/src/tradex_strategy/registry.py strategy/src/tradex_strategy/core/signal_builder.py strategy/src/tradex_strategy/extensions/__init__.py runtime/src/tradex_runtime/environments.py runtime/tests/test_cross_env.py trading/tests/strategy/test_registry.py
git commit -m "refactor(strategy): remove the unpopulated decorator registry and the duplicate StrategyRegistry name"
```
