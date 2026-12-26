# Strategy Brain Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A walk-forward research loop that evolves a typed rule set from model-proposed diffs, adopts a change only for the next window, judges the final rule set once on a holdout with the existing six-criterion gate, and shows all of it in a four-pane Brain Lab page.

**Architecture:** The loop lives in `tradex_replay` beside the walk-forward and the gate it calls, and takes its proposer and run functions as arguments. `tradex_agent` is the composition root: it builds run functions on the existing backtest engine, owns the model reviewer and ships the `tradex-brain` command. Everything is written to a SQLite ledger in `tradex_execution`; routes and the page only read it, or leave a job row for the worker.

**Tech Stack:** Python 3.13 (dataclasses, sqlite3, argparse, pytest), existing `tradex_*` packages, FastAPI + pydantic for routes, React/TypeScript + vitest + lightweight-charts for the page.

**Spec:** `docs/superpowers/specs/2026-12-17-strategy-brain-design.md`

## Global Constraints

- No file under `interfaces/src` imports `tradex_replay.validation` or `tradex_replay.brain`. Routes read `tradex_execution.brain_ledger` only.
- No new package. `lint-imports` must stay green (15 contracts kept); if `tradex_replay` may not import something, pass it in as a callable.
- Hard rails are not rule-set fields: capital `1000000`, max drawdown `0.20`, fees and slippage on, 15:00 IST square-off. Slippage base is the engine's existing 5 bps; the stress run uses `COST_STRESS_MULTIPLIER` (2.0) from `tradex_analytics`.
- Windows: `train_days=365`, `slice_days=95`, `holdout_days=180`. Minimum round trips for adoption: `30`. At most `2` proposals per cycle, each changing at most `2` fields.
- A version adopted on slice k first trades in slice k+1. Candidate results are never added to the reported equity.
- The holdout is read exactly once per run; a second final validation raises.
- Context labels and filters use only bars at or before the bar being judged.
- Money is `Decimal` in domain objects; lake timestamps are IST-naive; API times are true UTC epoch seconds.
- Every model prompt and reply is stored before it is parsed. A reply that fails validation is recorded as rejected, never repaired.
- Tests run in place (editable venv, no worktrees): `.venv/bin/python -m pytest <one root> -q -p no:cacheprovider`. UI: from `vibe-trading/`, `npx vitest run <path>`, `npm run lint`, `node frontend/lint-ui.mjs`.
- Do not run `ruff --fix` on `application/.../backtest_runs.py`, `interfaces/.../routes/chart.py` or `routes/research.py`.
- Stage files by name. Other sessions have uncommitted work in this tree.

## Review Focus

- **Look-ahead in a filter:** a `vwap_side` or `gap_max_pct` check that reads the bar after entry, or a daily value before the day closed → the test in Task 2 feeds a series whose future bars would flip the decision.
- **Adoption leaking into the reported curve:** a candidate's slice-k result counted as performance → Task 5 asserts the reported equity equals the in-force version's results only.
- **Trial under-counting:** rejected and invalid proposals not counted → Task 5 asserts trials equal candidates tested, and Task 6 that invalid replies are logged but not counted as trials.
- **Holdout read twice** (rerun, crash, manual button) → Task 5 asserts the second call raises and the ledger flag survives a reopen.
- **A reply that is not the JSON asked for** (prose, extra fields, unknown menu key, value out of bounds, a hard rail) → Task 6 parametrised cases, all rejected with a reason.

## File Structure

