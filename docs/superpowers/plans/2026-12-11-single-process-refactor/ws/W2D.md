# W2D — Risk limits and config (wave 2b)

Consolidated from: master plan §0.2, §0.3, §2, §4, §5 W2D; `corrections.md` Part 1 (C5) and Part 2 (R2–R4, R8; Part 2 wins); `verify/exec-strategy-analytics.md`, `verify/domain-support.md`, `verify/tests.md`; `review.md` A–D; `file-manifest.csv`.

**Status in the tree (checked 2026-12-11).** Not started: `git grep` finds no `load_risk_limits` and no `RiskLimits` class. Wave 1 is landing (W1A is commit `7ec24bf5`), so line numbers quoted from the sources for `risk.py`, `env.py` and `startup.py` have shifted (for example `check_order` was cited at `risk.py:1325`; it is at `risk.py:1322` now). Re-grep before use.

## 1. Goal, wave, order

**Goal.** Risk limits become one frozen `RiskLimits` value, loaded by one function that refuses to start when a required limit is missing, and `RiskManager` takes that value. No limit is ever defaulted. The test-only `RiskManager.check_order` goes.

- **Wave:** 2b, parallel with W2B and W2C.
- **Depends on:** W2A (2a) for the `RiskLimits` type and the anchored runtime-dir resolver in `domain/paths.py`; W1A (wave 1) for the state of `risk.py` and `env.py`; W1D (wave 1) for `config/broker_limits.py`.
- **Merge order in 2b:** **W2D**, W2B, W2C. W2D merges first.
- **At the merge:** INT wires the two production `RiskManager` call sites (R8). The 2b tag waits for that.
- **Feeds:** W3A (`build_pipeline` takes `RiskLimits`; `limits` is mandatory, C6), W4B (desk receives `RiskLimits` as an argument, R7).
- **Live trading (R6 / D7):** allowed at the tagged 2b boundary after the gate and the owner's out-of-sandbox run.

## 2. Files

Manifest: 127 rows with W2D as an owner, all `modify`. No move, no delete, no note on any row. No `NEW_DIRS` entry.

| Directory | Rows | Owners in order | Waves |
|---|---:|---|---|
| `trading/tests/execution/` | 111 | W1A, W2D | 1, 2b |
| `config/tests/` | 8 | W2D | 2b |
| `config/src/tradex_config/` (`__init__.py`, `permissions.py`, `py.typed`, `schema.py`) | 4 | W2D | 2b |
| `config/pyproject.toml` | 1 | W2D | 2b |

Shared files (each listed):

| File | Owners in order | Note |
|---|---|---|
| `config/src/tradex_config/env.py` | W1A, W2D | W1A added `default_persistence_path` here in wave 1; W2D owns the risk parsing |
| `config/src/tradex_config/broker_limits.py` | W1D, W2D | `BrokerIntradayLimits`, split per adapter by W1D. A different thing from `RiskLimits`; do not merge them |
| `execution/src/tradex_execution/risk.py` | W1A, W2D | W1A changed it in wave 1 (live-orders gate, baseline) |
| `trading/tests/execution/**` (111) | W1A, W2D | master §5 narrows W2D to "risk tests only": `test_risk_*.py`, `test_exposure_limits.py`, `test_short_gate.py`, `test_engine_risk_gaps.py`, plus the four `check_order` callers in task 4 |

`config/tests/` files: `test_broker_limits.py`, `test_config_package_import.py`, `test_env_strict.py`, `test_feed_instruments.py`, `test_mode_enum.py`, `test_runtime_dir_resolution.py`, `test_runtime_secret_permissions.py`, `test_secret_file_permissions.py`.

Needed but not owned: `runtime/src/tradex_runtime/startup.py` (W1A, W3B, W3A, W3C), `interfaces/.../routes/chart.py`, `domain/src/tradex_domain/paths.py` and `risk_budget.py` (W2A), `trading/tests/risk_support.py` (INT).

