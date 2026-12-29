# Backtest Exit and Risk Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make exits, stops and risk rules behave as declared in backtest, paper and live, and expose them in the Backtesting Lab.

**Architecture:** All modes already share `RiskManager`, `DecisionPipeline`, `HeldClampSizer` and `ProtectiveExitModel`, so each fault is fixed once in that shared code. Tasks 1 to 4 fix wrong behaviour. Task 5 changes defaults. Tasks 6 to 8 cover smaller faults and the interfaces.

**Tech Stack:** Python 3.13, pytest, FastAPI, React and TypeScript, vitest.

**Spec:** `docs/superpowers/specs/2026-12-29-backtest-exit-and-risk-design.md` (F and D numbers below refer to it)

## Global Constraints

- Money and prices stay `Decimal`. No new dependencies.
- Python tests: `uv run --no-sync python -m pytest -c pyproject.toml -q -p no:cacheprovider <path>`. UI tests: `npx vitest run <file>` from `vibe-trading/`.
- The editable install imports from the main checkout. In a worktree, put every worktree `<package>/src` on `PYTHONPATH`, and check `tradex_execution.__file__` once before trusting a result.
- Never `git add -A`. The tree holds the user's uncommitted work, including `contracts.py`, `schema.json`, `api.ts`, `en.json` and the Tick Lab files. Work happens in a separate worktree, so Task 7's `en.json` edit is merged with the user's later.
- Run ruff and mypy on touched packages before each commit. End commit messages with the session's attribution line.
- Do not contact a broker or restart the service on port 8000. The running service picks up the change only at its next restart, which is the user's call.
- An existing test may be edited only when this plan names it.

## Review Focus

1. Two closes for one position arrive together: the second is not a proven reduction and must face every gate (Task 1).
2. The position book cannot be read: no order may count as a reduction (Task 1).
3. A lone stop reaches a live broker: refused before sending, not sent unprotected (Task 3).
4. A triggered exit is refused by the engine: one attempt per bar, and the bracket stays armed (Task 2).
5. A bar's volume cap is below one lot: nothing fills and the order rests (Task 6).

---

### Task 1: Risk gates never block a proven reduction (F1, F2, D1)

**Files:**
- Modify: `execution/src/tradex_execution/risk.py` (`check`, new helper beside `_increases_exposure`)
- Modify: `strategy/src/tradex_strategy/core/sizing.py` (`HeldClampSizer.size`)
- Create: `execution/tests/test_risk_reductions.py`
- Test: `strategy/tests/test_reduce_only_guard.py`

**Interfaces:**
- Produces: `RiskManager._is_proven_reduction(self, request: OrderRequest, *, exclude_order_id: str | None = None) -> bool`. `check()` keeps its signature.

- [ ] **Step 1: Write the failing tests.** Copy `_request`, `_cid` and `_position` from `test_risk_reservations.py`. `NOW` is any fixed aware datetime. All prices are 100 and `held(q)` is `lambda: [_position(q)]`.

```python
SELL, BUY = OrderSide.SELL, OrderSide.BUY
D = Decimal

@pytest.mark.parametrize("cap", [
    {"max_order_value": D("5000")},
    {"max_position_value": D("5000")},
    {"max_gross_exposure": D("3000")},
    {"max_net_exposure": D("3000")},
])
def test_partial_close_passes_caps_it_is_still_above(cap):
    rm = RiskManager(positions_provider=held("100"), **cap)
    assert rm.check(_request("60", side=SELL)) is True

def test_close_passes_a_used_up_rate_limit_and_still_counts():
    rm = RiskManager(positions_provider=held("100"), max_orders_per_minute=1)
    assert rm.check(_request("10", side=SELL), NOW) is True
    assert rm.check(_request("90", side=SELL), NOW) is True
    assert rm.check(_request("1", side=BUY), NOW) is False

def test_short_cover_does_not_need_cash():
    rm = RiskManager(positions_provider=held("-10"), allow_short=True)
    rm.bind_cash_provider(lambda: D("500"))
    assert rm.check(_request("10", side=BUY)) is True

def test_two_closes_cannot_both_be_reductions():
    rm = RiskManager(positions_provider=held("100"), max_order_value=D("5000"))
    assert rm.check(_request("100", side=SELL, correlation_id="a"), reserve=True) is True
    assert rm.check(_request("100", side=SELL, correlation_id="b"), reserve=True) is False

def test_order_larger_than_the_position_faces_every_gate():
    rm = RiskManager(positions_provider=held("100"), allow_short=True, max_order_value=D("5000"))
    assert rm.check(_request("150", side=SELL)) is False

def test_unreadable_positions_prove_nothing():
    def broken(): raise RuntimeError("down")
    rm = RiskManager(positions_provider=broken, allow_short=True, max_order_value=D("5000"))
    assert rm._is_proven_reduction(_request("60", side=SELL)) is False

def test_live_switch_still_blocks_a_close():
    rm = RiskManager(positions_provider=held("100"), live_orders_enabled=False)
    assert rm.check(_request("100", side=SELL)) is False
```

