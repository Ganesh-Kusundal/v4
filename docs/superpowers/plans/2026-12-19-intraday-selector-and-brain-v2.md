# Intraday Stock Selector & Strategy Brain v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a zero-drift, point-in-time intraday stock selection engine across the ~501-stock datalake and connect it to Strategy Brain and live/paper promotion so Brain discovers and validates stock-selection rules and entry/exit strategy rules together.

**Architecture:** The pure selector contract (`SelectorSpec`, `IntradayCandidate`, `DailyWatchlist`, `rank_intraday_candidates`) lives in `tradex_domain` (stdlib-only) so `tradex_market_data` (DuckDB batch screener over `data/ohlcv/`), `tradex_strategy` (`RuleGate` watchlist gate), `tradex_application` (`build_gated_strategy`, `RuleSetFile`), and `tradex_runtime` (`rule_set_loader`) share one scoring/ranking kernel with zero import-boundary violations. Strategy Brain (`tradex_replay` + `tradex_agent`) runs the DuckDB selector per slice, loads only the union of selected symbols plus warmup into `BacktestEngine`, and validates the surviving rule set once on the locked holdout.

**Tech Stack:** Python 3.13 (dataclasses, Decimal, sqlite3, argparse, pytest), DuckDB (Parquet datalake queries), FastAPI + Pydantic (`/api/brain`), existing `tradex_*` workspace packages.

**Spec:** Architectural review in conversation + base Brain spec `docs/superpowers/specs/2026-12-17-strategy-brain-design.md` and `docs/superpowers/specs/2026-12-18-brain-to-algo-design.md`.

## Global Constraints

- No new workspace package; `tests/test_import_boundaries.py` must stay green:
  - `domain` imports stdlib only.
  - `market_data` imports only `tradex_domain`, `tradex_config`, `tradex_observability`.
  - `strategy` imports only `tradex_domain`, `tradex_analytics`.
  - `interfaces` never imports `tradex_replay.brain` or `tradex_replay.validation`.
- Zero drift across Backtest, Replay, Paper, and Live: DuckDB batch selection and incremental live 1m-bar selection must emit identical `DailyWatchlist` picks and rank order.
- Strict causality: selection at `scan_time` reads only bars with `timestamp.time() <= scan_time` and prior completed days; entries are only allowed on bars with `timestamp.time() > scan_time`. Exits, stops, and square-offs are never blocked by the watchlist.
- Backward compatibility: all existing runs in `runtime/brain/brain.sqlite` and all existing `RuleSet` / `RuleSetFile` JSON hashes must remain valid and byte-for-byte unchanged when `selector is None`.
- Preserve `protective_request()`'s documented default degrade-to-unprotected contract (`CLAUDE.md`); strict gap-through-stop refusal is opt-in via `strict_brackets: bool = False`.
- Preserve `vibe-trading/frontend/lib/brain.ts` TypeScript `HardRails.square_off: string` contract (render `square_off=None` as `"off"` in `HardRailsDto`).
- Money and numeric thresholds use `Decimal` in domain objects; lake timestamps are IST-naive.
- Run tests with `.venv/bin/pytest <paths> -q` (use `PYTHONPATH=.` for `trading/tests/parity/`).
- Stage files explicitly by name; do not touch unrelated uncommitted files in the working tree.

## Review Focus

1. **Historical `RuleSet` hash & ledger backward compatibility:** A `RuleSet` with `selector=None` must produce the exact pre-change SHA-256 `rule_hash`, and pre-existing `brain_run` rows lacking `square_off` must deserialize cleanly in `config_from_dict()` and `GET /api/brain/runs/{run_id}` — pinned in Tasks 1 and 5.
2. **Selector look-ahead bias:** Mutating or truncating bars strictly after `scan_time` must never change `DailyWatchlist.picks`, and a signal emitted on the `scan_time` bar itself must be blocked as `"pre_scan"` — pinned in Tasks 4 and 5.
3. **DuckDB batch vs incremental live parity & `kind='EQ'` rows:** The DuckDB batch selector and live incremental 1m-bar aggregator must agree on picks and tie-break order even when equity rows carry `kind='EQ'` (as observed on `RELIANCE` `2026-12-16`) — pinned in Task 4.
4. **Gap-through-stop protection contract:** With `strict_brackets=True`, a BUY signal whose next-bar open is `<= stop` is refused cleanly as `"gap_through_stop"` instead of submitting unprotected; with `strict_brackets=False` (default), existing degrade-to-unprotected behavior is unchanged — pinned in Task 2.
5. **Watchlist never traps open positions:** A symbol picked on day `d` and still open on day `d+1` (when not in `watchlist(d+1)`) or at `15:00` square-off must still allow exit signals (`reduce_only=True` or opposing direction) through `RuleGate` — pinned in Task 5.