## 3. Consumes / Produces

**Consumes.**
- `RiskLimits` (frozen) from `tradex_domain` (W2A, 2a). The sources do not list its fields.
- `REQUIRED_RISK_LIMITS` (`domain/risk_budget.py:45`), `RiskBudget` (`:55`), `resolve_strategy_id` (`:77`).
- Today's behaviour to keep: boot refuses without limits (`MissingRiskLimitError`, `config/schema.py:295-312`, raise at `:292`); `RiskConfig.from_env()` reads `os.environ` (`env.py:55`, risk parsing `env.py:108-130`).
- The anchored runtime-dir resolver in `domain/paths.py` (W2A T10). `config/schema.py:26,134,541` only delegate to it.

**Produces (after all corrections).**
- `load_risk_limits(env: Mapping[str, str]) -> RiskLimits` in `tradex_config`. **No defaults.** A missing required limit refuses boot, in every mode that builds a `RiskManager` (C5).
- `RiskManager(limits: RiskLimits, ...)`. Providers, clock, metrics and stores stay keyword arguments beside `limits` (verify exec contract row).
- For one wave: `RiskManager` also accepts its old limit keywords, so `startup.py` and `chart.py` keep working until INT rewires them (verify domain E17; verify exec cross-ownership).
- `RiskManager.check_order` removed.

## 4. Tasks

