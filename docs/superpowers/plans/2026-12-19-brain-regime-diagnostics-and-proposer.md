# Brain Market Regime, Rich Diagnostics & Smarter Proposer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Leverage the datalake's 10 benchmark/sector indices (`NIFTY`, `INDIAVIX`, sector indices) and 501-stock breadth as point-in-time regime filters, enrich Brain diagnostics (`exit_reason`, `symbol`, `vix_regime`, `index_trend`, `selector_rank`), expand `neighbour_proposer` across the full rule menu, parallelize `final_validation()`, and add an explicit swing validation profile.

**Architecture:** Pure regime value objects live in `tradex_domain.regime`; DuckDB computation over `data/ohlcv/` and `data/fundamentals/` lives in `tradex_market_data.regime` (with explicit honesty metadata when historical index data predates `2025-11-20`). `tradex_analytics.diagnostics` adds new dimensions using the existing generic `DiagnosticRow` schema so Brain Lab UI renders them without breaking changes. `tradex_replay` upgrades `neighbour_proposer`, parallelizes `grid_search` in `brain_final.py`, and separates intraday vs swing validation profiles cleanly.

**Tech Stack:** Python 3.13 (dataclasses, Decimal, concurrent.futures.ProcessPoolExecutor, pytest), DuckDB, existing `tradex_*` workspace packages.

**Spec:** Architectural review in conversation + base Brain spec `docs/superpowers/specs/2026-12-17-strategy-brain-design.md`. Builds on Plan A (`docs/superpowers/plans/2026-12-19-intraday-selector-and-brain-v2.md`), though Tasks 1–4 are independently runnable without selector mode enabled.

## Global Constraints

- All import boundaries in `tests/test_import_boundaries.py` must remain green (`domain` stdlib-only; `analytics` imports only `tradex_domain`; `interfaces` never imports `tradex_replay.brain` or `tradex_replay.validation`).
- Strict causality: every market regime, VIX, breadth, and sector RS label uses only bars at or before the signal bar (prior completed day for daily breadth; `<= signal_bar.timestamp` for intraday `NIFTY`/`INDIAVIX`).
- Never silently pass a regime filter when required index data is absent (e.g., `NIFTY`/`INDIAVIX` before `2025-11-20`): either fail closed with an explicit error/skip reason (`"regime_data_unavailable"`) or require explicit `synthetic_proxy=True` opted in and stamped in metadata.
- Backward compatibility: all new `RuleSet` fields default to `"off"`/`None` and are omitted from `RuleSet.rule_hash` when off so all historical hashes remain identical.
- Never relax the intraday 6-criterion promotion gate (`oos_sharpe >= 1.0`, `oos_round_trips >= 100`, `oos_span_days >= 90`, `net_pnl_at_2x_costs > 0`, `deflated_sharpe >= 0`, `param_stability_share_of_grid >= 0.6`). Any swing profile must be explicitly tagged and never silently satisfy intraday live promotion.
- Run tests with `.venv/bin/pytest <paths> -q`; stage files explicitly by name.

## Review Focus

1. **Missing historical index data (pre-`2025-11-20`):** A run with `vix_max` or `index_trend_filter` enabled over a window lacking `INDIAVIX`/`NIFTY` bars must NOT silently pass every trade; it must fail closed with `"regime_data_unavailable"` unless `synthetic_proxy=True` is explicitly selected — pinned in Tasks 2 and 3.
2. **Breadth & regime look-ahead:** Changing a day's closing price after `scan_time` must never alter that day's prior-day breadth (`% > SMA20`) or `<= signal_bar` `NIFTY`/`INDIAVIX` regime label — pinned in Task 2.
3. **Full-menu `neighbour_proposer` safety:** Stepping beyond `params.*` must never propose `strategy_id`, never propose `risk_fraction` for strategies outside `SIZES_BY_RISK`, never repeat a `rule_hash` in `context.tried`, and never exceed `max_proposals` — pinned in Task 4.
4. **Parallel `final_validation()` determinism:** Parallel grid evaluation across `ProcessPoolExecutor` must produce the exact same `stability` float and sorted trial results as sequential execution, and degrade cleanly to sequential when `run_fn` is a local non-picklable closure in unit tests — pinned in Task 5.
5. **Swing profile isolation from live intraday promotion:** A `1d` swing validation report must be tagged (`profile="swing"`) and must NEVER satisfy `store.is_promotable()` for intraday live strategies — pinned in Task 5.