In `test_reduce_only_guard.py`, change `test_reduce_only_exit_flattens_a_position_larger_than_its_notional_size` to expect `Decimal("150")` and rewrite its docstring: risk now lets a reduction through, so the exit closes everything.

- [ ] **Step 2: Run both files.** Expected: the cap, rate, cover and 150 cases FAIL.
- [ ] **Step 3: Implement `_is_proven_reduction`.** Rule D1. Sum same-side working quantity from the same order snapshot and explicit reservations that `_reservation_entries` reads, excluding `exclude_order_id` and the request's own correlation id. Count orders with no resolvable price too, because only quantity matters here. Return `False` on any read failure.
- [ ] **Step 4: Use it in `check()`.** Compute it once inside the lock after the live switch. When true, skip the refusals for order value (including `unknown_market_value`), cash, position value, gross, net and rate. Still append to `_recent_orders`, emit gauges and record the reservation. Correct the comment that says the check never blocks a flattening.
- [ ] **Step 5: Remove both `max_order_value` ceilings from reduce-only exits in `HeldClampSizer.size`.** Keep whole-lot rounding. Ordinary signals are unchanged.
- [ ] **Step 6: Run `execution/tests strategy/tests trading/tests/parity`.** Expected: PASS.
- [ ] **Step 7: Commit** `fix(risk): never refuse an order that only reduces a position`

### Task 2: Every triggered lot exits on its own bar (F4, D2)

**Files:**
- Modify: `execution/src/tradex_execution/fill_sources.py` (`ProtectiveExitModel.maybe_exit`)
- Test: `replay/tests/test_backtest_bracket_lots.py`, `replay/tests/test_protective_exit_model.py`

**Interfaces:**
- Consumes: Task 1, so an exit is not refused by a cap.
- Produces: `maybe_exit(candle: Candle) -> None`, unchanged signature.

- [ ] **Step 1: Write the failing tests.**

```python
def test_two_lots_stopped_on_one_bar_both_exit_on_it():
    legs = {"stop_loss_price": 1000.0, "target_price": 1100.0}
    script = [(1, OrderSide.BUY, 10, legs), (2, OrderSide.BUY, 10, legs)]
    bars = [_flat(ENTRY, 1), _flat(ENTRY, 2), _bar(ENTRY, ENTRY, 995.0, 998.0, 3), _flat(900.0, 4)]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, execution_policy="stress",
    ).run(_Scripted(script), bars)
    sells = [f for f in result.fills if f["side"] == "SELL"]
    assert [(f["qty"], f["price"]) for f in sells] == [(10.0, 995.0), (10.0, 995.0)]
```

In `test_protective_exit_model.py`, add `test_a_refused_exit_is_tried_once_per_bar_and_stays_armed`: subclass `_Engine` so `submit` records the request and returns an order with status `OrderStatus.REJECTED`. After one piercing bar assert `len(engine.requests) == 1`; after a second, assert `2`.

