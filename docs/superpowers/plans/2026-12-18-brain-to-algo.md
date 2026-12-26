# Brain to Algo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Claude session saves and validates rule-set files through the `tradex-agent` MCP server, and `tradex serve` loads named files at start and trades them on paper.

**Architecture:** One file module and one strategy-composition module in `tradex_application` are shared by the MCP tools (`tradex_agent`) and a boot-time loader (`tradex_runtime`). The loader appends gated strategies to the list boot already registers; a roll-up turns the session's 1-minute bars into the file's timeframe. Validation reports live in the brain's own store under a content-hashed identity.

**Tech Stack:** Python 3.13, stdlib `json`/`hashlib`, pydantic (existing tool arg models), pytest. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-18-brain-to-algo-design.md`

## Global Constraints

- Run tests in place, one root at a time: `.venv/bin/python -m pytest <root> -q -p no:cacheprovider`. Never use a worktree (editable venv).
- `.venv/bin/lint-imports` must report 15 kept, 0 broken. `tradex_agent` may not import `tradex_runtime`/`tradex_interfaces`/`tradex_brokers`; `tradex_application` may not import `tradex_config`/`tradex_market_data`/`tradex_runtime`/`tradex_interfaces`/`tradex_brokers`.
- Another session has uncommitted work in this checkout. Commit with explicit paths (`git commit -m … -- <paths>`); never `git add -A`, stash, checkout or reset; never commit a file showing hunks you did not write.
- No real model call, no broker call, no `.env` read. Tests use synthetic bars and `tmp_path`; `TRADEX_RUNTIME_DIR` points the runtime directory at a scratch folder.
- Identity format, verbatim: `ruleset:<name>@<hash>`; `<hash>` = first 12 hex characters of SHA-256 over canonical JSON (`sort_keys=True, separators=(",", ":")`) of `{"rule_set": RuleSet.to_dict(), "symbols": [...], "timeframe": "..."}`.
- Name rule, verbatim: `^[a-z0-9][a-z0-9-]{2,39}$`.
- Symbols: 1 to 10, each in `load_universe('nifty500')`. Timeframes: `1m`, `5m`, `15m`.
- Files live in `default_runtime_dir() / "brain" / "rule_sets" / f"{name}.json"`; the brain store is `default_runtime_dir() / "brain" / "brain.sqlite"`.
- Square-off is `15:00`. Capital, drawdown and risk limits are never read from a file.
- No tool added here may place, cancel or modify an order, start a server, or write outside the rule-set folder and the brain store.

## Review Focus

1. A rule set's orders are attributed to a strategy id other than its identity (inner strategies are built as `<strategy>_chart`), so pause/stop and the safety surface miss it. Expect: every order and position from a loaded rule set carries `ruleset:<name>@<hash>`. Test in Task 6.
2. A live 5m bar differs from the lake's 5m bar (timestamp at bucket end, 1m timeframe label, or a padded bucket). Expect: field-for-field equality with `window_loader`'s aggregation. Test in Task 3.
3. A file edited by hand after validation still loads in live. Expect: new hash, no report, boot refuses. Test in Task 6.
4. `rule_set_save` with a name such as `../x` or an absolute path writes outside the folder. Expect: refused before any path is built. Tests in Tasks 1 and 5.
5. The first bar of the day or a mid-day restart leaves the roll-up holding half a bucket that it later emits. Expect: an incomplete bucket is dropped, never emitted. Test in Task 3.

---

### Task 1: Rule-set file module

**Files:**
- Create: `application/src/tradex_application/rule_set_files.py`
- Test: `application/tests/test_rule_set_files.py`

**Interfaces:**
- Consumes: `tradex_domain.rule_set.RuleSet` (`to_dict`, `from_dict`, `RuleSetError`), `tradex_domain.paths.default_runtime_dir`, `tradex_domain.universe.load_universe`.
- Produces:
  - `class RuleSetFileError(ValueError)`
  - `@dataclass(frozen=True) class RuleSetFile`: `name: str`, `rule_set: RuleSet`, `symbols: tuple[str, ...]`, `timeframe: str`, `note: str = ""`, `source: Mapping[str, Any] | None = None`; property `identity -> str`; `to_dict() -> dict`.
  - `rule_sets_dir() -> Path`, `brain_store_path() -> Path`
  - `parse_rule_set_file(data: Mapping[str, Any]) -> RuleSetFile` (validates everything; unknown keys refused)
  - `save_rule_set_file(file: RuleSetFile) -> Path` (refuses an existing name; writes atomically via temp file + `os.replace`)
  - `load_rule_set_file(name: str) -> RuleSetFile` (re-validates; refuses when the stored `name` differs from the file name)
  - `list_rule_set_files() -> list[RuleSetFile]` (sorted by name; an unreadable file raises `RuleSetFileError` naming it)

- [ ] **Step 1: Write the failing tests**

```python
def test_identity_ignores_note_and_changes_with_content(tmp_runtime): ...
    # same rule_set/symbols/timeframe, different note/source/name-independent hash part equal
    # changing a param, a symbol, or the timeframe changes the 12-hex hash