## File Structure

| File | Responsibility |
|---|---|
| `replay/src/tradex_replay/brain.py` | Add `square_off: str \| None = DEFAULT_SQUARE_OFF` to `BrainConfig` |
| `replay/src/tradex_replay/brain_worker.py` | Deserialize `square_off` safely in `config_from_dict()` |
| `agent/src/tradex_agent/brain_cli.py` | Pass `square_off` into `BrainConfig` and `_runs_for()`; add `--universe` and `--selector` CLI flags |
| `interfaces/src/tradex_interfaces/routes/brain.py` | Read `config.get("square_off")` in `get_run()` (`"off"` when `None`); add optional `selector` to `RuleSetDto` |
| `strategy/src/tradex_strategy/core/decision_pipeline.py` | Opt-in `strict_brackets: bool = False` refusing invalid/gap-through-stop brackets |
| `replay/src/tradex_replay/backtest.py` | Plumb `strict_brackets: bool = False` to `DecisionPipeline` |
| `domain/src/tradex_domain/selector.py` | Pure stdlib `SelectorSpec`, `IntradayCandidate`, `DailyWatchlist`, `rank_intraday_candidates()` |
| `market_data/src/tradex_market_data/intraday_selector.py` | DuckDB batch selector over `data/ohlcv/` delegating ranking to `rank_intraday_candidates()` |
| `interfaces/src/tradex_interfaces/routes/lake_query.py` | Delegate intraday screener CTE/ranking to `intraday_selector.py` (eliminate duplicate SQL) |
| `strategy/src/tradex_strategy/core/rule_gate.py` | Support optional `watchlist` + `scan_time` gating (`"pre_scan"`, `"not_in_watchlist"`) |
| `domain/src/tradex_domain/rule_set.py` | Add optional `selector: SelectorSpec \| None = None` + `selector.*` menu specs without breaking old hashes |
| `application/src/tradex_application/rule_set_strategy.py` | Pass `watchlist` / `scan_time` into `RuleGate` inside `build_gated_strategy()` |
| `agent/src/tradex_agent/brain_runs.py` | Dynamic-universe `make_run_fn()` resolving daily watchlists via DuckDB and loading union of picked symbols + warmup |
| `application/src/tradex_application/rule_set_files.py` | Support optional `universe` + `selector` in `RuleSetFile` and `identity` content hash |
| `runtime/src/tradex_runtime/rule_set_loader.py` | Boot paper/live rule sets carrying `selector` using live `rank_intraday_candidates()` |
| `trading/tests/parity/test_selector_parity.py` | DuckDB batch vs incremental 1m-bar selector parity & causality test |

---

### Task 1: Persist `square_off` in `BrainConfig`, Worker, CLI & Brain API

**Files:**
- Modify: `replay/src/tradex_replay/brain.py:48-61`
- Modify: `replay/src/tradex_replay/brain_worker.py:32-48`
- Modify: `agent/src/tradex_agent/brain_cli.py:195-206,254-292`
- Modify: `interfaces/src/tradex_interfaces/routes/brain.py:360-374`
- Test: `replay/tests/test_brain_worker.py`
- Test: `interfaces/tests/agent/test_brain_cli.py`
- Test: `interfaces/tests/routes/test_brain_routes.py`

**Interfaces:**
- Consumes: `DEFAULT_SQUARE_OFF` (`tradex_domain.constants`).
- Produces:
  - `BrainConfig.square_off: str | None = DEFAULT_SQUARE_OFF` (persisted in `brain_run.config` JSON).
  - `config_from_dict(data)` accepts both legacy dicts without `"square_off"` (defaults to `DEFAULT_SQUARE_OFF`) and new dicts with `"square_off": None | "15:00"`.
  - `HardRailsDto.square_off` returns `"off"` when stored `square_off` is `None`, keeping the TypeScript `string` contract.