- [ ] **Step 2: Run both files.** Expected: the two-lot test FAILS with a second sell at 900.0.
- [ ] **Step 3: Implement.** Take a snapshot of the bucket's lots, visit each non-pending triggered lot once, and re-read the net position before each submit. Clamp the quantity to what is still held and stop when flat. Ratchet trailing stops only on lots that did not trigger.
- [ ] **Step 4: Run `replay/tests execution/tests application/tests/test_pipeline_tick_exits.py trading/tests/parity`.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(execution): exit every lot a bar triggers, not just the first`

### Task 3: A stop works without a target (F3, D3)

**Files:**
- Modify: `domain/src/tradex_domain/strategy.py` (`Bracket`, `Signal.effective_bracket`)
- Modify: `strategy/src/tradex_strategy/core/{signal_builder,brackets,decision_pipeline,sizing}.py`
- Modify: `execution/src/tradex_execution/fill_sources.py` (`register_bracket`, `BrokerFillSource._submit_once`)
- Test: files named in Step 1

**Interfaces:**
- Produces:
  - `Bracket(stop: Price, target: Price | None = None, trail: Price | None = None)`
  - `tradex_domain.protective.is_valid_stop(side: OrderSide, entry: Price, stop: Price) -> bool` (BUY: stop below entry; SELL: above)
  - `protective_request(...)` returns a plain `OrderRequest` with `stop_loss_price` set for a lone valid stop.

- [ ] **Step 1: Write the failing tests and change the ones that pin the old rule.**

```python
# replay/tests/test_backtest_bracket_lots.py
def test_a_stop_without_a_target_closes_the_trade():
    bars = [_flat(ENTRY, 1), _flat(ENTRY, 2), _bar(ENTRY, ENTRY, 995.0, 998.0, 3), _flat(600.0, 4)]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, execution_policy="stress",
    ).run(_Scripted([(1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0})]), bars)
    assert [(f["side"], f["price"]) for f in result.fills] == [("BUY", 1010.0), ("SELL", 995.0)]

# replay/tests/test_protective_exit_model.py
def test_a_lone_stop_on_the_wrong_side_is_not_armed():
    engine, model = _armed(1020.0, None)   # entry 1010, BUY
    model.maybe_exit(_bar(1010.0, 1012.0, 1005.0, 1008.0))
    assert engine.requests == []

# execution/tests/test_fill_sources.py, with that file's broker double
@pytest.mark.parametrize("leg", [{"stop_loss_price": Price(Decimal("95"))},
                                 {"trailing_jump": Price(Decimal("2"))}])
def test_live_refuses_a_protection_the_venue_cannot_carry(leg):
    # build a plain OrderRequest with **leg and submit it to BrokerFillSource
    with pytest.raises(CapabilityNotSupportedError):
        source.submit(request)
    assert broker.submitted == []
    assert source.submission_boundary_crossed is False