## File Structure

| File | Responsibility |
|---|---|
| `market_data/src/tradex_market_data/lake_audit.py` | Read-only datalake quality audit (`kind` anomalies, `ingest_quarantine` summary, index & fundamentals coverage) + targeted fundamentals/index sync helper |
| `domain/src/tradex_domain/regime.py` | Pure stdlib `MarketRegimePoint` (`index_trend`, `vix_level`, `vix_bucket`, `breadth_pct`, `sector_rs`, `source`) |
| `market_data/src/tradex_market_data/regime.py` | Causal DuckDB regime loader over `NIFTY`, `INDIAVIX`, sector indices, and 501-stock breadth |
| `domain/src/tradex_domain/rule_set.py` | Optional regime switches (`vix_max`, `index_trend_filter`, `min_breadth_pct`) omitted from `rule_hash` when off |
| `strategy/src/tradex_strategy/core/rule_gate.py` | Evaluate regime switches against optional `regime_at(ts, symbol)` provider |
| `analytics/src/tradex_analytics/diagnostics.py` | Add `exit_reason`, `symbol` (top/bottom 10), `vix_regime`, `index_trend`, and `selector_rank` diagnostic dimensions |
| `replay/src/tradex_replay/brain.py` | Diagnostic-guided full-menu `neighbour_proposer` |
| `agent/src/tradex_agent/brain_reviewer.py` | Dynamic `SYSTEM` prompt reflecting intraday/selector/swing + regime dimensions |
| `replay/src/tradex_replay/brain_final.py` | Safe parallel grid execution + explicit swing validation profile (`bar_frequency == "1d"`) |

---

### Task 1: Datalake Audit & Fundamentals / Index Coverage Tooling

**Files:**
- Create: `market_data/src/tradex_market_data/lake_audit.py`
- Test: `market_data/tests/test_lake_audit.py`

**Interfaces:**
- Consumes: `SyncFundamentalsService` (`tradex_market_data.fundamentals.sync`), `datalake_root` (`tradex_market_data.paths`).
- Produces:
  - `LakeAuditReport` (frozen dataclass): `symbol_count: int`, `index_coverage: dict[str, tuple[str, str, int]]`, `non_canonical_kind_counts: dict[str, int]`, `quarantine_by_reason: dict[str, int]`, `fundamentals_row_count: int`.
  - `audit_lake(root: Path) -> LakeAuditReport` (read-only DuckDB + filesystem inspection).

- [ ] **Step 1: Write failing test for `audit_lake()`**

Create `market_data/tests/test_lake_audit.py`:
```python
def test_audit_lake_reports_non_canonical_kind_quarantine_and_index_coverage(tmp_path):
    # Create mini lake with equity ('equity' + 'EQ'), index ('NIFTY'), fundamentals (2 rows), 2 quarantine files
    report = audit_lake(tmp_path)
    assert report.non_canonical_kind_counts == {"EQ": 5}
    assert report.quarantine_by_reason == {"volume_invalid": 2}
    assert "NIFTY" in report.index_coverage
    assert report.fundamentals_row_count == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest market_data/tests/test_lake_audit.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'tradex_market_data.lake_audit'`).

- [ ] **Step 3: Implement `market_data/src/tradex_market_data/lake_audit.py`**

Implement `audit_lake(root)` using DuckDB metadata/partition scans and filename parsing of `ingest_quarantine/` (`<timestamp>-<reason>*.parquet`), plus a `python -m tradex_market_data.lake_audit` CLI printer (read-only by default; `--sync-fundamentals` invokes `SyncFundamentalsService` for Nifty 500 symbols).

- [ ] **Step 4: Run test + run read-only audit against `data/`**

Run: `.venv/bin/pytest market_data/tests/test_lake_audit.py -q`
Run: `.venv/bin/python -m tradex_market_data.lake_audit`
Expected: PASS and prints exact lake coverage report.

- [ ] **Step 5: Commit**

```bash
git add market_data/src/tradex_market_data/lake_audit.py market_data/tests/test_lake_audit.py
git commit -m "feat(market_data): add read-only datalake audit and fundamentals sync CLI"
```

---

### Task 2: Point-in-Time `MarketRegime` & Breadth Provider

**Files:**
- Create: `domain/src/tradex_domain/regime.py`
- Create: `market_data/src/tradex_market_data/regime.py`
- Test: `market_data/tests/test_regime.py`