- [ ] **Step 1: Write failing tests for `square_off` persistence, legacy deserialization, worker wiring, and API `"off"` display**

Add tests in `replay/tests/test_brain_worker.py`, `interfaces/tests/agent/test_brain_cli.py`, and `interfaces/tests/routes/test_brain_routes.py`:
```python
def test_config_from_dict_preserves_none_square_off_and_defaults_legacy():
    legacy = {
        "symbols": ["RELIANCE"], "timeframe": "5m",
        "start": "2024-01-01", "end": "2026-01-01",
    }
    assert config_from_dict(legacy).square_off == DEFAULT_SQUARE_OFF
    swing = {**legacy, "timeframe": "1d", "square_off": None}
    assert config_from_dict(swing).square_off is None

def test_runs_for_forwards_config_square_off(monkeypatch):
    captured = []
    monkeypatch.setattr(brain_cli, "make_run_fn", lambda **kw: captured.append(kw) or kw)
    cfg = BrainConfig(symbols=("RELIANCE",), timeframe="1d",
                      start=date(2024, 1, 1), end=date(2026, 1, 1), square_off=None)
    brain_cli._runs_for(cfg)
    assert all(c["square_off"] is None for c in captured)

def test_get_run_renders_none_square_off_as_off(tmp_path):
    # create run with square_off=None in BrainLedger -> GET /api/brain/runs/{run_id}
    assert body["hard_rails"]["square_off"] == "off"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest replay/tests/test_brain_worker.py interfaces/tests/agent/test_brain_cli.py interfaces/tests/routes/test_brain_routes.py -k "square_off" -v`
Expected: FAIL (`TypeError: BrainConfig.__init__() got an unexpected keyword argument 'square_off'`).

- [ ] **Step 3: Implement `BrainConfig.square_off` across `brain.py`, `brain_worker.py`, `brain_cli.py`, and `routes/brain.py`**

- In `replay/src/tradex_replay/brain.py`: import `DEFAULT_SQUARE_OFF` from `tradex_domain.constants`; add `square_off: str | None = DEFAULT_SQUARE_OFF` to `BrainConfig`.
- In `agent/src/tradex_agent/brain_cli.py`: pass `square_off=square_off` into `BrainConfig(...)` in `run()`, pass `square_off=config.square_off` in `_runs_for(config)`, and in `_replay_mismatch()` default missing `square_off` in `theirs` to `DEFAULT_SQUARE_OFF` so old `--replay` runs still match.
- In `interfaces/src/tradex_interfaces/routes/brain.py:367`: compute `raw_sq = config.get("square_off", DEFAULT_SQUARE_OFF)` and pass `square_off="off" if raw_sq is None else str(raw_sq)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest replay/tests/test_brain_worker.py interfaces/tests/agent/test_brain_cli.py interfaces/tests/routes/test_brain_routes.py -q`
Expected: PASS (all existing + new tests green).

- [ ] **Step 5: Commit**

```bash
git add replay/src/tradex_replay/brain.py replay/src/tradex_replay/brain_worker.py agent/src/tradex_agent/brain_cli.py interfaces/src/tradex_interfaces/routes/brain.py replay/tests/test_brain_worker.py interfaces/tests/agent/test_brain_cli.py interfaces/tests/routes/test_brain_routes.py
git commit -m "fix(brain): persist square_off in BrainConfig, worker, and Brain API"
```

---

### Task 2: Opt-In Strict Bracket Guard Against Gap-Through-Stop Entries

**Files:**
- Modify: `strategy/src/tradex_strategy/core/decision_pipeline.py:28-60`
- Modify: `strategy/src/tradex_strategy/core/engine.py` (pass `strict_brackets` to `DecisionPipeline`)
- Modify: `application/src/tradex_application/pipeline.py` (add `strict_brackets: bool = False` to `ExecutionKnobs` / `build_pipeline`)
- Modify: `replay/src/tradex_replay/backtest.py` (plumb `strict_brackets: bool = False`)
- Modify: `agent/src/tradex_agent/brain_runs.py:79-101` (enable `strict_brackets=True` in Brain runs)
- Test: `strategy/tests/test_decision_pipeline_strict_brackets.py`