```

Existing tests to change:

| Test | New expectation |
|---|---|
| `strategy/tests/test_sizing_whole_lot.py::test_a_lone_stop_sizes_by_the_no_stop_path_and_carries_no_leg` | 400 units from the stop distance; request carries `stop_loss_price`, no target. Rename it and update docstring point (b). |
| `strategy/tests/test_bracket_legs_strict.py::test_single_leg_degrades_to_unprotected` | Lone stop is carried; lone target is still dropped with the warning. |
| `strategy/tests/test_decision_pipeline_strict_brackets.py::test_strict_brackets_refuses_half_declared_bracket` | Lone stop 990 at entry 1000 is accepted; lone stop 1010 and a lone target are refused. |
| `domain/tests/test_w2a_types_and_ports.py::test_bracket_is_a_pair` | `Bracket(stop=...)` builds with `target is None`; `Bracket(target=...)` raises `TypeError`. |
| `domain/tests/test_w2a_types_and_ports.py::test_lone_metadata_leg_is_not_a_bracket_and_bracket_wins_silently` | Lone stop key gives a stop-only `Bracket`; lone target key gives `None`. |

- [ ] **Step 2: Run the named files.** Expected: FAIL on each new expectation.
- [ ] **Step 3: Implement** the signatures above. `build_signal(..., stop=x)` keeps the stop, and `build_signal(..., target=x)` alone raises `ValueError`. `_declared_bracket_ok` and `register_bracket` use `is_valid_stop` when there is no target.
- [ ] **Step 4: Refuse in `BrokerFillSource._submit_once`.** Raise `CapabilityNotSupportedError` after the boundary flag is reset and before `_dispatch`, for a non-bracket request with `stop_loss_price` or `trailing_jump`.
- [ ] **Step 5: Check other readers.** `git grep -nE "effective_bracket|\.bracket\b|Bracket\(" -- '*.py'` and handle `target is None` at each one.
- [ ] **Step 6: Run `domain/tests strategy/tests execution/tests replay/tests runtime/tests trading/tests/parity`.** Expected: PASS.
- [ ] **Step 7: Commit** `feat(strategy): support a stop without a target; live refuses what the venue cannot carry`

### Task 4: Recording-only strategies follow the same rules (F7, D6)

**Files:**
- Modify: `strategy/src/tradex_strategy/core/engine.py` (rename `_pipeline_for` to `pipeline_for`; update its two callers)
- Modify: `application/src/tradex_application/pipeline.py` (`_bridge_signal`)
- Test: `application/tests/test_pipeline_push_pull_parity.py`

**Interfaces:**
- Consumes: `DecisionPipeline.build_request(signal, entry_price, strategy_id, *, correlation_id, tag, reference_timestamp) -> OrderRequest | None`
- Produces: `ReactiveStrategyEngine.pipeline_for(strategy_id: str) -> DecisionPipeline`

- [ ] **Step 1: Write the failing tests** with a scripted variant of that file's `_RecordingOnlyStrategy` that appends the given signals and returns `None`.
  - `test_recorded_exit_is_clamped_to_what_is_held`: buy 10, then sell 50 with `allow_short` on. Assert fill quantities `[10.0, 10.0]`.
  - `test_recorded_reduce_only_exit_while_flat_does_nothing`: one reduce-only sell. Assert `pipeline.recorded_fills == []`.
- [ ] **Step 2: Run the file.** Expected: both FAIL (50 sold; a short opened).
- [ ] **Step 3: Implement.** In `_bridge_signal`, find the owner first, then build through `self.strategy_engine.pipeline_for(sid).build_request(...)`. Return without submitting when it gives `None`. Keep the correlation id, tag and signal-reason note as they are.
- [ ] **Step 4: Run `application/tests strategy/tests replay/tests trading/tests/parity`.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(pipeline): size recorded signals through the strategy's own decision pipeline`

### Task 5: Realistic stop price and strict entries by default (F5, F6, D4, D5)

Changes past backtest numbers. The user confirmed D5 on 2026-12-29.

**Files:**
- Modify: `application/src/tradex_application/pipeline.py` (`ExecutionKnobs`), `replay/src/tradex_replay/backtest.py`, `strategy/src/tradex_strategy/core/{engine,decision_pipeline}.py`, `agent/src/tradex_agent/tools.py`
- Modify: `execution/src/tradex_execution/fill_sources.py` (docstrings only), `CLAUDE.md` (Protective levels section)
- Test: `replay/tests/test_backtest_stop_gap.py`, `strategy/tests/test_decision_pipeline_strict_brackets.py`, `interfaces/tests/agent/test_typed_args.py`

**Interfaces:**
- Produces: defaults `execution_policy="ohlc"` and `strict_brackets=True` in all four constructors, and `build_backtest_engine(config=None, *, ..., strict_brackets: bool = True, execution_policy: str = "ohlc")`.

- [ ] **Step 1: Write the failing tests** in `test_backtest_stop_gap.py`: buy at 100 with stop 95 and target 120, default `BacktestEngine`, no slippage.

```python
@pytest.mark.parametrize(("bar", "policy", "price"), [
    ((99.0, 99.5, 90.0, 91.0), None, 94.7625),
    ((92.0, 93.0, 90.0, 91.0), None, 92.0),
    ((99.0, 99.5, 90.0, 91.0), "stress", 90.0),
])
def test_stop_price_by_policy(bar, policy, price): ...
```

Add `test_an_entry_that_opens_past_its_stop_is_refused_by_default`: signal with stop 95, next open 94. Assert `result.fills == []` and `gap_through_stop` in the log. Change `test_default_strict_brackets_false_preserves_unprotected_degradation` to pass `strict_brackets=False` and rename it `test_strict_brackets_can_be_turned_off`. In the same file add `test_strict_mode_never_refuses_a_reduce_only_exit`: a reduce-only SELL carrying a stop of 990 at price 1000 returns a request, not `None`, and `test_strict_mode_accepts_a_signal_with_no_levels`.

