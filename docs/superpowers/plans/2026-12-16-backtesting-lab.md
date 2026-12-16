# Backtesting Lab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the Backtesting Lab page into a trustworthy backtest view: trading styles (intraday default), standard metrics, a price chart with trades and indicators, a round-trip table, and a day replay that reveals the run's trades.

**Architecture:** The server computes everything; the page formats and draws. The run result (an untyped dict) grows new metric keys, `round_trips` and `benchmark_curve`. Intraday square-off is a wrapper around any strategy. Replay uses the existing server replay clock; the page reveals the finished run's fills as the clock passes them.

**Tech Stack:** Python 3.13, FastAPI, pytest; React + TypeScript, lightweight-charts 5, vitest.

**Spec:** `docs/superpowers/specs/2026-12-16-backtesting-lab-design.md` (read the "Amendments" section last; it overrides the body).

## Global Constraints

- No metric or indicator is computed in the browser.
- No API contract change: do not regenerate `interfaces/contracts/schema.json` or `vibe-trading/shared/generated/api.ts`.
- Use the infrastructure the repo already has and correct it where it falls short; do not add a parallel module, component or function for something that exists.
- `vibe-trading/frontend/lib/api.ts` and `components/charts/CandlestickChart.tsx` carry another session's uncommitted work: edit in place, keep that work intact, never stage or commit those two files. Never touch any other file that `git status` showed as ` M` before this work started. Stage files by name, never `git add -A`.
- Replay must not place orders (`trading/tests/parity/test_mode_clock_and_timestamps.py::TestReplayNeverTrades`).
- A metric that cannot be computed is `None`/`null` and renders as "—", never 0.
- Square-off default is `"15:00"` IST. Chart times are UTC seconds of IST wall clock.
- Python tests: `.venv/bin/python -m pytest <path> -q -p no:cacheprovider` from the repo root, one root at a time. Frontend: `cd vibe-trading && npx vitest run <path>` and `npm run lint`.
- Computation lives in backend packages, not in `interfaces` routes (`tests/test_thin_routes.py`).

## Review Focus

1. **A bracket strategy at square-off.** An open stop/target pair when the exit fires must not leave an order that later fills or flips the position. Test in Task 2.
2. **A day with no bar at the trigger time** (data gap, half day). The position must not silently ride overnight unreported. Test in Task 1 (`open_at_day_end` count surfaced in Task 2).
3. **A run with no closed trade.** Every trade metric is `null`, cards show "—", the chart still draws. Tests in Tasks 2 and 3.
4. **Replay day outside the run window or a non-trading day.** The picker must not offer it; a server refusal shows as a message, not a blank panel. Test in Task 3 (`tradingDaysOf`).
5. **Leaving the Replay tab or starting a new run mid-replay.** The server replay must be stopped. Manual check in Task 6.

---

### Task 1: Square-off wrapper

**Files:**
- Create: `strategy/src/tradex_strategy/core/square_off.py`
- Test: `strategy/tests/test_square_off.py`

**Interfaces:**
- Produces: `class SquareOff` with `SquareOff(inner, square_off_time: datetime.time, interval_seconds: int)`. It is a strategy: every attribute not defined on it is read from `inner` (`__getattr__`), and `on_bar(context, candle) -> Signal | None` applies the rule. `parse_square_off(raw: str) -> datetime.time` raises `ValueError` unless `raw` matches `HH:MM` and lies in 09:20–15:25.

Rule for `on_bar`, with `clock = candle.timestamp.time()` and `trigger = square_off_time − interval_seconds`:
- `clock < trigger`: return `inner.on_bar(context, candle)`.
- `clock >= trigger`: still call `inner.on_bar` (so its indicator state stays warm) but discard its signal. If `context.position` is open and no exit was emitted for this calendar day, return `build_signal(instrument, SELL if long else BUY, "square_off", context.timestamp, reduce_only=True)`; otherwise `None`.