def test_identity_format(): assert re.fullmatch(r"ruleset:tcs-trend-v1@[0-9a-f]{12}", f.identity)
@pytest.mark.parametrize("name", ["../x", "/abs", "Tcs", "ab", "a" * 41, "a b", "", "-ab"])
def test_bad_name_is_refused(name): ...            # RuleSetFileError, nothing written
def test_unknown_key_is_refused(): ...             # {"capital": 1} at top level
def test_invalid_rule_set_is_refused(): ...        # entry_window "09:30\n" -> RuleSetFileError
@pytest.mark.parametrize("symbols", [[], ["NOTASYMBOL"], ["TCS"] * 11])
def test_bad_symbols_are_refused(symbols): ...
def test_bad_timeframe_is_refused(): ...           # "1h"
def test_save_refuses_an_existing_name(tmp_runtime): ...
def test_save_then_load_round_trips(tmp_runtime): ...  # equal RuleSetFile, equal identity
def test_load_refuses_a_file_whose_name_field_differs(tmp_runtime): ...
```

`tmp_runtime` is a fixture setting `TRADEX_RUNTIME_DIR` to `tmp_path`.

- [ ] **Step 2: Run to verify they fail** — `.venv/bin/python -m pytest application/tests/test_rule_set_files.py -q -p no:cacheprovider` → import error.
- [ ] **Step 3: Implement the module** with the interfaces above. Duplicate symbols are collapsed in order before the count check; symbols are upper-cased.
- [ ] **Step 4: Run tests, `lint-imports`** → all pass, 15/0.
- [ ] **Step 5: Commit** — `git commit -m "feat(brain): rule-set files with a content-hashed identity" -- application/src/tradex_application/rule_set_files.py application/tests/test_rule_set_files.py`

---

### Task 2: One composition for backtest and live

**Files:**
- Create: `application/src/tradex_application/rule_set_strategy.py`
- Modify: `agent/src/tradex_agent/brain_runs.py` (`_PerInstrument`, `full_params` move out; `make_run_fn` calls the new function)
- Test: `application/tests/test_rule_set_strategy.py`; existing `interfaces/tests/agent/test_brain_runs.py` must stay green unchanged.

**Interfaces:**
- Consumes: `application.backtest_runs.STRATEGY_DEFAULTS`, `_default_strategy_factory`; `tradex_strategy.core.rule_gate.RuleGate`; `tradex_strategy.core.square_off.SquareOff`, `parse_square_off`.
- Produces:
  - `full_params(strategy_id: str, params: Mapping[str, Any] = {}) -> dict[str, Any]` (moved; `tradex_agent.brain_runs.full_params` stays importable as a re-export)
  - `class PerInstrument` (moved, same behaviour)
  - `build_gated_strategy(rule_set: RuleSet, instruments: Mapping[str, Any], *, interval_seconds: int, square_off: str = "15:00", strategy_id: str | None = None) -> GatedStrategy` where `GatedStrategy` is a small frozen dataclass `(strategy: SquareOff, gate: RuleGate)`; `strategy_id` defaults to `rule_set.strategy_id` and is the id the outer strategy reports.

- [ ] **Step 1: Write the failing test** — `test_build_gated_strategy_matches_the_backtest_composition`: on synthetic 5m bars for two instruments, the fills and `gate.skipped` of an engine run using `build_gated_strategy(...)` equal those of `make_run_fn()(rule_set, bars)` (which, after step 3, uses the same function; write the expected values from a run before the refactor and pin them). `test_strategy_id_override`: `build_gated_strategy(..., strategy_id="ruleset:x@abc").strategy.strategy_id == "ruleset:x@abc"`.
- [ ] **Step 2: Run to verify it fails.**
- [ ] **Step 3: Implement** and switch `make_run_fn` to it. No behaviour change in the backtest.
- [ ] **Step 4: Run** `application/tests`, `interfaces/tests/agent`, `replay/tests`, `lint-imports` → pass.
- [ ] **Step 5: Commit** — explicit paths, message `refactor(brain): one gated-strategy composition for backtest and live`.

---

### Task 3: Bar roll-up for 5m and 15m rule sets

**Files:**
- Create: `runtime/src/tradex_runtime/bar_rollup.py`
- Test: `runtime/tests/test_bar_rollup.py`

**Interfaces:**
- Consumes: `tradex_domain.timeframe.bucket_seconds`, `bucket_wall_seconds`; `tradex_market_data.market_provider.bucket_slots`; `tradex_domain.ohlcv.aggregate_candles`; the wall-clock helpers `window_loader` uses (`to_wall_seconds`, `from_wall_seconds`).
- Produces: `class BarRollup` with `__init__(self, inner: Any, timeframe: Timeframe)`; `on_bar(context, candle)` returns what `inner.on_bar` returns for an emitted bucket and the inner strategy's empty result otherwise; every other attribute (`strategy_id`, `on_fill`, `on_signal_dropped`, `reset_after_warmup`, …) is forwarded to `inner` the way `SquareOff.__getattr__` does.

Rule: per instrument, collect 1m bars by bucket. When a bar arrives whose slot is the bucket's last expected slot and every expected slot is present, emit `Candle(instrument, timeframe, ohlc=aggregate.ohlc, volume=aggregate.volume, timestamp=<bucket start>)`. When a bar for a different bucket arrives, the previous bucket's bars are discarded. Nothing else is ever emitted.

- [ ] **Step 1: Write the failing tests**

```python
def test_rolled_bar_equals_the_lake_readers_bar():
    # same synthetic 1m candles through window_loader's bucket aggregation (5m and 15m)
    # and through BarRollup; the emitted candles are equal field for field, in order