**Interfaces:**
- Consumes: `data/ohlcv/symbol=NIFTY`, `symbol=INDIAVIX`, sector indices, equity universe, `data/fundamentals/fundamentals.parquet`.
- Produces:
  - `MarketRegimePoint` (`domain/src/tradex_domain/regime.py`, frozen dataclass): `timestamp: datetime`, `index_trend: str | None` (`"up" | "chop" | "down" | None`), `vix_level: Decimal | None`, `vix_bucket: str | None` (`"low" | "normal" | "high" | None`), `breadth_pct: Decimal | None`, `sector_rs: Mapping[str, Decimal]`, `source: str` (`"indices" | "synthetic_proxy" | "unavailable"`).
  - `VIX_LOW = Decimal("13")`, `VIX_HIGH = Decimal("18")`.
  - `RegimeSeries` (`market_data/src/tradex_market_data/regime.py`): `at(ts: datetime) -> MarketRegimePoint | None` using `bisect_right` strictly `<= ts`.
  - `load_regime_series(lake_root: Path, start: date, end: date, *, timeframe: str = "15m", synthetic_proxy: bool = False) -> RegimeSeries`.

- [ ] **Step 1: Write failing tests for causality, VIX buckets, breadth lag, and missing-index fail-closed behavior**

Create `market_data/tests/test_regime.py`:
```python
def test_regime_series_is_strictly_causal_and_fails_closed_without_indices(tmp_path):
    # Lake with equities only (no NIFTY / INDIAVIX) -> source == "unavailable", vix_level is None
    series = load_regime_series(tmp_path, date(2025, 1, 2), date(2025, 1, 10))
    pt = series.at(datetime(2025, 1, 5, 10, 0))
    assert pt is not None and pt.vix_level is None and pt.index_trend is None
    # With synthetic_proxy=True -> source == "synthetic_proxy" and breadth_pct uses PRIOR completed day only
    proxy = load_regime_series(tmp_path, date(2025, 1, 2), date(2025, 1, 10), synthetic_proxy=True)
    assert proxy.at(datetime(2025, 1, 5, 10, 0)).source == "synthetic_proxy"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest market_data/tests/test_regime.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `domain/src/tradex_domain/regime.py` and `market_data/src/tradex_market_data/regime.py`**

- Compute `index_trend` from `NIFTY` close vs trailing 20-bar EMA (resampling `1m` to `timeframe` on session-anchored `bucket_start` — strictly `<= ts`).
- Compute `vix_level` from `INDIAVIX` last bar `<= ts` (`< 13` → `"low"`, `<= 18` → `"normal"`, `> 18` → `"high"`).
- Compute `breadth_pct` from prior completed trading day's `% of equities with close > SMA(20)` so intraday look-ahead is impossible.
- Never silently fabricate `vix_level` or `index_trend` when index parquets are absent.

- [ ] **Step 4: Run tests + import boundaries**

Run: `.venv/bin/pytest market_data/tests/test_regime.py tests/test_import_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add domain/src/tradex_domain/regime.py market_data/src/tradex_market_data/regime.py market_data/tests/test_regime.py
git commit -m "feat(market_data): add causal MarketRegime and breadth series loader"
```

---

### Task 3: Regime Switches in `RuleSet`/`RuleGate` & Upgraded `Diagnostics`

**Files:**
- Modify: `domain/src/tradex_domain/rule_set.py` (add `vix_max`, `index_trend_filter`, `min_breadth_pct` with off-omitted hash compatibility)
- Modify: `strategy/src/tradex_strategy/core/rule_gate.py` (evaluate regime switches against optional `regime_at`)
- Modify: `analytics/src/tradex_analytics/diagnostics.py` (add `exit_reason`, `symbol`, `vix_regime`, `index_trend`, `selector_rank` dimensions)
- Test: `strategy/tests/test_rule_gate_regime.py`
- Test: `analytics/tests/test_diagnostics.py`

**Interfaces:**
- Consumes: `MarketRegimePoint` (`tradex_domain.regime`).
- Produces:
  - Optional `RuleSet` fields (all omitted from `rule_hash` when off/None):
    - `vix_max: Decimal | None = None` (`10..40`, `off_allowed=True`)
    - `index_trend_filter: str = "off"` (`"off" | "with"`)
    - `min_breadth_pct: Decimal | None = None` (`10..90`, `off_allowed=True`)
  - `RuleGate(..., regime_at: Callable[[datetime], MarketRegimePoint | None] | None = None)`: when any regime switch is active and `regime_at` returns `None` or missing metric, blocks entry with `"regime_data_unavailable"` (fail-closed!).
  - `build_diagnostics(result, bars, *, regime_at=None, watchlists=None)` emits `exit_reason` and top/bottom-10 `symbol` rows always, plus `vix_regime`/`index_trend`/`selector_rank` when supplied.

- [ ] **Step 1: Write failing tests for fail-closed regime gating and new diagnostic dimensions**

Create `strategy/tests/test_rule_gate_regime.py` and extend `analytics/tests/test_diagnostics.py`:
```python
def test_rule_gate_fails_closed_when_vix_max_set_but_regime_missing():
    gate = RuleGate(inner, RuleSet("sma_cross", {}, vix_max=Decimal("18")), regime_at=lambda _ts: None)
    assert gate.on_bar(ctx, bar) is None
    assert [s.reason for s in gate.skipped] == ["regime_data_unavailable"]