| File | Responsibility |
|---|---|
| `domain/src/tradex_domain/rule_set.py` | `RuleSet`, `RuleDiff`, `MENU`, validation, hash |
| `strategy/src/tradex_strategy/core/rule_gate.py` | wrap a strategy, apply the menu, record skipped setups |
| `analytics/src/tradex_analytics/diagnostics.py` | context labels, diagnostic rows, state table |
| `execution/src/tradex_execution/brain_ledger.py` | SQLite ledger: runs, cycles, proposals, trials, jobs |
| `replay/src/tradex_replay/brain.py` | windows, cycle, adoption rule, "out", final validation, neighbour proposer |
| `agent/src/tradex_agent/brain_runs.py` | load bars, build `run_fn` / `stress_run_fn` for a rule set |
| `agent/src/tradex_agent/brain_reviewer.py` | model proposer: prompt, parse, validate |
| `agent/src/tradex_agent/brain_cli.py` | `tradex-brain validate | run | worker` |
| `interfaces/src/tradex_interfaces/routes/brain.py` | read routes, job route |
| `vibe-trading/frontend/pages/BrainLab.tsx`, `components/brain/*` | the page |

---

### Task 1: Rule-set contract

**Files:**
- Create: `domain/src/tradex_domain/rule_set.py`
- Test: `domain/tests/test_rule_set.py`

**Interfaces:**
- Produces:
  - `MENU: Mapping[str, FieldSpec]` — one entry per row of the spec's menu table; `FieldSpec(kind: Literal["choice","number","time_window","params"], choices: tuple[str, ...] = (), low: Decimal | None = None, high: Decimal | None = None, off_allowed: bool = False)`.
  - `@dataclass(frozen=True) class RuleSet: strategy_id: str; params: Mapping[str, Any]; side: str = "both"; regime_filter: str = "off"; vwap_side: str = "off"; entry_window: tuple[str, str] = ("09:20", "14:45"); gap_max_pct: Decimal | None = None; min_rel_volume: Decimal | None = None; loss_cooldown_bars: int = 0; time_exit_bars: int = 0; risk_fraction: Decimal = Decimal("0.01"); version: int = 1` with `to_dict()`, `from_dict()`, `rule_hash` (sha256 of canonical JSON, excluding `version`).
  - `@dataclass(frozen=True) class RuleDiff: changes: Mapping[str, Any]` (dotted key `params.fast` for parameters).
  - `apply_diff(base: RuleSet, diff: RuleDiff, *, max_fields: int = 2) -> RuleSet` — returns `version + 1`; raises `RuleSetError(ValueError)`.
  - `diff_between(a: RuleSet, b: RuleSet) -> RuleDiff`.

- [ ] **Step 1: Write the failing tests**

```python
def test_default_rule_set_round_trips_and_hash_ignores_version(): ...
    # RuleSet.from_dict(rs.to_dict()) == rs; replace(rs, version=9).rule_hash == rs.rule_hash
def test_apply_diff_bumps_version_and_changes_only_named_fields(): ...
    # apply_diff(rs, RuleDiff({"vwap_side": "with", "params.fast": 8})) -> version 2, fast == 8
@pytest.mark.parametrize("changes", [
    {"capital": 5},                 # not in the menu
    {"vwap_side": "sometimes"},     # not a choice
    {"risk_fraction": "0.5"},       # above 0.02
    {"gap_max_pct": "0.1"},         # below 0.5
    {"strategy_id": "macd_cross"},  # fixed per run
    {"side": "long", "vwap_side": "with", "time_exit_bars": 5},  # 3 fields > max_fields
    {},                             # empty diff
])
def test_apply_diff_rejects(changes): ...   # raises RuleSetError naming the field
def test_diff_between_is_the_inverse_of_apply_diff(): ...
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest domain/tests/test_rule_set.py -q -p no:cacheprovider` — Expected: FAIL, module not found.
- [ ] **Step 3: Implement `rule_set.py`.** Pure standard library; no imports outside `tradex_domain`. `strategy_id` is validated against the keys of a `STRATEGY_PARAM_GRIDS: Mapping[str, Mapping[str, tuple]]` constant defined here (`sma_cross: fast (3,5,8,13), slow (20,30,50)`; `mean_reversion: period (7,14,21)`; `bracket_breakout: lookback (10,20,40), stop_atr (1.0,1.5,2.0), reward (1.5,2.0,3.0)`); a `params.*` change must pick a value from that grid.
- [ ] **Step 4: Run the tests** — Expected: PASS. Run `lint-imports` — Expected: 15 kept.
- [ ] **Step 5: Commit** `feat(domain): rule-set contract for the strategy brain`.