def test_bucket_is_emitted_on_its_last_minute():     # 09:15..09:19 -> emitted on the 09:19 bar, not before
def test_bucket_with_a_missing_minute_is_dropped():  # no 09:17 -> nothing for 09:15; 09:20 bucket still emits
def test_first_bar_mid_bucket_is_dropped():          # stream starts at 09:17
def test_last_bucket_before_square_off():            # 14:55..14:59 emits a 14:55 bar
def test_two_instruments_do_not_mix()
def test_other_hooks_are_forwarded():                # on_fill reaches inner; strategy_id is inner's
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement `BarRollup`.** State per instrument is the current bucket only (bounded).
- [ ] **Step 4: Run** `runtime/tests/test_bar_rollup.py`, `lint-imports` → pass.
- [ ] **Step 5: Commit** — `feat(runtime): roll 1m session bars up to a rule set's timeframe`.

---

### Task 4: Validation as a function, with frozen parameters

**Files:**
- Create: `agent/src/tradex_agent/brain_validate.py`
- Modify: `agent/src/tradex_agent/brain_cli.py` (`validate` calls the function; output and exit codes unchanged)
- Test: `interfaces/tests/agent/test_brain_validate.py`; existing `test_brain_cli.py` stays green unchanged.

**Interfaces:**
- Produces:
  - `class NoVerdict(RuntimeError)` (message is the text `validate` prints after "no verdict: " today, or the "no lake bars…" line)
  - `validate_rules(base: RuleSet, symbols: Sequence[str], timeframe: str, start: date, end: date, *, report_strategy_id: str, db: Path, train_days: int, test_days: int, frozen: bool, bars: Sequence[Candle] | None = None) -> ValidationReport`
    - `frozen=False`: today's behaviour (per-fold grid search; `parameters` = the span's best).
    - `frozen=True`: the per-fold optimize step returns `dict(base.params)`; `parameters=full_params(base.strategy_id, base.params)`. Trial statistics (deflated Sharpe, stability share) are computed from the grid search over the first training span exactly as today.
    - `bars` lets a test inject synthetic bars; `None` loads from the lake.
  - The report is stored under `report_strategy_id`.