**Interfaces:**
- Consumes: `signal_levels`, `is_valid_bracket`, `protective_request` (`tradex_strategy.core.brackets`).
- Produces:
  - `DecisionPipeline(sizer, *, strict_brackets: bool = False)`: when `strict_brackets=True` and `signal` declares `(stop, target)` that fail `is_valid_bracket(signal.direction, entry_price, stop, target)`, logs warning with `"gap_through_stop"` and returns `None` instead of submitting an unprotected order.
  - Default `strict_brackets=False` preserves the `CLAUDE.md` degrade-to-unprotected contract for all existing callers.

- [ ] **Step 1: Write failing tests for `strict_brackets=True` refusal and `strict_brackets=False` compatibility**

Create `strategy/tests/test_decision_pipeline_strict_brackets.py`:
```python
def test_strict_brackets_refuses_gap_through_stop_buy():
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=1020.0, target=5000.0)
    req = DecisionPipeline(sizer, strict_brackets=True).build_request(sig, Price(Decimal("1007.0")), "ema_cross_long")
    assert req is None

def test_default_strict_brackets_false_preserves_unprotected_degradation():
    sig = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=1020.0, target=5000.0)
    req = DecisionPipeline(sizer).build_request(sig, Price(Decimal("1007.0")), "ema_cross_long")
    assert req is not None and not isinstance(req, BracketOrderRequest)

def test_strict_brackets_allows_valid_bracket_and_unbracketed_signals():
    valid = build_signal(INSTRUMENT, OrderSide.BUY, "ema_cross_up", stop=990.0, target=1050.0)
    plain = build_signal(INSTRUMENT, OrderSide.BUY, "sma_cross")
    pipe = DecisionPipeline(sizer, strict_brackets=True)
    assert isinstance(pipe.build_request(valid, Price(Decimal("1000.0")), "ema_cross_long"), BracketOrderRequest)
    assert pipe.build_request(plain, Price(Decimal("1000.0")), "sma_cross") is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest strategy/tests/test_decision_pipeline_strict_brackets.py -v`
Expected: FAIL (`TypeError: DecisionPipeline.__init__() got an unexpected keyword argument 'strict_brackets'`).

- [ ] **Step 3: Implement `strict_brackets` in `DecisionPipeline`, `ReactiveStrategyEngine`, `pipeline.py`, `backtest.py`, and `brain_runs.py`**

