# Backtest Performance Summary Metrics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every trade metric (Expectancy, Profit Factor, Win Rate, Avg Win/Loss) honestly net of fees using per-order fee attribution from `OrderFilled`, fix Calmar Ratio to `CAGR / abs(Max Drawdown)`, add all missing metrics from the Backtest Performance Summary UI (Recovery Factor, Avg Win/Loss Ratio, Calendar Drawdown Duration, Best Year / Best Month / Worst Month, Period/Days/Capital metadata, and Threshold Grades), and render them in the frontend report view.

**Architecture:** Capture per-order `fee_amount` already emitted on `OrderFilled` inside `Pipeline._on_fill()`, thread `cost_by_order` into `BacktestResult` and `round_trip_trades()`/`round_trips_from_fills()`, add pure analytics helpers in `tradex_analytics.reports` & `tradex_analytics.trade_metrics` (zero I/O, identical formulas for backtest/replay/paper/live fill streams), expose them via `build_backtest_report()` on existing API routes, and build a dedicated `BacktestPerformanceSummary` UI component + `formatters.ts` definitions.

**Tech Stack:** Python 3.13 (`tradex_analytics`, `tradex_application`, `tradex_replay`, `tradex_interfaces`), TypeScript / React (`vibe-trading/frontend`), `pytest`, `vitest`.

**Spec:** User-provided Backtest Performance Summary screenshot (Header + 12 metric cards + Footer strip) and the 2026-12-18 metrics audit.

## Global Constraints

- One metric derivation path for every execution mode (`tradex_analytics`): pure functions over fills + equity curve, no mode-specific math.
- Money values remain `Decimal` quantized with `q2()` inside `tradex_analytics`, converted to `float` only at the JSON API boundary.
- Undefined metrics return `None` (rendered as `—` in the UI), never fabricated `0.0` (e.g., `recovery_factor` when `max_drawdown == 0`, `calmar` when `cagr is None`, `avg_win_loss_ratio` when there are no losing trades).
- Preserve backward compatibility on existing API keys (`win_rate`, `profit_factor`, `expectancy`, `calmar`, `max_drawdown`, `sharpe`, `sortino`, `net_profit`, `num_round_trips`, `num_trades`).

## Review Focus

1. **Fee-adjusted Expectancy sign flip:** A strategy with slightly positive gross P&L per trade but high brokerage/STT must report **negative** net `expectancy` and `profit_factor < 1.0`, consistent with negative `net_profit` on the equity curve — pinned in Task 1.
2. **Zero-drawdown / short-window runs (< 30 days or intraday):** `cagr`, `calmar`, `recovery_factor`, and `avg_drawdown_duration_days` must return `None` (never `ZeroDivisionError`, `inf`, or misleading annualized blowups) — pinned in Task 2.
3. **Unrecovered drawdown episode at end of run:** Average recovery duration must clearly distinguish recovered episodes (`avg_drawdown_duration_days` over recovered episodes, `None` when none recovered) while `max_drawdown_duration_days` spans open or recovered episodes — pinned in Task 2.
4. **Partial-year / single-month runs for Best Year / Best Month / Worst Month:** Calendar breakdown must group by IST calendar year (`YYYY`) and month (`YYYY-MM`) from equity curve timestamps without crashing on 1-day runs — pinned in Task 3.
5. **Indian rupee & duration formatting consistency:** Expectancy (`₹1,487.32`), Combined PnL (`₹18,20,679.25`), and Drawdown Duration (`2.8 Months` / `14 Days`) must render identically with `—` for `null` values and non-color-only status badges — pinned in Task 4.

## File Structure