- [ ] **Step 1: Write the failing tests** using a stub inner strategy that returns a BUY every bar and 5-minute candles on 2026-09-24:
  - `test_passes_inner_signals_before_the_trigger` — bar 14:50 returns the inner BUY.
  - `test_drops_entries_from_the_trigger` — bar 14:55, flat position → `None`.
  - `test_exits_an_open_long_once` — bar 14:55 with a long position → SELL, `reason == "square_off"`, `metadata["reduce_only"] is True`; bar 15:00 same day → `None`.
  - `test_exits_an_open_short_with_a_buy`.
  - `test_next_day_trades_again` — bar 09:20 on 2026-09-25 returns the inner BUY.
  - `test_delegates_identity` — `wrapper.strategy_id`, `.instruments`, `.spec` equal the inner's.
  - `test_parse_square_off` — `"15:00"` ok; `"25:00"`, `"3pm"`, `"09:00"` raise `ValueError`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest strategy/tests/test_square_off.py -q -p no:cacheprovider` — expect import failure.
- [ ] **Step 3: Implement** `SquareOff` and `parse_square_off`. Follow `extensions/strategies/timed_bracket.py` for reading `context.position` and building the reduce-only exit.
- [ ] **Step 4: Run** the same command — expect all pass; then `.venv/bin/lint-imports` — 15 kept.
- [ ] **Step 5: Commit** `feat(strategy): SquareOff wrapper flattens a position before the close`.

### Task 2: Report numbers in the run payload

**Files:**
- Create: `analytics/src/tradex_analytics/backtest_report.py`
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` (`_backtest_driver_payload`), `interfaces/src/tradex_interfaces/routes/research.py` (`_validate_submit`, `_execute_backtested`)
- Test: `analytics/tests/test_backtest_report.py`, `interfaces/tests/test_research_lab_run.py`

**Interfaces:**
- Consumes: `SquareOff`, `parse_square_off` (Task 1); `tradex_analytics.round_trips_from_fills`; `tradex_domain.trades.Trade`.
- Produces:
  - `trade_stats(trips: Sequence[Trade]) -> dict[str, float | int | None]` with keys `num_round_trips, win_rate, profit_factor, expectancy, avg_win, avg_loss, largest_win, largest_loss, avg_holding_minutes, max_consecutive_losses`. Zero trips → `num_round_trips = 0`, the rest `None`. `profit_factor` is `None` when there is no losing trade.
  - `buy_and_hold(closes: Sequence[float], capital: float) -> list[float]` — capital scaled by `close[i] / close[0]`.
  - `cagr(total_return: float, days: float) -> float | None` — `None` when `days < 30`.
  - Payload keys (all additive): `metrics` gains the keys above plus `net_profit, benchmark_return, cagr, volatility, sortino, calmar, exposure, open_at_day_end`; top level gains `round_trips` (list of `{entry_time, exit_time, side, qty, entry_price, exit_price, gross_pnl, return_pct, holding_minutes, exit_reason}`, times as chart UTC seconds) and `benchmark_curve` (`[{time, value}]`, same times as `equity_curve`).
  - Request: `strategy.params.square_off_time` (`"HH:MM"`). `_validate_submit` rejects a bad value with 422; `_execute_backtested` pops it before `_build_strategy` and wraps the strategy in `SquareOff(strategy, time, interval_seconds)`.
  - `open_at_day_end`: when a square-off time is set, the number of trading days whose last bar still had an open position; otherwise `None`.