- [ ] **Step 1: Write the failing tests** — on synthetic bars: `test_frozen_run_scores_the_files_params` (a spy run function sees only `base.params` in every fold's test run); `test_unfrozen_matches_the_cli` (same report id and verdict as `validate` gives for the same inputs); `test_report_is_stored_under_the_given_id`; `test_too_few_days_raises_no_verdict`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Extract** the body of `brain_cli.validate` into `validate_rules`; `validate` keeps argument parsing, printing and exit codes.
- [ ] **Step 4: Run** `interfaces/tests/agent`, `lint-imports` → pass.
- [ ] **Step 5: Commit** — `refactor(brain): validation as a function; frozen-parameter mode`.

---

### Task 5: MCP tools

**Files:**
- Create: `agent/src/tradex_agent/brain_tools.py`
- Modify: `agent/src/tradex_agent/schemas.py` (`ALLOWED_TOOL_NAMES`, arg models, `TOOL_ARG_MODELS`, `TOOL_SPECS`, the allowlist comment), `agent/src/tradex_agent/server.py` (handlers)
- Test: `interfaces/tests/agent/test_brain_tools.py`; `test_tool_registry.py` and `test_typed_args.py` updated for the six names.

**Interfaces:**
- Consumes: Task 1 module, Task 4 `validate_rules`/`NoVerdict`, `BrainLedger` read methods, `ValidationReportStore.promotion_status`.
- Produces six tools (arguments → result):
  - `brain_list_runs {}` → `{"runs": [ledger.list_runs() rows]}`; `{"runs": []}` when the ledger file does not exist (never creates it).
  - `brain_get_run {run_id}` → `{"run", "versions", "cycles", "proposals", "tried"}` from the ledger's read methods; unknown id is a tool error.
  - `rule_set_save {name, rule_set, symbols, timeframe, note?, source?}` → `{"identity", "path"}`.
  - `rule_set_list {}` → `{"rule_sets": [{name, identity, strategy_id, symbols, timeframe, validation}]}` where `validation` is `passed` / `not_promoted` / `not_evaluated` from the brain store by identity.
  - `rule_set_get {name}` → the file's `to_dict()` plus `identity` and `validation`.
  - `rule_set_validate {name, start, end}` (ISO dates) → `{"identity", "passed", "report_id", "criteria": [...], "failures": [...]}`; a `NoVerdict` is returned as `{"identity", "passed": false, "no_verdict": "<message>"}`. Uses `frozen=True`, `report_strategy_id=identity`, `db=brain_store_path()`, and the `train_days`/`test_days` defaults of the `validate` CLI parser.
- The allowlist comment becomes: read-only tools, plus `rule_set_save` (writes one new file under the rule-set folder) and `rule_set_validate` (writes one report row in the brain store).

- [ ] **Step 1: Write the failing tests** (all through `handle_request` with `tools/call`, runtime dir at `tmp_path`):

```python
def test_tools_list_advertises_the_six_tools()
def test_none_of_the_new_names_is_order_capable()
def test_brain_list_runs_on_a_missing_ledger_creates_no_file()
def test_brain_get_run_returns_the_ledgers_rows()          # ledger seeded via BrainLedger
def test_rule_set_save_writes_one_file_and_returns_identity()
@pytest.mark.parametrize("name", ["../x", "/tmp/x", "x/y"])
def test_rule_set_save_cannot_leave_the_folder(name)        # tool error; no file anywhere under tmp_path
def test_rule_set_save_refuses_extra_keys()                 # e.g. capital
def test_rule_set_validate_stores_a_report_under_the_identity()  # synthetic bars injected by monkeypatching the loader
def test_rule_set_list_shows_validation_status()            # not_evaluated, then the stored verdict
def test_rule_set_validate_no_verdict_is_reported_not_raised()
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** following the existing tool pattern (pydantic arg model per tool, `_call_<name>` handler, spec entry).
- [ ] **Step 4: Run** `interfaces/tests/agent`, `lint-imports` → pass.
- [ ] **Step 5: Commit** — `feat(agent): MCP tools to read brain runs and save, list and validate rule sets`.

---

### Task 6: Config, loader and boot wiring

**Files:**
- Modify: `config/src/tradex_config/schema.py` (`rule_sets: tuple[str, ...] = ()` beside `strategy_ids`, same normalisation), `config/src/tradex_config/env.py` (`TRADEX_RULE_SETS`, documented in the docstring list)
- Create: `runtime/src/tradex_runtime/rule_set_loader.py`
- Modify: `runtime/src/tradex_runtime/startup.py` (`_select_strategies` / `_select_strategy_instances`)
- Test: `config/tests/test_rule_sets_env.py`, `runtime/tests/test_rule_set_loader.py`, `runtime/tests/test_boot_rule_sets.py`

**Interfaces:**
- Consumes: Task 1 (`load_rule_set_file`, `brain_store_path`), Task 2 (`build_gated_strategy`), Task 3 (`BarRollup`), `ValidationReportStore.is_promotable`, `cfg.risk.risk_fraction`, `cfg.feed_instruments`.
- Produces: `load_rule_set_strategies(names: Sequence[str], *, feed_instruments: Sequence[Instrument], session_risk_fraction: Decimal | None, live: bool, report_store_path: Path | None = None) -> list[Any]` raising `ValueError` (boot's existing refusal type) with a message that names the file.

Loader, per name: load the file → check every symbol is in `feed_instruments` → check no symbol is claimed by an earlier name → check `rule_set.risk_fraction == session_risk_fraction` (both must be set) → in live, open the brain store read-only and require `is_promotable(identity)` → `build_gated_strategy(rule_set, {instrument_id: instrument}, interval_seconds=<file timeframe>, strategy_id=identity)` → wrap in `BarRollup` unless the timeframe is `1m`. Log the identity and, in live, the report's date.

Boot: when `cfg.execution.rule_sets` is non-empty —
- paper: example strategies are not wired for this session; the instances are the loader's list.
- live: refuse when `strategy_ids` is also non-empty ("name rule sets or strategies, not both"); otherwise the instances are the loader's list, and the "live mode requires TRADEX_STRATEGY_IDS" refusal does not fire.
- naming neither in live refuses as today.

- [ ] **Step 1: Write the failing tests**

```python
# config
def test_rule_sets_env_is_parsed_trimmed_and_deduplicated()
# loader (files written with Task 1 into tmp runtime dir)
def test_one_rule_set_builds_one_strategy_with_the_identity_id()
def test_a_5m_rule_set_is_wrapped_in_a_rollup_and_a_1m_one_is_not()
def test_missing_or_invalid_file_refuses_naming_it()
def test_symbol_outside_the_feed_refuses_and_names_TRADEX_FEED_INSTRUMENTS()
def test_two_rule_sets_sharing_a_symbol_refuse()
def test_risk_fraction_mismatch_refuses_naming_both_values()
def test_session_without_a_risk_fraction_refuses()
def test_live_without_a_passing_report_refuses()
def test_live_with_a_passing_report_loads()
def test_live_refuses_a_file_edited_after_validation()      # rewrite the JSON by hand -> new hash
# boot (paper broker, synthetic 1m tape, as the existing boot tests build one)
def test_paper_boot_with_a_rule_set_registers_only_it()     # examples absent even with auto_register_examples
def test_live_boot_refuses_rule_sets_together_with_strategy_ids()
def test_orders_and_positions_carry_the_identity_id()       # drive bars until an entry fills; order.strategy_id == identity; registry pause/stop by identity works
def test_live_composition_matches_the_backtest()            # same 1m tape: entries and gate skips equal make_run_fn on the lake-style 5m bars
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** config, loader and the boot branch. If inner signals carry `<strategy>_chart` instead of the identity, fix it in `build_gated_strategy` (Task 2's module) so backtest attribution is unchanged and live attribution is the identity; say so in the report.
- [ ] **Step 4: Run** `config/tests`, `runtime/tests`, `application/tests`, `interfaces/tests/agent`, `lint-imports` → pass.
- [ ] **Step 5: Commit** — `feat(runtime): load named rule sets at boot; live requires a passing report`.

---

### Task 7: Status surface and the owner's instructions

**Files:**
- Modify: `interfaces/src/tradex_interfaces/safety.py` (promotion status for ids starting `ruleset:` is read from the brain store at `brain_store_path()`; all other ids unchanged)
- Modify: `CLAUDE.md` (a short "Rule-set files" block under the standard interfaces: the six tool names, the file location, `TRADEX_RULE_SETS`, and the three boot refusals an operator will meet)
- Test: `interfaces/tests/test_safety_rule_sets.py`

**Interfaces:**
- Consumes: Task 1 `brain_store_path`, `ValidationReportStore`.

- [ ] **Step 1: Write the failing tests** — `test_ruleset_id_reads_the_brain_store` (a passing report under the identity in the brain store → `passed`; none → not evaluated) and `test_other_ids_still_read_the_session_store`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement**; a missing brain store file means not evaluated and creates nothing.
- [ ] **Step 4: Run** `interfaces/tests`, `lint-imports`; run every command the new `CLAUDE.md` block names (`git grep -n` each symbol) → pass.
- [ ] **Step 5: Commit** — `feat(api): safety surface shows a rule set's validation status; docs`.

---

## After the tasks

One end-to-end check by the controller, not a task: with a scratch `TRADEX_RUNTIME_DIR`, save a rule set through `handle_request`, validate it on the real lake, then start the paper server with `TRADEX_RULE_SETS` and confirm the trading-status surface lists the identity. Paper orders only.