- Check `stop, target = signal_levels(signal)` inside `DecisionPipeline.build_request()` *before* calling `protective_request()`; when `self._strict_brackets` and `(stop is not None or target is not None)` and not `(stop is not None and target is not None and is_valid_bracket(signal.direction, entry_price, stop, target))`, log warning (`"%s: refused %s — gap_through_stop ..."`) and return `None`.
- Plumb `strict_brackets: bool = False` through `ExecutionKnobs`, `build_pipeline()`, `BacktestEngine.__init__()`, and pass `strict_brackets=True` in `brain_runs.make_run_fn()`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest strategy/tests/test_decision_pipeline_strict_brackets.py strategy/tests/test_ema_cross_long.py interfaces/tests/agent/test_brain_runs.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add strategy/src/tradex_strategy/core/decision_pipeline.py strategy/src/tradex_strategy/core/engine.py application/src/tradex_application/pipeline.py replay/src/tradex_replay/backtest.py agent/src/tradex_agent/brain_runs.py strategy/tests/test_decision_pipeline_strict_brackets.py
git commit -m "feat(strategy): add opt-in strict_brackets guard against gap-through-stop entries"
```

---

### Task 3: Pure Domain Intraday Selector Contract (`tradex_domain.selector`)

**Files:**
- Create: `domain/src/tradex_domain/selector.py`
- Test: `domain/tests/test_selector.py`

**Interfaces:**
- Consumes: stdlib only (`dataclasses`, `datetime`, `decimal`, `hashlib`, `json`, `re`, `typing`).
- Produces:
  - `SelectorError(ValueError)`
  - `SELECTOR_RANK_CHOICES = ("rel_vol", "pre_ret", "gap_pct", "orb_strength")`
  - `SelectorSpec` (frozen dataclass):
    - `scan_time: str = "09:45"` (`09:20 <= scan_time <= 11:30`)
    - `rank_by: str = "rel_vol"` (one of `SELECTOR_RANK_CHOICES`)
    - `top_k: int = 5` (`1 <= top_k <= 15`)
    - `direction: str = "long"` (`"long" | "short" | "both"`)
    - `min_price: Decimal = Decimal("50")`
    - `max_price: Decimal | None = None`
    - `vol_lookback_days: int = 14` (`3 <= vol_lookback_days <= 60`)
    - `above_sma_days: int | None = 20` (`None` or `5 <= n <= 200`)
    - `gap_min_pct: Decimal | None = None`
    - `gap_max_pct: Decimal | None = None`
    - `pre_ret_min_pct: Decimal | None = None`
    - `pre_ret_max_pct: Decimal | None = None`
    - `rel_vol_min: Decimal | None = Decimal("1.5")`
    - `close_pos_min: Decimal | None = None`
    - Methods: `to_dict() -> dict[str, Any]`, `from_dict(data: Mapping[str, Any]) -> SelectorSpec`, property `selector_hash -> str`.
  - `IntradayCandidate` (frozen dataclass): `symbol: str`, `day: date`, `open_px: Decimal`, `scan_px: Decimal`, `hi_scan: Decimal`, `lo_scan: Decimal`, `prev_close: Decimal`, `prev_sma: Decimal | None`, `scan_volume: int`, `avg_scan_volume: Decimal`, `hist_vol_count: int`, computed properties `gap_pct`, `pre_ret_pct`, `rel_vol`, `close_pos`, `orb_strength` (`pre_ret_pct * rel_vol`).
  - `DailyWatchlist` (frozen dataclass): `day: date`, `scan_time: str`, `picks: tuple[str, ...]`, `scores: Mapping[str, Decimal]`.
  - `rank_intraday_candidates(candidates: Sequence[IntradayCandidate], spec: SelectorSpec, *, day: date) -> DailyWatchlist`: deterministic filter + sort + top-K truncation (tie-broken by `pre_ret_pct` in direction, then `rel_vol DESC`, then `symbol ASC`).

- [ ] **Step 1: Write failing tests for `SelectorSpec` validation/hashing and `rank_intraday_candidates()` determinism**

Create `domain/tests/test_selector.py`:
```python
def test_selector_spec_round_trip_and_bounds():
    spec = SelectorSpec(scan_time="09:45", rank_by="rel_vol", top_k=5, rel_vol_min=Decimal("1.5"))
    assert SelectorSpec.from_dict(spec.to_dict()) == spec
    with pytest.raises(SelectorError):
        SelectorSpec(scan_time="15:00")  # outside 09:20..11:30
    with pytest.raises(SelectorError):
        SelectorSpec(top_k=0)

def test_rank_intraday_candidates_filters_sorts_and_tiebreaks_deterministically():
    # long direction filters above_sma_days, min_price, rel_vol_min, ranks top_k with symbol ASC tiebreak
    wl = rank_intraday_candidates([c_low_vol, c_tie_b, c_tie_a, c_top], SelectorSpec(top_k=2, rel_vol_min=Decimal("1.5")), day=date(2026, 1, 2))
    assert wl.picks == ("TOP", "A_TIE")

def test_rank_intraday_candidates_short_direction_sorts_pre_ret_ascending():
    wl = rank_intraday_candidates([c_up, c_down_big, c_down_small], SelectorSpec(direction="short", rank_by="pre_ret", top_k=2, rel_vol_min=None, above_sma_days=None), day=date(2026, 1, 2))
    assert wl.picks == ("DOWN_BIG", "DOWN_SMALL")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest domain/tests/test_selector.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'tradex_domain.selector'`).

- [ ] **Step 3: Implement `domain/src/tradex_domain/selector.py`**

Implement `SelectorSpec`, `IntradayCandidate`, `DailyWatchlist`, and `rank_intraday_candidates()` using stdlib only; for `direction == "both"`, rank by `abs(pre_ret_pct)` / `abs(gap_pct)` / `rel_vol` / `abs(orb_strength)` and keep `above_sma_days` neutral.

- [ ] **Step 4: Run tests + import boundary test**

Run: `.venv/bin/pytest domain/tests/test_selector.py tests/test_import_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add domain/src/tradex_domain/selector.py domain/tests/test_selector.py
git commit -m "feat(domain): add pure SelectorSpec, DailyWatchlist, and rank_intraday_candidates"
```

---

### Task 4: DuckDB Batch Intraday Selector & Live Incremental Parity Gate

**Files:**
- Create: `market_data/src/tradex_market_data/intraday_selector.py`
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py:609-781` (reuse canonical helper where compatible)
- Create: `trading/tests/parity/test_selector_parity.py`
- Test: `market_data/tests/test_intraday_selector.py`