- Modify: `application/src/tradex_application/pipeline.py` — Record `fee_amount` from `OrderFilled` into `recorded_fills` (`"fee"`) and `cost_by_order: dict[str, Decimal]`.
- Modify: `replay/src/tradex_replay/drivers.py` — Carry `cost_by_order: dict[str, float]` on `BacktestResult`, pass `cost_by_order` into round-trip statistics (making `win_rate`, `profit_factor`, `expectancy` net of fees), and align `calmar` to `CAGR / abs(max_drawdown)` when `cagr` is defined.
- Modify: `analytics/src/tradex_analytics/_round_trips.py` — Accept optional `cost_by_order` / `"fee"` field in `round_trips_from_fills()` so lifecycle-paired round trips carry exact `costs` and `net_pnl`.
- Modify: `analytics/src/tradex_analytics/reports.py` — Add `max_drawdown_amount()`, `recovery_factor()`, `calmar_ratio()`, `drawdown_durations_days()`, and `calendar_pnl_breakdown()`.
- Modify: `analytics/src/tradex_analytics/trade_metrics.py` — Expose `avg_win_loss_ratio` (`risk_reward`), `recovery_factor`, `max_drawdown_amount`, `avg_drawdown_duration_days`, `max_drawdown_duration_days`, `best_year`, `best_month`, `worst_month`, `period_start`, `period_end`, `total_days`, `initial_capital`, and `performance_grade` in `trade_summary()` / `build_backtest_report()`.
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` — Pass `cost_by_order` and `period` metadata cleanly into `build_backtest_report()` (verify response schema).
- Modify: `vibe-trading/frontend/lib/formatters.ts` — Add labels, formatting (months/days duration, rupee amounts, ratios), and threshold rating helper for the 12 cards + footer.
- Create: `vibe-trading/frontend/components/backtest/BacktestPerformanceSummary.tsx` — Structured summary card grid matching the screenshot (Header + 12 Cards + Footer Strip).
- Modify: `vibe-trading/frontend/pages/BacktestingLab.tsx` — Render `BacktestPerformanceSummary` when report metrics are available.

---

### Task 1: Net-of-Fees Per-Order Cost Attribution (Zero Drift Between Trade Metrics & Equity Curve)

**Files:**
- Modify: `application/src/tradex_application/pipeline.py:255-265,332-360`
- Modify: `analytics/src/tradex_analytics/_round_trips.py:250-380`
- Modify: `replay/src/tradex_replay/drivers.py:38-73,167-296`
- Test: `analytics/tests/test_net_of_fees_round_trips.py`

**Interfaces:**
- Produces:
  - `Pipeline.cost_by_order: dict[str, Decimal]` (accumulated from `OrderFilled.fee_amount` per `str(fill.order_id)`).
  - `Pipeline.recorded_fills` entries include `"order_id": str(f.order_id)` and `"fee": float(ev.fee_amount or 0)`.
  - `round_trips_from_fills(fills, *, cost_by_order: Mapping[str, Decimal] | None = None) -> list[Trade]` populates `costs` and `net_pnl = gross_pnl - costs` from each fill's `"fee"` or `cost_by_order[order_id]`.
  - `BacktestResult.cost_by_order: dict[str, float]` and `BacktestResult.gross_metrics: tuple[str, ...] = ()` (empty—metrics are now net of fees).

- [ ] **Step 1: Write failing tests for net-of-fees expectancy, win rate, and profit factor**

Create `analytics/tests/test_net_of_fees_round_trips.py`:
```python
def test_round_trips_from_fills_applies_per_fill_fees_to_net_pnl():
    # Two fills: BUY 10 @ 100 (fee=15), SELL 10 @ 102 (fee=15) -> gross=+20, costs=30, net=-10.
    # Assert trip.gross_pnl == Decimal("20.00"), trip.costs == Decimal("30.00"),
    # trip.net_pnl == Decimal("-10.00"), and compute_statistics([trip]).expectancy == Decimal("-10.00").

def test_backtest_result_expectancy_matches_net_equity_change_with_fees():
    # Run a closed 1-trade backtest with FeeCalculator enabled.
    # Assert sum(t.net_pnl for t in round_trips_from_fills(res.fills)) == pytest.approx(
    #     res.equity_curve[-1] - res.equity_curve[0], abs=0.05
    # ) and res.expectancy < gross_expectancy.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest analytics/tests/test_net_of_fees_round_trips.py -v`
Expected: FAIL (`trip.costs == 0`, `trip.net_pnl == 20.00`).

- [ ] **Step 3: Capture `ev.fee_amount` in `Pipeline._on_fill()`, apply fees in `round_trips_from_fills()`, and wire into `drivers.py`**