- [ ] **Step 2: Run both files.** Expected: FAIL (90.0 instead of 94.7625 and 92.0; an entry is filled).
- [ ] **Step 3: Change the defaults.** `git grep -nE 'execution_policy|strict_brackets' -- '*/src/*.py'` lists every place. In `DecisionPipeline.build_request`, skip the strict check for reduce-only signals, so an exit is never refused over its own levels.
- [ ] **Step 4: Pin the old policy in tests that are about it.** Pass `execution_policy="stress"` (or `strict_brackets=False`) and keep their numbers. Candidates: `replay/tests/{test_backtest_stop_gap,test_backtest_bracket_lots,test_recorded_terminal_calendar}.py`, `trading/tests/parity/{test_bracket_backtest_parity,test_four_mode_boot_parity}.py`, `application/tests/test_pipeline.py`, `strategy/tests/{test_bracket_legs_strict,test_signal_protective_levels,test_decision_pipeline_parity}.py`. A failure in any other test is a finding to report, not to edit.
- [ ] **Step 5: Correct the documents.** `CLAUDE.md`, `stop_gap_price`, `protective_request` and `Bracket` must state D3, D4 and D5, and that tick exits are four modelled prices per bar.
- [ ] **Step 6: Run `replay/tests strategy/tests application/tests execution/tests runtime/tests interfaces/tests trading/tests/parity`.** Expected: PASS.
- [ ] **Step 7: Commit** `feat(backtest)!: realistic stop price and strict entries by default`

### Task 6: Whole-lot partial fills, lot risk, ignored results (F8, F9, F10, D7 to D9)

**Files:**
- Modify: `execution/src/tradex_execution/fill_sources.py` (`SimulatedFillSource._fillable_quantity` and the `advance` path if it caps separately)
- Modify: `strategy/src/tradex_strategy/core/sizing.py` (`_from_risk`), `strategy/src/tradex_strategy/core/engine.py` (`_maybe_publish_order`)
- Test: `replay/tests/test_trailing_and_partial.py`, `strategy/tests/test_position_sizing.py`, `strategy/tests/test_decision_pipeline_parity.py`

- [ ] **Step 1: Write the failing tests.**
  - `test_partial_fill_is_whole_shares`: `max_fill_fraction=Decimal("0.25")`, order 10, bar volumes 26 then 100. Assert fill quantities `[6.0, 4.0]`.
  - `test_volume_cap_below_one_share_fills_nothing_that_bar`: same order, volumes 3 then 100. Assert `[10.0]`, filled on the second bar.
  - `test_one_lot_above_the_risk_budget_is_refused` replaces `test_a_computed_size_below_one_lot_floors_to_one_lot`: equity 100. Assert `decision.quantity is None` and `"risk" in decision.reason`.
  - `test_ignored_strategy_result_is_logged_once`: `on_bar` returns `[signal]` on two bars. Assert no order and exactly one warning naming the strategy id.
- [ ] **Step 2: Run the three files.** Expected: the four tests FAIL.
- [ ] **Step 3: Implement.** Round the capped quantity down to `instrument.lot_size`, or to 1 when it is unknown; never round an order that fills in full. In `_from_risk`, return `SizingDecision.refused(...)` when `units <= 0`, naming the lot risk and the budget. In `_maybe_publish_order`, warn once per strategy id for a result that is neither `None` nor a `Signal`.
- [ ] **Step 4: Run `execution/tests strategy/tests replay/tests trading/tests/parity`.** Expected: PASS.
- [ ] **Step 5: Commit** `fix(backtest): whole-lot partial fills, refuse over-budget lots, log ignored results`

### Task 7: Risk, sizing and stop rule in the API and the Lab (F11, D10)

**Files:**
- Modify: `application/src/tradex_application/backtest_runs.py` (`EffectiveRunSpec.__post_init__`, `_engine_limits`)
- Modify: `interfaces/src/tradex_interfaces/routes/research.py` (`_effective_spec`)
- Modify: `vibe-trading/frontend/pages/BacktestingLab.tsx`, `vibe-trading/frontend/i18n/locales/en.json`
- Test: `application/tests/test_backtest_runs.py`, `interfaces/tests/test_research_lab_run.py`, `vibe-trading/frontend/pages/__tests__/BacktestingLab.test.tsx`