**Interfaces:**
- Consumes: `SelectorSpec`, `IntradayCandidate`, `DailyWatchlist`, `rank_intraday_candidates` (`tradex_domain.selector`).
- Produces:
  - `select_intraday_watchlists(lake_root: Path, spec: SelectorSpec, start: date, end: date, *, symbols: Sequence[str] | None = None) -> dict[date, DailyWatchlist]`
  - `build_candidates_from_bars(bars: Sequence[Candle], *, baseline: Mapping[str, PriorDayStats], day: date, scan_time: str) -> list[IntradayCandidate]` (the incremental/live path over `1m` bars up to `scan_time`, sharing `rank_intraday_candidates()`).
  - `PriorDayStats(prev_close: Decimal, prev_sma: Decimal | None, avg_scan_volume: Decimal, hist_vol_count: int)`.

- [ ] **Step 1: Write failing unit and parity tests (including `kind='EQ'`, strict causality, and DuckDB-vs-live parity)**

Create `market_data/tests/test_intraday_selector.py` and `trading/tests/parity/test_selector_parity.py`:
```python
def test_duckdb_selector_matches_incremental_live_bars_and_ignores_post_scan_bars(tmp_path):
    # Write 20 trading days of 1m parquet across 6 symbols (including one partition with kind='EQ')
    # Compare select_intraday_watchlists() vs build_candidates_from_bars() + rank_intraday_candidates()
    assert duckdb_wl[target_day].picks == live_wl.picks
    # Mutate all bars with time > scan_time dramatically on target_day and re-run
    assert select_intraday_watchlists(tmp_path, spec, target_day, target_day)[target_day].picks == live_wl.picks
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest market_data/tests/test_intraday_selector.py trading/tests/parity/test_selector_parity.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'tradex_market_data.intraday_selector'`).

- [ ] **Step 3: Implement `market_data/src/tradex_market_data/intraday_selector.py`**

- Compute per-symbol daily baseline (`prev_day_close`, `prev_sma`, `avg_vol_scan`, `hist_vol_count`) and opening-window aggregates (`tm >= '09:15:00' AND tm <= scan_time`) in DuckDB over only the needed monthly parquet partitions (`start - max(vol_lookback, sma_days)*2 calendar days .. end`), accepting equity rows where `lower(kind) IN ('equity', 'eq')` and excluding index symbols (`lower(kind) = 'index'`).
- Construct `IntradayCandidate` rows per trading day and call `rank_intraday_candidates(day_candidates, spec, day=dt)` so **all** filtering/ranking/tie-breaking math has a single source of truth.
- Implement `build_candidates_from_bars()` for live/paper 1m bars using identical rounding/expressions.

- [ ] **Step 4: Run unit, parity, and boundary tests**

Run: `PYTHONPATH=. .venv/bin/pytest market_data/tests/test_intraday_selector.py trading/tests/parity/test_selector_parity.py tests/test_import_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add market_data/src/tradex_market_data/intraday_selector.py market_data/tests/test_intraday_selector.py trading/tests/parity/test_selector_parity.py
git commit -m "feat(market_data): add DuckDB intraday selector with live incremental parity gate"
```

---

### Task 5: Wire `DailyWatchlist` into `RuleGate` and `RuleSet` (Hash-Compatible)

**Files:**
- Modify: `domain/src/tradex_domain/rule_set.py:64-269`
- Modify: `strategy/src/tradex_strategy/core/rule_gate.py:70-232`
- Modify: `application/src/tradex_application/rule_set_strategy.py:68-95`
- Modify: `interfaces/src/tradex_interfaces/routes/brain.py:138-154`
- Test: `domain/tests/test_rule_set_selector.py`
- Test: `strategy/tests/test_rule_gate.py`