- In `pipeline.py`: initialize `self.cost_by_order: dict[str, Decimal] = {}`; in `_on_fill(ev)`, add `fee = ev.fee_amount or Decimal("0")`, accumulate `self.cost_by_order[oid] = self.cost_by_order.get(oid, Decimal("0")) + fee`, and include `"order_id": oid, "fee": float(fee)` in `recorded_fills`.
- In `_round_trips.py`: update `round_trips_from_fills()` to sum entry + exit fees (preferring `cost_by_order` when passed, else per-record `"fee"`), setting `costs=q2(total_fee)` and `net_pnl=q2(gross_pnl - total_fee)` on each `RoundTrip`.
- In `drivers.py`: store `cost_by_order={k: float(v) for k, v in pipeline.cost_by_order.items()}` on `BacktestResult`, pass `pipeline.cost_by_order` into `round_trips_from_fills()`, and update `gross_metrics` default to `()`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest analytics/tests/test_net_of_fees_round_trips.py analytics/tests/test_trade_metrics.py replay/tests/test_drivers.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/pipeline.py analytics/src/tradex_analytics/_round_trips.py replay/src/tradex_replay/drivers.py analytics/tests/test_net_of_fees_round_trips.py
git commit -m "feat(analytics): attribute per-order fees so expectancy and trade metrics are net of fees"
```

---

### Task 2: Fix Calmar Ratio & Add Recovery Factor + Calendar Drawdown Duration in `tradex_analytics.reports`

**Files:**
- Modify: `analytics/src/tradex_analytics/reports.py:174-335`
- Modify: `replay/src/tradex_replay/drivers.py:242-295`
- Test: `analytics/tests/test_performance_summary_metrics.py`

**Interfaces:**
- Produces in `tradex_analytics.reports`:
  - `max_drawdown_amount(equity_curve: Sequence[NumericValue]) -> float` — largest peak-to-trough decline in currency units (`>= 0.0`).
  - `recovery_factor(net_profit: NumericValue, equity_curve: Sequence[NumericValue]) -> float | None` — `float(net_profit) / max_drawdown_amount(equity_curve)`, or `None` when `max_drawdown_amount == 0`.
  - `calmar_ratio(cagr_value: float | None, max_dd: float) -> float | None` — `cagr_value / abs(max_dd)` when `cagr_value is not None` and `max_dd != 0`, else `None`.
  - `drawdown_durations_days(points: Sequence[Mapping[str, Any]]) -> dict[str, float | None]` — returns `{"avg_drawdown_duration_days": float | None, "max_drawdown_duration_days": float | None}` from peak-to-recovery timestamps (`avg` over recovered episodes only, `max` over all episodes).

- [ ] **Step 1: Write failing unit tests for Calmar, Recovery Factor, and Calendar Drawdown Duration**

Create `analytics/tests/test_performance_summary_metrics.py`:
```python
def test_calmar_uses_cagr_over_abs_max_drawdown_and_none_when_undefined():
    assert calmar_ratio(0.2648, -0.0821) == pytest.approx(0.2648 / 0.0821, rel=1e-4)
    assert calmar_ratio(None, -0.0821) is None
    assert calmar_ratio(0.20, 0.0) is None

def test_recovery_factor_net_profit_over_rupee_max_drawdown():
    # Curve peaks at 200, drops to 150 (max_dd_amt=50), ends at 300 (net_profit=200 from 100).
    assert max_drawdown_amount([100, 200, 150, 300]) == pytest.approx(50.0)
    assert recovery_factor(200.0, [100, 200, 150, 300]) == pytest.approx(4.0)
    assert recovery_factor(50.0, [100, 120, 150]) is None  # zero drawdown

def test_drawdown_durations_days_distinguishes_recovered_vs_open_episodes():
    # Episode 1: peak day 0 -> trough day 10 -> recovery day 30 (30 days recovered).
    # Episode 2: peak day 40 -> still open at day 100 (60 days unrecovered).
    # Assert avg_drawdown_duration_days == pytest.approx(30.0)
    # and max_drawdown_duration_days == pytest.approx(60.0).
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest analytics/tests/test_performance_summary_metrics.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement the 4 pure functions in `reports.py` and wire `calmar` in `drivers.py`**

- Implement `max_drawdown_amount`, `recovery_factor`, `calmar_ratio`, and `drawdown_durations_days` in `analytics/src/tradex_analytics/reports.py` and export them in `__all__`.
- In `replay/src/tradex_replay/drivers.py`: compute `days` from first/last candle timestamps, compute `run_cagr = cagr(total_ret, days)`, and set `calmar = calmar_ratio(run_cagr, run_max_dd) or 0.0` (keeping `BacktestResult.calmar: float` backward-compatible while `build_backtest_report()` exposes exact `float | None`).

- [ ] **Step 4: Run tests**

Run: `.venv/bin/pytest analytics/tests/test_performance_summary_metrics.py analytics/tests/test_reports.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add analytics/src/tradex_analytics/reports.py replay/src/tradex_replay/drivers.py analytics/tests/test_performance_summary_metrics.py
git commit -m "feat(analytics): add recovery_factor, calendar drawdown durations, and CAGR-based calmar"
```