1. **`load_risk_limits(env) -> RiskLimits`, fail closed.** One parser: `RiskConfig.from_env()` calls it, or two parsers exist (verify domain C6). The `cash_provider` callable and the `budgets` dict (`schema.py:166,171`) cannot sit in a frozen value; they stay loader/constructor inputs (verify domain C5). `RiskLimits` must not become a third limits holder: remove `RiskConfig`'s limit fields in the same change, or keep `RiskConfig` only as the loader's input (verify exec contract row; verify domain M12). Files: `config/.../env.py`, `schema.py`, `__init__.py`, `config/tests/`. Test: the sources name none. Proof: a refusal per entry in `REQUIRED_RISK_LIMITS` (in `config/tests/`) and the 2b gate test. [plan W2D T1; corr C5; verify domain C5, C6, M12]
2. **`RiskManager` takes `RiskLimits`.** Keep the non-limit keywords. Accept both shapes for one wave. Property test: no approval above any limit. Blocked on the `allow_short` ruling (section 9, Q1). Files: `execution/.../risk.py`, risk tests under `trading/tests/execution/`. Test: property test, unnamed in the sources. [plan W2D T2; verify domain E17; verify exec contract row]
3. **Delete `RiskManager.check_order`.** W0V confirmed it is test-only (`leads.md` §2). Callers: `trading/tests/execution/test_c3_metrics.py`, `test_engine_gaps.py`, `test_exposure_limits.py`, `test_risk_reservations.py`. Those are W2D rows, but existing assertions are not edited silently: name each changed call site in the hand-off. Files: `risk.py`, those four tests. Test: none named; proof is zero callers left and the four files green through `check`. [plan §0.3 W2D T4; 0009 A7; verify exec contract row]
4. **Hand INT the wiring.** Write the exact change for the two call sites: `runtime/startup.py:1192-1225` (the only production `RiskManager(...)` call) and `routes/chart.py:259` (`RiskManager()` with no limits). INT applies both at the 2b merge and removes the old keywords. Test (INT's gate): `test_every_configured_limit_reaches_risk_manager`. [corr R8; review D5; verify exec cross-ownership]

Rules that apply to every task (master §0.3): a regression that cannot be made to fail is reported BLOCKED; existing assertions are not edited; a test that pins a defect is named in the report.

## 5. Shims and hand-off notes

**Shims to leave.**
- The old limit keywords on `RiskManager.__init__`, for one wave. List it in the hand-off with its two foreign callers. INT removes it when it rewires them. If both `limits=` and old keywords are passed, that must be an error or `limits` must win; it must never be silent.
- `RiskConfig.from_env` stays importable and delegates to `load_risk_limits` while foreign callers still use it.

**Shims to remove.** None.

**Tests of other owners W2D is expected to break** (`verify/tests.md`; W2D edits none and lists each with the reason):
- W2C-owned: `trading/tests/strategy/test_extensions_discovery.py`, `test_strategy_spec.py` import `config/schema.py`.
- No test owner active in 2b: 78 files, of which 38 under `trading/tests/runtime/` import `config` or `risk`. Integrator only.
- `trading/tests/risk_support.py` (INT) builds `AppConfig` and risk limits for 60 test files in 8 directories, plus `config/tests/test_secret_file_permissions.py:127,143,163` and `tests/runtime_audit/test_phase1_bootstrap.py:14`. A change of limit shape lands there; W2D does not own it.

**W2D-owned tests that other 2b workstreams can break:** `test_engine_gaps.py` (W2B `engine`), `test_strategy_id_attribution.py` (W2B `trade_metrics`, W2C `__init__`).

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| corr C5 / verify domain C5: "documented defaults" contradicts fail closed | task 1: no defaults |
| verify domain C5: `cash_provider` callable and `budgets` dict cannot live in a frozen type | task 1 |
| verify domain C6: `from_env()` must call the new function or two parsers exist | task 1 |
| verify exec contract row / review B exec: `RiskLimits` becomes a third limits holder | task 1 |
| verify domain M12: four holders today (`RiskConfig`, `RiskBudget`, `RiskPolicy` at `research.py:1751`, manager keywords) | `RiskConfig` and the keywords: tasks 1, 2. `RiskBudget` and `RiskPolicy` are W2A files: OPEN (Q3) |
| verify exec contract row / review B exec: `RiskManager` and `RiskConfig` disagree on `allow_short` (True vs False, `risk.py:56-62`) | OPEN (Q1) |
| verify exec contract row: constructor also takes providers, clock, metrics, stores | task 2: kept as keywords |
| verify exec contract row: `check_order` test-only, deletion edits four test files | task 3 |
| review D5 / verify exec cross-ownership / verify domain E17: `startup.py:1192-1225` and `chart.py:259` are not W2D's; no test that every limit reaches the manager | task 4 + shim; INT at merge (R8) |
| review C3 / verify domain E5, M17 / verify exec cross-ownership: W2D T3 (`runtime_dir`) is implemented in `domain/paths.py` | moved to W2A T10 (R2–R4); see section 7 |
| verify domain E16: `broker_limits.py` should be W1D's first, layer data | fixed in the manifest (W1D, W2D) |
| review B brokers cross-ownership 5: `market_data` limits consumers read the singleton | not W2D: W1D and W1B T9, wave 1 |
| verify domain M8: third verdict type `RiskCheckResult` (`risk.py:39`) "waits for W2D" | OPEN (Q4) |
| review A §2: "limits loaded once per trading day, a change is an event" has no task | OPEN (Q2) |
| verify exec cross-ownership: W2D and W1A both edit `trading/tests/execution/` | dropped: different waves |
| verify exec cross-ownership: `config/schema.py:324` `PersistenceConfig` if W1A needs its default changed | INT at merge; W2D inherits whatever landed in wave 1 |
| verify exec Exceptions: `trading/tests/risk_support.py` must move with its importers | dropped: D9, no move. Its ownership problem is OPEN (Q5) |
| verify exec Exceptions: `*/py.typed` should be untouched | dropped: W2D has no task on `config/.../py.typed`; leave it |
| verify tests: 2b collisions and 78 unowned importers | INT at merge (list in section 5) |
| verify tests: `risk_support.py` "W2D will want to edit it and does not own it" | OPEN (Q5) |
| review C10: plan §5 "Files" line says `config/**` and "risk tests only" | the manifest is the truth; the narrowing is kept as guidance in section 2 |
| brief check item 16: INT merge edits land in files INT does not own (`startup.py:1192`, `chart.py:259`) | OPEN (Q6) |

## 7. Out of scope / moved elsewhere

- **`AppConfig.runtime_dir` anchored (master §0.3 W2D T3, R19):** moved to **W2A T10**; the code is `domain/paths.py`. Its test `test_runtime_dir_is_absolute_from_any_cwd` goes with it. W2D only confirms `config/schema.py:26,134,541` still delegate (see Q7 for the test file).
- Defining `RiskLimits`, `KillState`, `DayState`: W2A T1.
- One `RiskDecision` (R20): L0.8 and W2A T5.
- `BrokerIntradayLimits` and per-adapter limits: W1D; `SyncService` using the right broker's limits: W1B T9.
- Durable daily-loss baseline, admission, kill switch, order gate: W1A (wave 1, landed).
- Rewiring `startup.py` and `chart.py`: INT at the 2b merge. Removing the old keywords for good: INT, then W3A's `build_pipeline` in 3b.
- Thresholds for plan promotion "from `RiskLimits`, not from the prompt" (master §0.5): wave 6, consumer only.
- Moving tests beside packages: dropped (D9).

## 8. Gate to hand off

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W2D <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest config/tests trading/tests/execution tests/golden -q -m "not live"
```

- Own worktree, `uv sync --frozen`, and the path assert from master §2 pass before the first test run.
- A refusal is shown for each required limit; the property test is green; no path in the new code can default a limit.
- `startup.py` and `chart.py` still work unmodified on the W2D branch (the shim).
- Hand-off lists: the shim and its two callers; the exact wiring change for INT; each `check_order` call site changed, by file; every foreign test now failing, with the reason.
- Golden-day hashes unchanged, or each change listed with its reason.
- A fresh reviewer has read the diff against section 3.
- Wave gate (INT, after wiring): `test_every_configured_limit_reaches_risk_manager`.

## 9. Open questions

- **Q1. `allow_short` default.** `RiskManager` defaults it True, `RiskConfig` False, on purpose (`risk.py:56-62`). With one `RiskLimits` and no defaults, one of them is the truth. Verify says "must say which"; no layer says. Task 2 cannot finish until this is ruled. It changes which orders are approved.
- **Q2. "Limits loaded once per trading day; a change is an event"** (design §2, review A). No task, no event name, no owner in any layer. W2A declares later-wave events but none for this. Assign it or record it dropped.
- **Q3. `RiskBudget` and `RiskPolicy`.** Verify domain M12 names them as limits holders that should fold into `RiskLimits`. Both are in `domain/` (W2A); no W2A or W2D task covers them.
- **Q4. `RiskCheckResult`.** Verify domain M8: the third risk-verdict type "waits for W2D". R20's one-`RiskDecision` task is W2A T5 and does not reach `risk.py`. No task tells W2D to merge or keep it.
- **Q5. `trading/tests/risk_support.py`** is INT's row. A new limit shape almost certainly changes it, and 60-plus test files depend on it. Either W2D is granted the file for 2b or INT edits it at the merge from W2D's written diff.
- **Q6. INT's wiring edits.** `startup.py` and `routes/chart.py` are not INT rows in the manifest, so `check_ownership.py` has no rule that allows the R8 wiring. Needs a stated exception.
- **Q7. `config/tests/test_runtime_dir_resolution.py`** is a W2D row, but the task it tests moved to W2A T10 (2a). If W2A's change breaks it in 2a, only INT can fix it then. The sources do not say which file holds `test_runtime_dir_is_absolute_from_any_cwd`.
- **Q8. Scope of the 111 shared tests.** The manifest lets W2D edit all of `trading/tests/execution/`; master §5 says "risk tests only". They differ in breadth, not in permission; W2D should stay inside the narrower list unless task 3 needs more.