**Interfaces:**
- Consumes: `SelectorSpec`, `DailyWatchlist` (`tradex_domain.selector`).
- Produces:
  - `RuleSet.selector: SelectorSpec | None = None`.
  - **Hash invariant:** `RuleSet.rule_hash` omits `"selector"` when `self.selector is None`, preserving 100% identical SHA-256 hashes for all historical runs and `RuleSetFile`s.
  - `SELECTOR_MENU: Mapping[str, FieldSpec]` (`selector.scan_time`, `selector.rank_by`, `selector.top_k`, `selector.rel_vol_min`, `selector.gap_max_pct`, `selector.close_pos_min`) supported by `apply_diff()` and `diff_between()` when `base.selector is not None`.
  - `RuleGate(inner, rules, *, watchlist: Callable[[date], frozenset[str] | None] | None = None, scan_time: time | None = None)`: blocks entries with `"pre_scan"` on `now.time() <= scan_time` and `"not_in_watchlist"` when symbol not in `watchlist(now.date())`; never blocks exits.
  - `build_gated_strategy(..., watchlist=None, scan_time=None)`.

- [ ] **Step 1: Write failing tests pinning legacy hash invariance, `selector.*` diffs, `"pre_scan"`, `"not_in_watchlist"`, and unblocked exits**

Create `domain/tests/test_rule_set_selector.py` and extend `strategy/tests/test_rule_gate.py`:
```python
def test_rule_set_hash_is_unchanged_when_selector_is_none():
    expected = RuleSet("sma_cross", {"fast": 5, "slow": 20}).rule_hash  # pin exact pre-change hex digest!
    assert RuleSet("sma_cross", {"fast": 5, "slow": 20}, selector=None).rule_hash == expected

def test_apply_diff_updates_selector_fields_and_rejects_when_selector_is_none():
    base = RuleSet("bracket_breakout", {"lookback": 20, "stop_atr": 1.5, "reward": 2.0}, selector=SelectorSpec())
    nxt = apply_diff(base, RuleDiff({"selector.top_k": 3, "selector.rel_vol_min": 2.0}))
    assert nxt.selector.top_k == 3 and nxt.selector.rel_vol_min == Decimal("2.0")
    no_sel = RuleSet("bracket_breakout", {"lookback": 20, "stop_atr": 1.5, "reward": 2.0})
    with pytest.raises(RuleSetError):
        apply_diff(no_sel, RuleDiff({"selector.top_k": 3}))

def test_rule_gate_blocks_pre_scan_and_non_watchlist_entries_but_allows_exits():
    # bar at 09:45 -> blocked "pre_scan"; bar at 09:50 on non-picked symbol -> blocked "not_in_watchlist"
    # bar at 09:50 SELL reduce_only while holding long on non-picked symbol -> ALLOWED
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest domain/tests/test_rule_set_selector.py strategy/tests/test_rule_gate.py -v`
Expected: FAIL (`TypeError: RuleSet.__init__() got an unexpected keyword argument 'selector'`).

- [ ] **Step 3: Implement `RuleSet.selector`, `RuleGate` watchlist checks, `build_gated_strategy` plumbing, and `RuleSetDto.selector`**