---

### Task 3: Calendar PnL Breakdown (`best_year`, `best_month`, `worst_month`) & Complete `build_backtest_report()` Payload

**Files:**
- Modify: `analytics/src/tradex_analytics/reports.py`
- Modify: `analytics/src/tradex_analytics/trade_metrics.py:236-260,379-509`
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py:350-382`
- Test: `analytics/tests/test_backtest_report_complete.py`

**Interfaces:**
- Produces:
  - `calendar_pnl_breakdown(equity_points: Sequence[Mapping[str, Any]], *, initial_capital: float) -> dict[str, Any]` in `tradex_analytics.reports` returning:
    `{"best_year": {"period": "2024", "pnl": float} | None, "best_month": {"period": "2024-01", "pnl": float} | None, "worst_month": {"period": "2026-01", "pnl": float} | None}` (using IST calendar boundaries; each bucket PnL = `end_equity - start_equity_entering_period`).
  - `trade_summary(trades)` adds `"avg_win_loss_ratio": stats.risk_reward if (has_wins and has_losses) else None`.
  - `build_backtest_report()` `metrics` dict adds:
    - `avg_win_loss_ratio`, `recovery_factor`, `max_drawdown_amount`, `avg_drawdown_duration_days`, `max_drawdown_duration_days`
    - `calmar` (exact `calmar_ratio(cagr_val, max_dd)`, `None` for intraday/`<30d`)
    - `period_start` (ISO date), `period_end` (ISO date), `total_days` (int), `initial_capital` (float)
    - `best_year`, `best_month`, `worst_month` (top-level or inside `calendar_summary`)
    - `round_trips` rows include `costs` and `net_pnl` alongside `gross_pnl`.

- [ ] **Step 1: Write failing tests for calendar breakdown and full `build_backtest_report()` contract**

Create `analytics/tests/test_backtest_report_complete.py`:
```python
def test_calendar_pnl_breakdown_identifies_best_year_best_month_worst_month():
    # Multi-year IST equity points across 2024-01 (+2000), 2024-02 (+500), 2025-01 (-300).
    # Assert best_year == {"period": "2024", "pnl": 2500.0},
    # best_month == {"period": "2024-01", "pnl": 2000.0},
    # worst_month == {"period": "2025-01", "pnl": -300.0}.

def test_calendar_pnl_breakdown_handles_single_day_run():
    # Single-day equity curve -> best_year, best_month, worst_month all present (same bucket), no crash.

def test_build_backtest_report_emits_all_12_summary_metrics_and_metadata():
    # Build report over a 60-day multi-trade BacktestResult with fees.
    # Assert metrics contains: cagr, max_drawdown, calmar, sharpe, sortino, profit_factor,
    # expectancy, recovery_factor, win_rate, avg_win_loss_ratio, max_consecutive_losses,
    # avg_drawdown_duration_days, max_drawdown_duration_days, net_profit, total_days,
    # initial_capital, period_start, period_end, num_round_trips,
    # and report["calendar_summary"] contains best_year, best_month, worst_month.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest analytics/tests/test_backtest_report_complete.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `calendar_pnl_breakdown()` and update `trade_summary()` + `build_backtest_report()`**

- In `reports.py`: implement `calendar_pnl_breakdown(equity_points, *, initial_capital)` converting epoch seconds via `IST_ZONE`, computing per-year and per-month equity deltas from the prior period's closing equity (or `initial_capital` for the first period).
- In `trade_metrics.py`:
  - Add `"avg_win_loss_ratio"` to `trade_summary()`.
  - Update `build_backtest_report()` to pass `cost_by_order` (from `getattr(result, "cost_by_order", None)`), include `costs` & `net_pnl` on each `round_trips` item, emit all new `metrics` keys, compute `calmar` via `calmar_ratio(cagr_val, max_dd)`, and attach `"calendar_summary": calendar_pnl_breakdown(...)`.
  - Keep `drawdown_episodes` payload backward-compatible while adding `avg_duration_days` and `max_duration_days`.
- Check `interfaces/src/tradex_interfaces/routes/chart.py:363-381` and Pydantic response contracts (`interfaces/src/tradex_interfaces/contracts.py`) so `calendar_summary` and new `metrics` keys pass schema validation cleanly.

- [ ] **Step 4: Run backend tests**