- [ ] **Step 1: Write the failing analytics tests** with hand-built `Trade` rows (gross P&L +100, −50, +30, −20, −10):
  - `test_trade_stats_values` — `num_round_trips == 5`, `win_rate == 0.4`, `profit_factor == pytest.approx(130 / 80)`, `expectancy == pytest.approx(10.0)`, `avg_win == 65`, `avg_loss == pytest.approx(-80 / 3)`, `largest_win == 100`, `largest_loss == -50`, `max_consecutive_losses == 2`.
  - `test_trade_stats_empty` — count 0, every other value `None`.
  - `test_profit_factor_is_none_without_a_loss`.
  - `test_buy_and_hold` — `buy_and_hold([100, 110, 99], 1000) == [1000, 1100, 990]`; empty in → empty out.
  - `test_cagr` — `cagr(0.10, 365) == pytest.approx(0.10)`; `cagr(0.10, 10) is None`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest analytics/tests/test_backtest_report.py -q -p no:cacheprovider` — expect import failure.
- [ ] **Step 3: Implement** `backtest_report.py`.
- [ ] **Step 4: Write the failing route tests** in `interfaces/tests/test_research_lab_run.py`. Seed a scratch lake with `TRADEX_DATALAKE_ROOT` (two sessions of 1-minute bars for one symbol, a trend up then down so `sma_cross` and `bracket_breakout` both trade); copy the app/client fixture pattern from an existing research-run test in `interfaces/tests`.
  - `test_run_reports_the_standard_metrics` — every metric key above is present; `equity_curve` and `benchmark_curve` have equal length and times.
  - `test_round_trips_carry_an_exit_reason`.
  - `test_square_off_leaves_nothing_open` — `interval "5m"`, `square_off_time "15:00"`: every round trip exits on its entry day at or before 15:00 IST and `metrics["open_at_day_end"] == 0`.
  - `test_square_off_with_a_bracket_strategy` — same assertions with `bracket_breakout`, plus no fill after 15:00 on any day (Review Focus 1).
  - `test_bad_square_off_time_is_422`.
  - `test_no_trades_gives_null_trade_metrics` — a flat price series; `num_round_trips == 0`, `win_rate is None`.
  - `test_without_square_off_the_payload_is_unchanged_in_old_keys` — the seven old metric keys keep their values against a run with the new code path disabled by omission.
- [ ] **Step 5: Run** them — expect failures on missing keys.
- [ ] **Step 6: Implement** the payload additions and the research-route wiring. `_backtest_driver_payload` gains keyword `initial_capital: float | None = None`; other callers are unchanged.
- [ ] **Step 7: Run** `interfaces/tests` and `analytics/tests` whole, then `tests/test_thin_routes.py` from the repo root — expect no new failures. If the bracket test fails because the exit leaves a live leg, fix it in `SquareOff` (cancel through the same path `timed_bracket` relies on), not in the route.
- [ ] **Step 8: Commit** `feat(research): standard metrics, round trips, benchmark and square-off in the run result`.

> **Amended 2026-12-16 on the user's instruction: "use the infra we have and correct it as needed".** Tasks 3–6 below replace the first version, which created a parallel client module and a parallel chart. The page is now assembled from what the UI already has: `lib/api.ts` (`submitRun`, `getRun`, `toRunData`, `RunData`), `lib/formatters.ts` (`METRIC_LABELS`, `formatMetricVal`, `metricSentiment`), `components/chat/MetricsCard`, `components/charts/{CandlestickChart,EquityChart,RiskDrawdownPanel,TopDrawdownsPanel}`, and the `TradesTab` inside `pages/RunDetail.tsx`.
>
> **Shared files.** `lib/api.ts` and `components/charts/CandlestickChart.tsx` hold another session's uncommitted work. Edit them in place, keep that work intact, and do NOT stage or commit those two files: leave your edits in the working tree and list them in your report. Commit every other file you touch by name.

### Task 3: Run data and formatting for the new numbers (existing modules)

**Files:**
- Modify: `vibe-trading/frontend/lib/api.ts` (`RunData`, `toRunData`, `BacktestMetrics`), `vibe-trading/frontend/lib/formatters.ts`
- Create: `vibe-trading/frontend/lib/backtestStyles.ts` (new logic with no existing home)
- Test: `vibe-trading/frontend/lib/__tests__/formatters.test.ts` (extend), `lib/__tests__/api.test.ts` (extend), `lib/__tests__/backtestStyles.test.ts`

**Interfaces:**
- Consumes: the payload documented in `task-2-report.md`.
- Produces:
  - `RunData` gains `round_trips?: RoundTrip[]` and `benchmark_curve?: EquityPoint[]`; `toRunData` fills them and passes every new metric key through `metrics`. `null` metrics stay `null` (not dropped, not 0).
  - `formatters.ts`: a label and a format for every new metric key, in the existing tables. `formatMetricVal(k, v)` accepts `number | null | undefined` and returns `"—"` for a missing value. Fractions render as signed percent (`0.0406` → `+4.06%`), money as `₹` with Indian grouping (`123456.7` → `₹1,23,456.70`), counts as integers, `avg_holding_minutes` as `1h 35m`. `DISPLAY_ORDER` is unchanged; a new exported `LAB_METRIC_GROUPS` lists the keys per group: Returns, Risk, Trades, Costs.
  - `backtestStyles.ts`: `LabStyle`, `STYLE_PRESETS` (intraday `5m` / `["1m","5m","15m"]` / 7 calendar days / square-off `"15:00"`; swing `D` / `["D"]` / 183 / `null`; positional `D` / `["D"]` / 730 / `null`), `planFor(style, form): body for api.submitRun` (adds `strategy.params.square_off_time` only when the preset has one), `revealUpTo<T extends {time: number}>(items, clock)`, `tradingDaysOf(times: number[]): string[]`.

- [ ] **Step 1: Write the failing tests:** `formatMetricVal("total_return", 0.0406) === "+4.06%"`, `("max_drawdown", -0.0056) === "-0.56%"`, `("total_fees", 55.81) === "₹55.81"`, `("net_profit", 123456.7) === "₹1,23,456.70"`, `("win_rate", null) === "—"`, `("avg_holding_minutes", 95) === "1h 35m"`; every key in `LAB_METRIC_GROUPS` has a label; existing formatter tests still pass unchanged. `toRunData` keeps `round_trips`, `benchmark_curve` and a `null` `win_rate`. `planFor("intraday", …)` has `interval "5m"` and `square_off_time "15:00"`; `planFor("swing", …)` has `interval "D"` and no `square_off_time`. `revealUpTo` before/between/after; `tradingDaysOf` over two days returns two days.
- [ ] **Step 2: Run** `cd vibe-trading && npx vitest run frontend/lib/__tests__` — expect the new cases to fail.
- [ ] **Step 3: Implement** in the existing modules. If an existing format for a key is wrong for the lab (for example a ratio shown as a raw fraction), correct it in place and check the other callers (`RunDetail`, `Reports`, chat cards) still read correctly.
- [ ] **Step 4: Run** the lib tests and `npm run lint` — expect pass.
- [ ] **Step 5: Commit** the files that are yours to commit: `feat(ui): run data and formats for the standard backtest metrics`.

### Task 4: Correct the existing chart for the lab's needs

**Files:**
- Modify: `vibe-trading/frontend/components/charts/CandlestickChart.tsx` (not committed, see "Shared files")
- Test: `vibe-trading/frontend/components/charts/__tests__/` (extend the existing chart test file if there is one; otherwise add `CandlestickChart.lab.test.tsx`)

**Interfaces:**
- Produces, all optional and defaulting to today's behaviour so `RunDetail`, the intraday sidecar and every other caller are unaffected:
  - `levels?: { time: number; stop?: number | null; target?: number | null }[]` — stop and target price lines from the entry bar.
  - `serverIndicatorsOnly?: boolean` — when true the component draws only the `indicators` it is given and computes no moving average itself.
  - Appending one bar, or changing only the last bar, updates the series in place (`series.update`) instead of rebuilding every series. Any other change keeps the existing full redraw.

- [ ] **Step 1: Write the failing tests** for the two behaviours that can be tested without a canvas (extract them as pure helpers inside the same file if they are not already): `isAppendOrTailUpdate(prev, next)` true for one appended bar and for a changed last bar, false for a different series; with `serverIndicatorsOnly`, the list of overlay series built from props contains no locally computed MA.
- [ ] **Step 2: Run** them — expect failure.
- [ ] **Step 3: Implement** the three additions with the smallest change to the component.
- [ ] **Step 4: Run** the chart tests, `npm run lint`, and the existing tests of every page that imports `CandlestickChart` — expect pass.
- [ ] **Step 5:** No commit for this file; record the change in the report.

### Task 5: Page — setup, metrics, Chart / Equity / Trades tabs

**Files:**
- Modify: `vibe-trading/frontend/pages/BacktestingLab.tsx`, `vibe-trading/frontend/pages/RunDetail.tsx` (move its `TradesTab` out, unchanged in behaviour)
- Create: `vibe-trading/frontend/components/run/TradesTab.tsx` (the moved component), `vibe-trading/frontend/components/backtest/SetupBar.tsx`
- Test: `vibe-trading/frontend/pages/__tests__/BacktestingLab.test.tsx`

**Interfaces:**
- Consumes: `api.submitRun`, `api.getRun`, `RunData` (Task 3); `LAB_METRIC_GROUPS`, `formatMetricVal`, `getMetricLabel`, `metricSentiment`; `STYLE_PRESETS`, `planFor`; `MetricsCard`; `CandlestickChart` with `levels` and `serverIndicatorsOnly` (Task 4); `EquityChart`, `RiskDrawdownPanel`, `TopDrawdownsPanel`; `GET /api/analytics/strategies` and `POST /api/analytics/indicators/compute` through the client functions `lib/api.ts` already has for them (add one there only if none exists).
- Produces: page state `{run, bars, indicatorSeries, selectedDay}` for Task 6; `TradesTab` gains an optional `onOpenDay?: (day: string) => void`.

- [ ] **Step 1: Write the failing page test** (`api` mocked): intraday is selected on first render; choosing Swing sets interval `D`; after a completed run the cards show `+4.06%` for `total_return` `0.0406` and "—" for a `null` win rate; a failed run shows the server message; the Trades tab lists one row per round trip.
- [ ] **Step 2: Run** `npx vitest run frontend/pages/__tests__/BacktestingLab.test.tsx` — expect failure.
- [ ] **Step 3: Implement.** Setup bar: symbol, style, interval, strategy, that strategy's parameters with server defaults, capital, from/to (filled from the style's lookback), Run. Status line: run id, status, bars used, fill model. Metric cards per `LAB_METRIC_GROUPS`, rendered with the existing card component. Chart tab: `CandlestickChart` with the run's bars, trade markers, levels and server indicators. Equity tab: `EquityChart` with the benchmark curve (add an optional second series to `EquityChart` if it has none) and `RiskDrawdownPanel` beneath. Trades tab: the moved `TradesTab` fed with round trips, header note "P&L is before fees"; a row click calls `onOpenDay`.
- [ ] **Step 4: Run** the page test, the `RunDetail` tests and `npm run lint` — expect pass.
- [ ] **Step 5: Commit** `feat(ui): backtesting lab with styles, grouped metrics, chart and trades`.

### Task 6: Day replay tab

**Files:**
- Create: `vibe-trading/frontend/components/backtest/ReplayPanel.tsx`
- Modify: `vibe-trading/frontend/pages/BacktestingLab.tsx` (mount the tab; the six bare replay buttons go away)
- Test: `vibe-trading/frontend/components/backtest/__tests__/ReplayPanel.test.tsx`

**Interfaces:**
- Consumes: the existing stream client `getStreamClient()` (`replayStart`, `replayPause`, `replayResume`, `replayStep`, `replaySpeed`, `replaySeek`, `replayStop`, `on`), `revealUpTo`, `tradingDaysOf`, `CandlestickChart` (Task 4), the page state from Task 5. If the stream client lacks something the panel needs (for example delivering replay bar frames to a listener), correct the client in `lib/stream.ts` with a test in `lib/__tests__/stream.*.test.ts` rather than working around it in the panel.

- [ ] **Step 1: Write the failing test** with a fake stream client: the day picker offers only `tradingDaysOf(bars)`; Play sends `replay-start` with the instrument, the run interval (`5m` when the run is daily) and that day's 09:15 as `start_time`; feeding three bar frames shows three bars and only the fills at or before the third bar's time; unmounting sends `replay-stop`; a replay error frame shows its message.
- [ ] **Step 2: Run** it — expect failure.
- [ ] **Step 3: Implement.** Controls: day picker, play/pause, step, speed 1×/2×/5×/10×, scrubber (`replaySeek` by bar index), stop. Bars come from replay `bar` frames for the active run id; the clock is the latest closed bar's time. Indicators and fills are the page's existing arrays passed through `revealUpTo`. Side list: revealed events for the day (time, entry/exit, price, reason) and the day's running gross P&L from round trips closed so far. Stop the replay on unmount, on day change and when a new run starts.
- [ ] **Step 4: Run** the test and `npm run lint` — expect pass.
- [ ] **Step 5: Commit** `feat(ui): day replay reveals the run's trades on the chart`.

### Task 7: Check in the running app

- [ ] **Step 1:** With the API on 8000 and the UI on 3090, open `/backtesting-lab`. Run RELIANCE, intraday, SMA Crossover. Confirm: formatted cards, a chart with markers, Trades rows, no failed request, no console error.
- [ ] **Step 2:** Open a traded day in Replay, play at 5×. Confirm each trade appears at its bar and the day's event list matches that day's rows in Trades. Switch tab mid-replay and confirm the server replay stops (a `replay-stopped` frame, no further bar frames).
- [ ] **Step 3:** Run Swing on the same symbol; confirm daily bars, no square-off, CAGR shown only when the window is 30 days or longer.
- [ ] **Step 4:** Run the whole `interfaces/tests`, `analytics/tests`, `strategy/tests` and `npx vitest run`; record results. Update `vibe-trading/frontend/components/layout/PageHelp.tsx` text for the page if it describes the old controls.
- [ ] **Step 5: Commit** any fixes and the help text.