---

### Task 2: RuleGate — apply the menu, record skipped setups

**Files:**
- Create: `strategy/src/tradex_strategy/core/rule_gate.py`
- Read first: `strategy/src/tradex_strategy/core/square_off.py` (the wrapper pattern to follow), `core/components.py`
- Test: `strategy/tests/test_rule_gate.py`

**Interfaces:**
- Consumes: `RuleSet` (Task 1); `RegimeFilter`, `LossCooldown`, `TimeExit`.
- Produces: `class RuleGate` wrapping any strategy the way `SquareOff` does (delegates everything else); `RuleGate(inner, rule_set: RuleSet)`; attribute `skipped: list[SkippedSetup]` with `SkippedSetup(instrument_id: str, time: datetime, direction: int, reason: str)` where `reason` is the menu field name that blocked the entry. Exits are never blocked.

- [ ] **Step 1: Write the failing tests** (drive with the fakes `strategy/tests` already uses for `SquareOff`)

```python
def test_gate_with_everything_off_emits_exactly_the_inner_signals(): ...
def test_side_long_blocks_short_entries_and_records_reason_side(): ...
def test_vwap_side_with_blocks_a_long_below_session_vwap(): ...
def test_vwap_uses_only_bars_up_to_the_signal_bar(): ...
    # same prefix + different later bars -> identical decisions on the prefix
def test_entry_window_blocks_an_entry_at_14_50_and_allows_an_exit_then(): ...
def test_gap_max_pct_skips_the_symbol_for_that_day_only(): ...
    # gap = today's first bar open vs previous session's last close
def test_min_rel_volume_compares_with_the_mean_of_prior_bars_only(): ...
def test_loss_cooldown_blocks_the_next_n_bars_after_a_losing_exit(): ...
def test_time_exit_closes_a_position_open_for_n_bars(): ...
def test_regime_filter_denies_when_the_regime_is_unknown(): ...
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** Session VWAP and relative volume are kept as running sums inside the gate (reset on a new IST date), not read from an indicator call, so they cannot see ahead. `risk_fraction` is not applied here (Task 3 passes it to the engine).
- [ ] **Step 4: Run** `strategy/tests` whole root — Expected: PASS, no existing test changed.
- [ ] **Step 5: Commit** `feat(strategy): rule gate applies the brain's rule menu`.

---

### Task 3: Run functions, cost stress, `tradex-brain validate`