Capture the exact pre-change hex digest of `RuleSet("sma_cross", {"fast": 5, "slow": 20}).rule_hash` before editing `rule_set.py` and pin it verbatim in the test. Update `RuleSet.to_dict()` / `from_dict()` / `rule_hash`, `apply_diff()`, `diff_between()`, `RuleGate._block_reason()`, `build_gated_strategy()`, and `RuleSetDto` (`selector: dict[str, Any] | None = None`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest domain/tests/ strategy/tests/test_rule_gate.py application/tests/test_rule_set_strategy.py interfaces/tests/routes/test_brain_routes.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add domain/src/tradex_domain/rule_set.py strategy/src/tradex_strategy/core/rule_gate.py application/src/tradex_application/rule_set_strategy.py interfaces/src/tradex_interfaces/routes/brain.py domain/tests/test_rule_set_selector.py strategy/tests/test_rule_gate.py
git commit -m "feat(brain): wire DailyWatchlist into RuleGate and hash-compatible RuleSet.selector"
```

---

### Task 6: Dynamic 501-Stock Brain Runner & Live/Paper Promotion Wiring

**Files:**
- Modify: `replay/src/tradex_replay/brain.py` (offer `SELECTOR_MENU` in `_menu()` when `rule_set.selector is not None`; support `universe: str | None = None` on `BrainConfig`)
- Modify: `agent/src/tradex_agent/brain_runs.py` (dynamic watchlist resolution + union-symbol loader in `make_run_fn()`)
- Modify: `agent/src/tradex_agent/brain_cli.py` (`--universe nifty500` and `--selector` flags on `tradex-brain run`)
- Modify: `application/src/tradex_application/rule_set_files.py` (optional `universe` + `selector` included in `identity` hash)
- Modify: `runtime/src/tradex_runtime/rule_set_loader.py` (wire `DailyWatchlist` provider for promoted selector rule sets in Paper/Live)
- Test: `interfaces/tests/agent/test_brain_selector_run.py`
- Test: `application/tests/test_rule_set_files.py`

**Interfaces:**
- Consumes: `select_intraday_watchlists` (`tradex_market_data.intraday_selector`), `SelectorSpec` (`tradex_domain.selector`), `build_gated_strategy(..., watchlist=..., scan_time=...)`.
- Produces:
  - `tradex-brain run --strategy bracket_breakout --universe nifty500 --selector --timeframe 15m --from 2024-01-01 --to 2026-12-18`
  - Memoized `watchlists_for(selector_spec, start, end)` inside `make_run_fn()` so repeated trials with the same `selector_hash` compute DuckDB picks once.
  - `RuleSetFile` with optional `universe: str | None = None` (hashed into `identity` only when set, preserving all existing `RuleSetFile` identities).

- [ ] **Step 1: Write failing tests for dynamic-universe `make_run_fn`, CLI parsing, and `RuleSetFile` identity hashing**

Create `interfaces/tests/agent/test_brain_selector_run.py`:
```python
def test_brain_run_with_selector_only_trades_watchlist_symbols_after_scan_time(tmp_path):
    # 5 synthetic symbols, selector picks top_k=2 per day at 09:45
    # Verify every entry fill in BrainResult is (symbol in watchlist[day]) and (fill.time > 09:45)
    assert all(f.instrument.symbol in watchlists[f.timestamp.date()].picks for f in entry_fills)

def test_rule_set_file_identity_changes_when_selector_differs():
    # editing selector.top_k changes RuleSetFile.identity -> invalidates live promotion report
    assert f1.identity != f2.identity
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest interfaces/tests/agent/test_brain_selector_run.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement dynamic-universe Brain runner, CLI flags, and `RuleSetFile`/`rule_set_loader` support**

- In `agent/src/tradex_agent/brain_runs.py`: when `rule_set.selector is not None`, resolve `watchlists = select_intraday_watchlists(lake_root, rule_set.selector, start, end, symbols=pool)` (memoized by `(selector_hash, start, end)`), pass `watchlist=lambda d: frozenset(watchlists[d].picks) if d in watchlists else frozenset()` and `scan_time=parse_hhmm(rule_set.selector.scan_time)` to `build_gated_strategy()`.
- In `agent/src/tradex_agent/brain_cli.py`: allow either `--symbols ...` OR `--universe nifty500 --selector` (error if neither; if `--universe` without `--selector`, require `--selector` so 501 symbols aren't blindly loaded all at once).
- In `application/src/tradex_application/rule_set_files.py` and `runtime/src/tradex_runtime/rule_set_loader.py`: preserve existing `RuleSetFile.identity` when `universe is None` and `rule_set.selector is None`; include both when set; wire live `DailyWatchlist` resolver from `build_candidates_from_bars` + `rank_intraday_candidates`.

- [ ] **Step 4: Run test suite + real datalake smoke run**

Run: `.venv/bin/pytest interfaces/tests/agent/ application/tests/test_rule_set_files.py replay/tests/ -k "brain or selector or rule_set" -q`
Run: `PYTHONPATH=. .venv/bin/pytest tests/test_import_boundaries.py trading/tests/parity/test_selector_parity.py -q`
Expected: PASS.
Smoke-test on real datalake (`bracket_breakout`, `15m`, `--universe nifty500 --selector`, 18-month window) and verify fills respect `watchlist` and `scan_time`.

- [ ] **Step 5: Commit**

```bash
git add replay/src/tradex_replay/brain.py agent/src/tradex_agent/brain_runs.py agent/src/tradex_agent/brain_cli.py application/src/tradex_application/rule_set_files.py runtime/src/tradex_runtime/rule_set_loader.py interfaces/tests/agent/test_brain_selector_run.py application/tests/test_rule_set_files.py
git commit -m "feat(brain): connect dynamic 501-stock intraday selector to Brain loop and live loader"
```