def test_build_diagnostics_emits_exit_reason_symbol_and_vix_regime():
    diag = build_diagnostics(result, bars, regime_at=fake_regime)
    dims = {r.dimension for r in diag.rows}
    assert {"exit_reason", "symbol", "vix_regime", "index_trend"} <= dims
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest strategy/tests/test_rule_gate_regime.py analytics/tests/test_diagnostics.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement regime switches in `rule_set.py` / `rule_gate.py` and new dimensions in `diagnostics.py`**

- Update `RuleSetDto` in `interfaces/src/tradex_interfaces/routes/brain.py` with defaults (`vix_max=None`, `index_trend_filter="off"`, `min_breadth_pct=None`).
- In `diagnostics.py`, infer `exit_reason` from closing fill tags/reasons (`stop_loss`, `target`, `square_off`, `time_exit`, else `signal`); cap `symbol` rows to at most 10 (5 worst + 5 best by `net_pnl`) so LLM prompts stay compact.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest domain/tests/ strategy/tests/test_rule_gate_regime.py strategy/tests/test_rule_gate.py analytics/tests/test_diagnostics.py interfaces/tests/routes/test_brain_routes.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add domain/src/tradex_domain/rule_set.py strategy/src/tradex_strategy/core/rule_gate.py analytics/src/tradex_analytics/diagnostics.py interfaces/src/tradex_interfaces/routes/brain.py strategy/tests/test_rule_gate_regime.py analytics/tests/test_diagnostics.py
git commit -m "feat(brain): add causal regime filters and exit/symbol/regime diagnostics"
```

---

### Task 4: Full-Menu Diagnostic-Guided `neighbour_proposer` & Dynamic LLM Prompt

**Files:**
- Modify: `replay/src/tradex_replay/brain.py:161-185`
- Modify: `agent/src/tradex_agent/brain_reviewer.py:36-100`
- Test: `replay/tests/test_brain_proposer.py`
- Test: `interfaces/tests/agent/test_brain_reviewer.py`

**Interfaces:**
- Consumes: `ProposalContext(rule_set, diagnostics, tried, menu, max_proposals)`.
- Produces:
  - Upgraded `neighbour_proposer(context)` that generates candidate diffs in priority order:
    1. Diagnostic-targeted switch moves (e.g., worst `gap=large` → `gap_max_pct=Decimal("2.0")`, worst `vwap=below` → `vwap_side="with"`, worst `vol=low` → `min_rel_volume=Decimal("1.5")`, worst `vix_regime=high` → `vix_max=Decimal("18")`, worst `exit_reason=square_off` → tighter `entry_window` or `time_exit_bars`).
    2. Untried single-step `params.*` grid neighbours (preserving deterministic order).
    3. Untried single-field `menu` switch values (`side`, `regime_filter`, `vwap_side`, `gap_max_pct`, `min_rel_volume`, `loss_cooldown_bars`, `time_exit_bars`, `risk_fraction` if in `menu`, and `selector.*` if active).
  - Updated `brain_reviewer._prompt()` / `SYSTEM` describing active mode (intraday / dynamic selector / swing) cleanly.

- [ ] **Step 1: Write failing tests proving `neighbour_proposer` explores menu switches after `params.*` and respects forbidden keys**

Create `replay/tests/test_brain_proposer.py`:
```python
def test_neighbour_proposer_explores_menu_switches_after_params_exhausted():
    # Mark all params.* neighbours as tried -> proposer still emits untried menu switches (e.g. vwap_side / gap_max_pct)
    proposals = neighbour_proposer(ctx_with_all_params_tried)
    assert len(proposals) == ctx_with_all_params_tried.max_proposals
    assert all(next(iter(p.diff.changes)).split(".")[0] in ctx_with_all_params_tried.menu for p in proposals)
    assert all("risk_fraction" not in p.diff.changes for p in proposals)  # for sma_cross (not in SIZES_BY_RISK)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest replay/tests/test_brain_proposer.py -v`