**Files:**
- Modify: `agent/src/tradex_agent/tools.py` (`build_backtest_engine`)
- Create: `agent/src/tradex_agent/brain_runs.py`, `agent/src/tradex_agent/brain_cli.py`
- Modify: `agent/pyproject.toml` (add `[project.scripts] tradex-brain = "tradex_agent.brain_cli:main"`)
- Test: `agent/tests/test_brain_runs.py`, `agent/tests/test_brain_cli.py` (use the directory the agent's existing tests live in)

**Interfaces:**
- Consumes: `RuleSet`, `RuleGate`; `MarketWindowLoader` (`tradex_market_data.window_loader`); `SquareOff`; `tradex_replay.validation.generate_validation_report_by_date`; `tradex_replay.optimization.grid_search`; `tradex_analytics.research_validity.deflated_sharpe`, `param_stability_share_of_grid`; `ValidationReportStore`.
- Produces:
  - `build_backtest_engine(..., cost_multiplier: float = 1.0)` — scales the slippage rate and every fee the `FeeCalculator` charges; `1.0` is byte-identical to today.
  - `load_bars(symbols: Sequence[str], timeframe: str, start: datetime, end: datetime) -> list[Candle]` — all symbols, timestamp order.
  - `RunFn = Callable[[RuleSet, Sequence[Candle]], BacktestResult]`
  - `make_run_fn(*, capital: Decimal = Decimal("1000000"), cost_multiplier: float = 1.0, square_off: str = "15:00") -> RunFn` — builds the strategy for `rule_set.strategy_id`/`params` per instrument, wraps it `SquareOff(RuleGate(inner, rule_set))`, runs the engine with `risk_fraction=rule_set.risk_fraction`. The returned result carries `skipped` (list of `SkippedSetup`) as an attribute.
  - CLI: `tradex-brain validate --strategy sma_cross --symbols RELIANCE,TCS --timeframe 5m --from 2025-01-01 --to 2026-06-30 [--train-days 365 --test-days 95] [--db PATH]` — grid from `STRATEGY_PARAM_GRIDS`, prints the six criteria with pass/fail and `passed`, stores the report, exit code 0 if passed else 1.

- [ ] **Step 1: Write the failing tests**

```python
def test_cost_multiplier_one_matches_the_engine_without_it(): ...      # same fills, same fees
def test_cost_multiplier_two_doubles_fees_and_slippage(): ...          # total fees x2, entry price gap x2
def test_run_fn_applies_the_rule_set(): ...
    # side="long" on a falling series -> no fills; side="both" -> fills
def test_run_fn_squares_off_at_15_00(): ...
def test_validate_prints_six_criteria_and_stores_the_report(tmp_path): ...
    # synthetic lake via TRADEX_DATALAKE_ROOT; store.latest("sma_cross") is not None
def test_validate_exit_code_is_one_when_the_bar_is_not_met(tmp_path): ...
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** In `validate`, the deflated Sharpe and stability share come from one `grid_search` over the whole training span: trial Sharpes → `deflated_sharpe(trials)`, scores → `param_stability_share_of_grid(scores, total_cells=…)`. If either returns `None`, print why and exit 1 (the entry point refuses `None`).
- [ ] **Step 4: Run** the agent tests root and `replay/tests` — Expected: PASS. Run `lint-imports` — Expected: 15 kept. Run once for real: `.venv/bin/tradex-brain validate --strategy sma_cross --symbols RELIANCE,TCS,INFY --timeframe 5m --from 2025-01-01 --to 2026-06-30` — Expected: six lines and a verdict; record the wall time in the commit body.
- [ ] **Step 5: Commit** `feat(brain): run functions with cost stress and the validate command`.

---

### Task 4: Diagnostics and the state table

**Files:**
- Create: `analytics/src/tradex_analytics/diagnostics.py`
- Test: `analytics/tests/test_diagnostics.py`

**Interfaces:**
- Consumes: `round_trips_from_fills` (`tradex_analytics._round_trips`).
- Produces:
  - `label_context(bars: Sequence[Candle], index: int) -> Mapping[str, str]` with keys `trend` (`up|down|chop`), `time` (`open|mid|close`), `gap` (`none|small|large`), `vwap` (`above|below`), `vol` (`low|normal|high`), reading `bars[: index + 1]` only.
  - `@dataclass(frozen=True) class DiagnosticRow: dimension: str; bucket: str; n: int; wins: int; net_pnl: Decimal; avg_win: Decimal | None; avg_loss: Decimal | None; fees: Decimal; worst_mae: Decimal | None`
  - `build_diagnostics(result: BacktestResult, bars: Sequence[Candle]) -> Diagnostics` with `.rows: tuple[DiagnosticRow, ...]`, `.scorecard: Mapping[str, Any]` (`net_pnl`, `max_drawdown_pct`, `win_rate`, `expectancy`, `profit_factor`, `round_trips`, `fees`), `.skipped_by_reason: Mapping[str, int]`, `.to_dict()`.

- [ ] **Step 1: Write the failing tests**

```python
def test_rows_of_each_dimension_sum_to_the_run_net_pnl(): ...
def test_label_context_ignores_bars_after_the_index(): ...
def test_a_bucket_with_no_trades_is_absent_not_zero(): ...
def test_avg_win_is_none_when_a_bucket_has_no_wins(): ...
def test_worst_mae_is_the_largest_adverse_move_between_entry_and_exit(): ...
def test_scorecard_round_trips_counts_round_trips_not_fills(): ...
def test_empty_result_gives_empty_rows_and_null_ratios(): ...
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** Net P&L per row is gross minus the fees of that row's fills, so dimensions reconcile with the scorecard.
- [ ] **Step 4: Run** `analytics/tests` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(analytics): slice diagnostics by context for the brain`.

---

### Task 5: Ledger and the loop

**Files:**
- Create: `execution/src/tradex_execution/brain_ledger.py`, `replay/src/tradex_replay/brain.py`
- Modify: `agent/src/tradex_agent/brain_cli.py` (add `run`)
- Read first: `execution/src/tradex_execution/validation_report_store.py` (connection handling to copy)
- Test: `execution/tests/test_brain_ledger.py`, `replay/tests/test_brain_loop.py`, `agent/tests/test_brain_cli.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 4; `generate_validation_report_by_date`; `ValidationReportStore`.
- Produces (ledger): `class BrainLedger(path)` with tables `brain_run`, `brain_cycle`, `brain_proposal`, `brain_trial`, `brain_job` in the given SQLite file, and methods `create_run(config: Mapping, rule_set: RuleSet) -> str`, `record_cycle(run_id, index, window: tuple[date, date], version: int, scorecard, diagnostics) -> str`, `record_proposal(cycle_id, *, source: str, prompt: str, reply: str, diagnosis: str, hypothesis: str, diff: Mapping | None, status: str, reason: str) -> str`, `record_test(proposal_id, scorecard, sharpe: float)`, `adopt(run_id, rule_set: RuleSet, from_proposal: str | None)`, `versions(run_id) -> list[RuleSet]`, `tried(run_id) -> list[Mapping]`, `trial_sharpes(run_id) -> list[float]`, `set_state(run_id, state)`, `mark_holdout_used(run_id)` (raises `HoldoutAlreadyUsed` on a second call), `get_run`, `list_runs`, `cycles`, `proposals`. Run states: `running`, `out`, `finished`, `validated`. Proposal statuses: `invalid`, `repeated`, `tested`, `adopted`, `rejected`, `discarded`.
- Produces (loop):
  - `@dataclass(frozen=True) class BrainConfig: symbols: tuple[str, ...]; timeframe: str = "5m"; start: date; end: date; train_days: int = 365; slice_days: int = 95; holdout_days: int = 180; capital: Decimal = Decimal("1000000"); max_drawdown: Decimal = Decimal("0.20"); min_round_trips: int = 30; max_proposals: int = 2`
  - `slices(config) -> list[tuple[date, date]]` and `holdout(config) -> tuple[date, date]`
  - `Proposer = Callable[[ProposalContext], Sequence[Proposal]]`; `ProposalContext(rule_set, diagnostics, tried, menu)`; `Proposal(diagnosis: str, hypothesis: str, diff: RuleDiff, prompt: str = "", reply: str = "")`
  - `neighbour_proposer(context) -> Sequence[Proposal]` — deterministic: the two single-step grid neighbours of `params` not already tried.
  - `run_cycle(ledger, run_id, index, *, config, load_bars, run_fn, stress_run_fn, proposer) -> CycleOutcome`
  - `run_brain(ledger, config, rule_set, *, load_bars, run_fn, stress_run_fn, proposer) -> str` (run id)
  - `final_validation(ledger, run_id, *, config, load_bars, run_fn, stress_run_fn, store) -> TradeValidationReport`
  - `adopts(current: Mapping, candidate: Mapping, candidate_at_2x: Mapping, *, min_round_trips: int) -> tuple[bool, str]`
  - CLI: `tradex-brain run --strategy … --symbols … --from … --to … [--proposer neighbour] [--db PATH]` prints one line per cycle and the final verdict.

- [ ] **Step 1: Write the failing tests** (fake `run_fn` returning canned results keyed by rule hash and window; no lake)

```python
def test_slices_and_holdout_do_not_overlap_and_cover_the_range(): ...
def test_ledger_survives_reopen_and_orders_cycles(tmp_path): ...
def test_mark_holdout_used_twice_raises_even_after_reopen(tmp_path): ...
@pytest.mark.parametrize("case,expected", [...])   # higher pnl+ok dd+n>=30+2x>0 -> True; each rule broken -> False with its reason; tie -> False
def test_adoption_rule(case, expected): ...
def test_adopted_version_first_trades_in_the_next_slice(): ...
    # slice k recorded with version v; slice k+1 with v+1
def test_reported_equity_is_only_the_in_force_versions_results(): ...
def test_every_tested_candidate_is_a_trial(): ...
    # len(ledger.trial_sharpes(run)) == number of proposals with status tested/adopted/rejected
def test_a_repeated_diff_is_logged_repeated_and_not_run(): ...
def test_a_20_percent_stitched_drawdown_ends_the_run_out(): ...
def test_final_validation_uses_all_trials_for_the_deflated_sharpe_and_only_holdout_bars(): ...
def test_final_validation_refuses_a_second_call(): ...
def test_run_twice_with_the_same_inputs_gives_identical_ledgers(tmp_path): ...
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** `run_cycle` order is the spec's sequence diagram (8.2). The in-force run on slice k starts warm from the last `warmup_for`-sized span before the slice. `final_validation` calls `generate_validation_report_by_date` with `data = bars from (holdout start − train_days) to holdout end`, `train_days=config.train_days`, `test_days=config.holdout_days`, `optimize_fn=lambda _: rule_set.params`, `deflated_sharpe=deflated_sharpe(ledger.trial_sharpes(run_id) + [holdout sharpe]).value`, stability from the Task 3 grid on the training span. If `tradex_replay` may not import `tradex_execution.brain_ledger` under `lint-imports`, type the ledger as a `Protocol` in `brain.py`.
- [ ] **Step 4: Run** `execution/tests`, `replay/tests`, the agent tests, `lint-imports`. Then for real: `.venv/bin/tradex-brain run --strategy sma_cross --symbols <10 symbols> --timeframe 5m --from 2022-01-03 --to 2026-12-17 --proposer neighbour` — Expected: about 13 cycle lines, a final verdict, wall time recorded.
- [ ] **Step 5: Commit** `feat(brain): ledger and the walk-forward evolution loop`.

---

### Task 6: Model reviewer

**Files:**
- Create: `agent/src/tradex_agent/brain_reviewer.py`
- Modify: `agent/src/tradex_agent/brain_cli.py` (`--proposer model`, `--replay RUN_ID`)
- Test: `agent/tests/test_brain_reviewer.py`

**Interfaces:**
- Consumes: `ChatModel`, `ChatMessage`, `get_chat_model` (`tradex_agent.llm`); `Proposal`, `ProposalContext` (Task 5); `apply_diff` (Task 1).
- Produces: `model_proposer(chat: ChatModel) -> Proposer`; `replay_proposer(ledger, run_id) -> Proposer` (returns the stored replies in order); `parse_reply(text: str, context: ProposalContext) -> list[Proposal | Rejected]` with `Rejected(reason: str, raw: str)`.
- Reply contract the prompt asks for, and the only shape accepted: a JSON object `{"proposals": [{"diagnosis": str, "hypothesis": str, "diff": {field: value}}]}` with at most 2 proposals.

- [ ] **Step 1: Write the failing tests** (a stub `ChatModel` returning fixed text)

```python
def test_prompt_contains_diagnostics_menu_and_tried_ideas_and_no_holdout_dates(): ...
def test_a_valid_reply_becomes_proposals_with_prompt_and_reply_attached(): ...
@pytest.mark.parametrize("reply,reason", [
    ("I think you should use VWAP.", "not JSON"),
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"capital": 1}}]}', "capital"),
    ('{"proposals": [{"diagnosis": "x", "hypothesis": "y", "diff": {"risk_fraction": "0.9"}}]}', "risk_fraction"),
    ('{"proposals": [{"diff": {"side": "long"}}]}', "hypothesis"),
    ('{"proposals": [p, p, p]}', "at most 2"),
    ('{"proposals": [], "note": "nothing"}', ""),          # valid: zero proposals
])
def test_parse_reply(reply, reason): ...
def test_a_diff_already_in_tried_is_rejected_as_repeated(): ...
def test_model_error_is_one_rejected_entry_and_the_cycle_continues(): ...
def test_replay_proposer_reproduces_the_original_ledger(tmp_path): ...
def test_invalid_replies_are_logged_but_are_not_trials(tmp_path): ...
```

- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** One `complete()` call per cycle, `tools=[]`. JSON is extracted from the first `{` to the last `}`; nothing else is repaired. With provider `echo` or none configured, `--proposer model` exits with a message naming `TRADEX_AGENT_PROVIDER`.
- [ ] **Step 4: Run** the agent tests and `lint-imports`. If a provider is configured, run one real `tradex-brain run --proposer model` on 5 symbols and read three stored replies by hand; note what you saw in the commit body. If none is configured, say so.
- [ ] **Step 5: Commit** `feat(brain): model reviewer proposes validated rule diffs`.

---

### Task 7: Read routes

**Files:**
- Create: `interfaces/src/tradex_interfaces/routes/brain.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (one `include_router`), `interfaces/contracts/schema.json` and `vibe-trading/shared/generated/api.ts` (regenerate with the repo's existing generator; do not hand-edit)
- Test: `interfaces/tests/test_brain_routes.py`

**Interfaces:**
- Consumes: `BrainLedger` read methods; `ValidationReportStore.is_promotable`.
- Produces (all `GET`, pydantic response models, `extra="forbid"`):
  - `/api/brain/runs` → `{runs: [{run_id, strategy_id, state, started_at, cycles, current_version, promotable}]}`
  - `/api/brain/runs/{run_id}` → config, hard rails, versions (each a rule-set dict), stitched reported equity `[{time, value}]`, final report or `null`
  - `/api/brain/runs/{run_id}/cycles` → per cycle: window, version, scorecard, diagnostics rows, skipped-by-reason, proposals (diagnosis, hypothesis, diff, status, reason, test scorecard)
  - `/api/brain/runs/{run_id}/tried` → rejected proposals
  - `/api/brain/menu` → the menu and the strategy grids

- [ ] **Step 1: Write the failing tests**: each route against a ledger seeded in `tmp_path`; unknown run → 404; times are UTC epoch seconds; `test_no_interfaces_file_imports_the_brain_loop` (AST walk like `replay/tests/test_validation_entry_point.py`, for `tradex_replay.brain`).
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run** `interfaces/tests`, `tests/test_thin_routes.py`, `tests/test_import_boundaries.py`, `lint-imports`; from `vibe-trading/`, `npx vitest run frontend/lib/__tests__/api.schema-contract.test.ts`.
- [ ] **Step 5: Commit** `feat(api): read-only brain ledger routes`.

---

### Task 8: Brain Lab page, read-only

**Files:**
- Create: `vibe-trading/frontend/pages/BrainLab.tsx`, `components/brain/{BrainHeader,DataPanel,DecisionGraph,RuleDiffView,ReviewPanel}.tsx`, `lib/brain.ts`
- Modify: `vibe-trading/frontend/router.tsx` (route `/brain-lab`), the sidebar nav file that lists "Backtesting Lab", `lib/api.ts` (five getters), locale files (`brainLab.*`, English text in every locale)
- Test: `pages/__tests__/BrainLab.test.tsx`, `components/brain/__tests__/*.test.tsx`, `lib/__tests__/brain.test.ts`

**Interfaces:**
- Consumes: Task 7 routes; `CandlestickChart`, `ReplayPanel`, `MetricsCard`, `EquityChart`, `formatMetricVal`.
- Produces: `lib/brain.ts` — `diffFields(a: RuleSetDto, b: RuleSetDto): {field: string; before: unknown; after: unknown}[]`; `graphNodes(ruleSet, diagnostics): GraphNode[]` (six columns: Factors, Context, Regime, Setup, Action, Execution); `lowSample(n: number): boolean` (`n < 30`).

- [ ] **Step 1: Write the failing tests**

```ts
it("shows the three constraint pills read-only: ₹10,00,000, 20%, fees + slippage on")
it("disables the options profiles and says the lake has no options data")
it("version selector lists adopted versions; compare shows only changed fields")
it("decision graph greys a context whose N is under 30 and never shows a model probability")
it("proposal card shows diagnosis, hypothesis, diff, test result, status and reason")
it("tried ideas lists rejected proposals with reasons")
it("an empty ledger shows how to start a run with the tradex-brain command")
it("action buttons are present and disabled")            // enabled in Task 9
it("a failed fetch shows the error, not an empty page")
```

- [ ] **Step 2: Run** — FAIL. **Step 3: Implement** the layout of spec section 6. The decision graph is plain positioned boxes and SVG lines; no new dependency. The replay tab mounts the existing `ReplayPanel` for a symbol/day the user picks from the open slice; skipped-setup markers and regime bands are drawn only if the cycle payload carries them.
- [ ] **Step 4: Run** `npx vitest run frontend/pages/__tests__/BrainLab.test.tsx frontend/components/brain frontend/lib/__tests__/brain.test.ts`, `npm run lint`, `node frontend/lint-ui.mjs`, then `npm run build` and check `/brain-lab` in the running app against a ledger produced by Task 5.
- [ ] **Step 5: Commit** `feat(ui): Brain Lab page over the brain ledger`.

---

### Task 9: Jobs, the worker, and the buttons

**Files:**
- Modify: `execution/src/tradex_execution/brain_ledger.py` (job methods), `agent/src/tradex_agent/brain_cli.py` (`worker`), `interfaces/src/tradex_interfaces/routes/brain.py` (job routes), `pages/BrainLab.tsx`, `components/brain/{BrainHeader,ReviewPanel}.tsx`, `lib/api.ts`
- Test: extend the three Python test files and the page tests

**Interfaces:**
- Produces:
  - Ledger: `enqueue(kind: str, run_id: str | None, payload: Mapping) -> str`; `claim_next() -> Job | None` (atomic); `finish(job_id, *, error: str | None)`; `jobs(run_id)`. Kinds: `start_run`, `run_slice`, `test_proposal`, `final_validate`.
  - `POST /api/brain/jobs` `{kind, run_id?, payload}` → `202 {job_id}`; `GET /api/brain/jobs/{job_id}` → `{state, error}`; `POST /api/brain/proposals/{proposal_id}/discard` → writes status `discarded` (computes nothing).
  - `tradex-brain worker [--db PATH] [--once]` — claims and runs jobs with the Task 5 step functions.

- [ ] **Step 1: Write the failing tests**: two workers never claim the same job; a `final_validate` job on a run whose holdout is used finishes with that error; the job route rejects an unknown kind and a payload that names a result field; `test_proposal` on a proposal that is not `invalid`/`repeated` records a test and a trial; the page enables "Run next slice" only when no job is pending and shows a job's error.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run** all touched roots, `lint-imports`, the UI tests; then in the app: start a run from the page with the worker running, run one slice, test one proposal, discard another.
- [ ] **Step 5: Commit** `feat(brain): job queue, worker and Brain Lab actions`.

---

## Not in this plan

Promote to paper trading (the button stays disabled unless `is_promotable`; wiring a rule set into the live strategy registry is its own design), edge-based sizing, free-form conditions, options profiles.

## Self-review notes

- Spec coverage: sections 5 (Task 1–2), 6 (Tasks 8–9), 7 (file structure), 8.1–8.3 (Task 5), 8.4 (Task 9), 9 limits (Global Constraints, Task 5 summary line for survivorship — the CLI's final summary prints it), 11 phases 1–6 (Tasks 3, 2+4, 5, 6, 7+8, 9).
- The survivorship line: `tradex-brain run` and `GET /api/brain/runs/{id}` both carry the fixed note "universe is today's index membership; earlier years are flattered" (Task 5 and Task 7 tests assert its presence).