Run: `.venv/bin/pytest analytics/tests/test_backtest_report_complete.py interfaces/tests/ -k "chart or backtest or research" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add analytics/src/tradex_analytics/reports.py analytics/src/tradex_analytics/trade_metrics.py interfaces/src/tradex_interfaces/routes/chart.py interfaces/src/tradex_interfaces/contracts.py analytics/tests/test_backtest_report_complete.py
git commit -m "feat(analytics): expose complete backtest performance summary metrics and calendar breakdown"
```

---

### Task 4: Frontend Formatters, Threshold Grading & `BacktestPerformanceSummary` Component

**Files:**
- Modify: `vibe-trading/frontend/lib/formatters.ts`
- Create: `vibe-trading/frontend/components/backtest/BacktestPerformanceSummary.tsx`
- Modify: `vibe-trading/frontend/pages/BacktestingLab.tsx`
- Test: `vibe-trading/frontend/components/backtest/__tests__/BacktestPerformanceSummary.test.tsx`

**Interfaces:**
- Consumes: `metrics` + `calendar_summary` from `/api/charts/backtest` and `/api/runs/:id`.
- Produces:
  - `formatDurationDays(days: number | null | undefined): string` (`>= 45` days → `"{(days/30).toFixed(1)} Months"`, else `"{Math.round(days)} Days"`, `null` → `"—"`).
  - `metricTier(key: string, value: number | null | undefined): { label: string; tier: "excellent" | "good" | "poor" | "neutral" }` matching the report card threshold rubric (e.g. CAGR `>20%`, Max DD `<10%`, Calmar `>2`, Sharpe `>1.5`, Sortino `>2`, Profit Factor `>1.7`, Expectancy `>0`, Recovery Factor `>4`, Win Rate `50-60%+`, Avg Win/Loss `>1.5`, Consec Losses `<5`, Drawdown Duration `<3 Months`).
  - `BacktestPerformanceSummary` component rendering the Header (Period, Total Trades, Total Days, Initial Capital), 12 Metric Cards, and Footer Strip (Combined Total PnL, Best Year, Best Month, Worst Month, Overall Performance tier).
  - Update `LAB_METRIC_LABELS` in `formatters.ts` to drop stale `"(gross)"` suffixes now that metrics are net of fees.

- [ ] **Step 1: Write failing Vitest component & formatter tests**

Create `vibe-trading/frontend/components/backtest/__tests__/BacktestPerformanceSummary.test.tsx`:
```tsx
test("renders all 12 performance cards, header stats, and footer calendar summary", () => {
  // Pass fixture matching screenshot values (CAGR 0.2648, MaxDD -0.0821, Expectancy 1487.32,
  // Recovery Factor 6.72, Avg DD Duration 84 days -> "2.8 Months", Best Year 2024, etc.).
  // Assert all 12 card headings, "₹1,487.32", "2.8 Months", "₹18,20,679.25", "2024", "Jan 2024", "Jan 2026".
});

test("renders em-dash and neutral tier for undefined intraday/zero-drawdown metrics", () => {
  // Pass cagr: null, calmar: null, recovery_factor: null, avg_drawdown_duration_days: null.
  // Assert "—" rendered without NaN/Infinity.
});
```

- [ ] **Step 2: Run Vitest to verify it fails**

Run: `npm --prefix vibe-trading test -- BacktestPerformanceSummary.test.tsx`
Expected: FAIL (component does not exist).

- [ ] **Step 3: Implement formatter helpers, `BacktestPerformanceSummary.tsx`, and wire into `BacktestingLab.tsx`**

- Update `vibe-trading/frontend/lib/formatters.ts` with `avg_win_loss_ratio`, `recovery_factor`, `avg_drawdown_duration_days`, `formatDurationDays()`, `metricTier()`, and remove stale `(gross)` lab labels.
- Create `vibe-trading/frontend/components/backtest/BacktestPerformanceSummary.tsx` with clean semantic styling, accessible non-color-only badges, and full support for null/unavailable metrics.
- Render `<BacktestPerformanceSummary />` in `vibe-trading/frontend/pages/BacktestingLab.tsx` when a backtest report completes.

- [ ] **Step 4: Run frontend test suite**

Run: `npm --prefix vibe-trading test -- BacktestPerformanceSummary.test.tsx BacktestingLab.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/lib/formatters.ts vibe-trading/frontend/components/backtest/BacktestPerformanceSummary.tsx vibe-trading/frontend/components/backtest/__tests__/BacktestPerformanceSummary.test.tsx vibe-trading/frontend/pages/BacktestingLab.tsx
git commit -m "feat(ui): add BacktestPerformanceSummary report grid with all 12 metrics and calendar footer"
```