Expected: FAIL (`assert 0 == 2`).

- [ ] **Step 3: Implement full-menu `neighbour_proposer` and dynamic `SYSTEM` prompt**

Keep candidate generation 100% deterministic, filtered strictly through `context.menu`, `apply_diff()`, and `seen = {t["rule_hash"] for t in context.tried}`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest replay/tests/ -k "brain" interfaces/tests/agent/test_brain_reviewer.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add replay/src/tradex_replay/brain.py agent/src/tradex_agent/brain_reviewer.py replay/tests/test_brain_proposer.py interfaces/tests/agent/test_brain_reviewer.py
git commit -m "feat(brain): expand neighbour_proposer across full menu and update reviewer prompt"
```

---

### Task 5: Parallel `final_validation()` Grid Search & Explicit Swing Validation Profile

**Files:**
- Modify: `replay/src/tradex_replay/optimization.py` (optional `max_workers: int = 1` on `grid_search`)
- Modify: `replay/src/tradex_replay/brain_final.py:34-107` (parallel grid execution with safe sequential fallback + explicit swing profile tagging)
- Modify: `analytics/src/tradex_analytics/validation_report.py` (add `SWING_PROMOTION_CRITERIA` distinct from `PROMOTION_CRITERIA`)
- Modify: `execution/src/tradex_execution/validation_report_store.py` (ensure `is_promotable()` only accepts intraday `PROMOTION_CRITERIA` unless explicitly asked for swing)
- Test: `replay/tests/test_brain_final_parallel.py`

**Interfaces:**
- Consumes: `grid_search`, `final_validation`, `PROMOTION_CRITERIA`.
- Produces:
  - `grid_search(param_grid, evaluate, *, max_workers: int = 1)`: deterministic order matching sequential execution; automatically falls back to sequential if worker pickling fails.
  - `SWING_PROMOTION_CRITERIA` (`oos_sharpe >= 0.7`, `oos_round_trips >= 20`, `oos_span_days >= 180`, `net_pnl_at_2x_costs > 0`, `deflated_sharpe >= 0.0`, `param_stability_share_of_grid >= 0.6`), used only when `config.timeframe in ("1d", "1w")` and `config.square_off is None`, with report tagged `bar_frequency="1d"` and isolated from intraday live promotion.

- [ ] **Step 1: Write failing tests for parallel grid determinism and swing-vs-intraday promotion isolation**

Create `replay/tests/test_brain_final_parallel.py`:
```python
def test_parallel_grid_search_matches_sequential_exactly():
    seq = grid_search(grid, _top_level_eval, max_workers=1)
    par = grid_search(grid, _top_level_eval, max_workers=2)
    assert [r.score for r in par.results] == [r.score for r in seq.results]

def test_swing_report_does_not_satisfy_intraday_live_promotion(tmp_path):
    # Store a passing 1d swing report (25 OOS trips) -> intraday is_promotable() MUST remain False
    assert not store.is_promotable(identity)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest replay/tests/test_brain_final_parallel.py -v`
Expected: FAIL (`TypeError: grid_search() got an unexpected keyword argument 'max_workers'`).

- [ ] **Step 3: Implement parallel `grid_search` and isolated `SWING_PROMOTION_CRITERIA`**

Use `concurrent.futures.ProcessPoolExecutor` only when `max_workers > 1` and `len(combinations) > 1`, preserving exact combination order and falling back to sequential on `PicklingError`/`AttributeError`. Keep `PROMOTION_CRITERIA` completely unchanged for intraday runs.

- [ ] **Step 4: Run full verification suite**

Run: `.venv/bin/pytest replay/tests/ -k "brain or grid" analytics/tests/test_validation_report.py execution/tests/test_validation_report_store.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add replay/src/tradex_replay/optimization.py replay/src/tradex_replay/brain_final.py analytics/src/tradex_analytics/validation_report.py execution/src/tradex_execution/validation_report_store.py replay/tests/test_brain_final_parallel.py
git commit -m "feat(brain): parallelize final_validation grid search and isolate swing validation profile"
```