**Interfaces:**
- Consumes: `build_backtest_engine(execution_policy=...)` from Task 5; `planFor(style, {fillModel, sizing, risk, ...})`, which already forwards all three.
- Produces: `fill_model` is `"simulated"` or `"stress"`. `sizing` allows only `max_order_value` and `risk_fraction`. The request contract and generated files do not change.

- [ ] **Step 1: Write the failing Python tests.**
  - `_effective(fill_model="x")` and `_effective(sizing={"risk_pct": 1})` raise `ValueError` naming the bad value.
  - `_engine_limits(_effective(fill_model="stress"))["execution_policy"] == "stress"`; the key is absent for `"simulated"`.
  - Through the route: an unknown `fill_model`, an unknown sizing key and `universe=["NSE:A", "NSE:B"]` on a backtested plan each return 422; the last message contains `one symbol`.
- [ ] **Step 2: Run both files.** Expected: FAIL.
- [ ] **Step 3: Implement.** Put the symbol check in the route's backtested branch only, because `test_backtest_keeps_the_callers_universe_order` pins that the spec class accepts two.
- [ ] **Step 4: Write the failing Lab test.** Fill risk per trade `1`, maximum order value `50000`, maximum daily loss `2000`, and stop price "Worst price of the bar". Assert the submitted body has `sizing: {risk_fraction: 0.01, max_order_value: 50000}`, `risk: {max_daily_loss_amt: 2000}` and `fill_model: "stress"`. With the inputs blank, assert `sizing: {}`, no `risk`, and `"simulated"`. With risk per trade `0` or `101`, assert an error is shown and nothing is submitted.
- [ ] **Step 5: Implement the four inputs** using the page's existing field components and form pattern. Labels: "Risk per trade (%)", "Maximum order value (₹)", "Maximum daily loss (₹)", "Stop price"; options "Realistic" and "Worst price of the bar".
- [ ] **Step 6: Run the Python files, then `npx vitest run frontend/pages/__tests__ frontend/lib/__tests__` and the type check in `vibe-trading/`.** Expected: PASS.
- [ ] **Step 7: Look at it.** Serve the page from this branch with a test lake (`TRADEX_DATALAKE_ROOT`) on a free port, run one backtest with each stop rule, and confirm the results differ.
- [ ] **Step 8: Commit** `feat(lab): risk, sizing and stop-price inputs; refuse settings that would be ignored`

### Task 8: One entry adds a strategy (D11)

**Files:**
- Modify: `application/src/tradex_application/backtest_runs.py:36-90`
- Test: `application/tests/test_backtest_runs.py`

**Interfaces:**
- Produces: `STRATEGIES: dict[str, StrategyEntry]` with `StrategyEntry(class_name: str, defaults: dict[str, Any])`; the key is also the module name. `STRATEGY_DEFAULTS`, `STRATEGY_FACTORIES` and `STRATEGY_PARAM_TYPES` keep their names and shapes and are derived, so `chart.py` and `research.py` do not change. A parameter's type is `type(default).__name__`.

- [ ] **Step 1: Write the test.** Assert the derived `STRATEGY_PARAM_TYPES` and `STRATEGY_FACTORIES` equal today's literal tables, copied into the test, and that a parameter name never has two types across strategies.
- [ ] **Step 2: Implement** and delete `_STRATEGIES` and the hand-written tables.
- [ ] **Step 3: Document it.** Above `STRATEGIES`, state in a few lines how to add a strategy: subclass, return one `Signal` from `on_bar`, declare `stop` and optional `target`, set `reduce_only` on exits, add one entry.
- [ ] **Step 4: Run `application/tests strategy/tests interfaces/tests`.** Expected: PASS.
- [ ] **Step 5: Commit** `refactor(backtest): one table entry per strategy`

### Final check

- [ ] Run every package's tests once on the finished branch and compare failures with the starting commit.
- [ ] Rerun the nine `bracket_breakout` cases in the spec's table and report old and new numbers to the user.
