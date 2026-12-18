# Backtesting Lab — design

Date: 2026-12-16. Status: approved by the user 2026-12-16; amended the same day after the builder check (see the last section).

## Intent

The Backtesting Lab page (`vibe-trading/frontend/pages/BacktestingLab.tsx`)
runs a backtest but tells the user almost nothing: daily bars only, six raw
numbers, a fills table with empty columns, and replay buttons that draw
nothing. The user wants a page they can trust a strategy on: pick a trading
style, see the standard metrics, and watch any single day replay on a real
candlestick chart with indicators and the strategy's trades.

## Goals

1. **Trading style** selects bars, window and position rule. Intraday is the default.
2. **Standard metrics**, formatted for a person (percent, ₹, counts).
3. **Price chart** with the run's trades and chosen indicators.
4. **Round-trip trades table** (entry, exit, P&L, holding time, exit reason).
5. **Day replay**: pick a date inside the run, watch that day's candles play
   with indicators, and see each trade appear when the clock reaches it.

## Non-goals

- New strategies, a strategy editor, or parameter optimisation.
- Multi-symbol/portfolio backtests (the run stays single-symbol).
- Walk-forward, Monte Carlo, or saving runs to the report library.
- Options or futures.

## Anti-goals

- Replay must not place orders or produce trades of its own
  (`TestReplayNeverTrades` holds this). Replay only *reveals* a finished run.
- No metric is computed in the browser. CLAUDE.md rule 8: every number comes
  from the backend packages. The page formats, it does not calculate.
- The replay and the results must never disagree about a trade.

## Constraints

- One FastAPI app, routes under `/api/`. Runs go through
  `POST /api/research/runs` (202 + run id) and `GET /api/research/runs/{id}`.
- The run result is `_backtest_driver_payload` in
  `interfaces/src/tradex_interfaces/routes/chart.py`; the chart backtest route
  and the lake simulator share it, so additions must be additive.
- `interfaces/contracts/schema.json` and
  `vibe-trading/shared/generated/api.ts` are generated from the app; regenerate
  after any contract change.
- The lake holds 1-minute NSE equity bars; other intervals are aggregated.
- Chart timestamps are UTC seconds of IST wall clock.
- Another session has uncommitted edits in `fastapi_app.py`, `surface.py`,
  `_compat_v1.py`, `market_overview.py`, `vibe-trading/frontend/lib/api.ts`
  and several frontend files. Do not revert or commit those hunks.

## Approaches considered

- **A. Run first, then reveal (chosen by the user).** The server runs the
  backtest; the existing server replay clock plays the day's candles; the page
  draws each fill, stop and target when the clock passes its time. Trades are
  the backtest's own, and the server replay path gets exercised.
- **B. Browser-only player.** Animate fetched bars with a timer. Simplest, but
  does not exercise the server replay, which the user wants to check.
- **C. Strategy trades inside the replay.** Closest to live, but breaks the
  "replay never trades" rule and creates a second source of trades.

## Design

### 1. Trading style (page + small backend rule)

| Style | Interval | Default window | Position rule |
|---|---|---|---|
| Intraday (default) | 5m (1m, 15m selectable) | last 5 trading days | flat by 15:15 IST each day |
| Swing | D | last 6 months | held overnight |
| Positional | D | last 2 years | held overnight |

The style sets defaults; interval and dates stay editable. The request gains
one optional field, `square_off_time` ("HH:MM" IST, absent = hold overnight).
The page sends `"15:15"` for intraday.

**Square-off is new backend behaviour.** The engine has no end-of-day exit
today. It goes in `tradex_strategy` as a wrapper around any strategy: from
`square_off_time` to the session close it drops entry signals, and on the
first bar at or after that time it emits an exit for an open position, with
reason `square_off`. One wrapper, applied by the research route when the field
is present; strategies themselves do not change.

### 2. Strategies and parameters

Still the three registered strategies (`sma_cross`, `mean_reversion`,
`bracket_breakout`). The page shows each strategy's parameters with their
defaults, read from a new `GET /api/research/strategies` that returns
`_STRATEGY_DEFAULTS` and `_STRATEGY_PARAM_TYPES`, so the page hardcodes neither
the list nor the defaults. Registering more strategies is out of scope.

### 3. Metrics (backend payload, additive)

`_backtest_driver_payload` adds to `metrics`, all taken from `BacktestResult`
or `tradex_analytics.round_trips_from_fills`:

- Returns: `total_return`, `cagr` (daily styles only), `net_profit` (₹),
  `benchmark_return` (buy-and-hold of the same symbol over the same bars).
- Risk: `max_drawdown`, `volatility`, `sharpe`, `sortino`, `calmar`,
  `exposure`.
- Trades: `num_round_trips`, `win_rate`, `profit_factor`, `expectancy`,
  `avg_win`, `avg_loss`, `largest_win`, `largest_loss`,
  `avg_holding_minutes`, `max_consecutive_losses`.
- Costs and honesty: `total_fees`, `num_trades` (fills), `num_rejected`,
  `num_unfilled`.

A metric that cannot be computed (no closed trade, too few bars) is `null`,
and the page shows "—", never 0.

The payload also adds `round_trips` (entry/exit time and price, qty, side,
gross and net P&L, return %, holding minutes, exit reason) and
`benchmark_curve` (same time axis as `equity_curve`).

### 4. Page layout

Top to bottom:

1. **Setup bar** — symbol, style, interval, strategy, parameters, capital,
   date range, Run.
2. **Run status line** — run id, status, data source, bars used, fill model.
3. **Metric cards** in four groups: Returns, Risk, Trades, Costs.
4. **Tabs**
   - *Chart*: candlesticks with entry/exit markers, stop/target lines and
     chosen indicators (existing `CandlestickChart`).
   - *Equity*: strategy vs buy-and-hold, with drawdown underneath.
   - *Trades*: the round-trip table; clicking a row opens that day in Replay.
   - *Replay*: see below.

Indicators are picked from the backend registry list and computed by the
existing indicator endpoint; the strategy's own indicators are pre-selected.

### 5. Day replay

- A date picker limited to trading days inside the run's window, a
  play/pause/step control, speed (1×, 2×, 5×, 10×) and a scrubber.
- On start the page sends `replay-start` with the instrument, the run's
  interval and the day's 09:15 start, and subscribes to that replay's bars.
- The chart draws bars as frames arrive. The page already holds the run's
  fills and the day's indicator series; it shows only the part whose time is
  at or before the replay clock. Nothing is computed while replaying.
- A side panel lists the day's events as they are revealed (entry, stop,
  target, exit, square-off) with running P&L for the day, taken from the
  round-trip records.
- Stop, leaving the tab, or starting another run ends the replay
  (`replay-stop`). A replay error shows in the panel and leaves the static
  chart usable.
- If the run used daily bars, replay plays the chosen day on 5-minute bars
  and marks the day's fills at the bar that contains them.

## Error handling

- Run failed, no bars in window, unknown symbol: shown in the status line with
  the server's message; previous results are cleared.
- Stream not connected: Replay shows "stream offline" and a retry; the other
  tabs keep working.
- Empty results (no trades): cards show "—" for trade metrics and the chart
  still renders.

## Testing

- Backend: payload metrics against a hand-computed fixture; square-off wrapper
  (exits at the time, blocks later entries, no-op when flat); strategies
  endpoint; OpenAPI regenerated.
- Frontend: formatting helpers, reveal-up-to-clock selector, style defaults.
- By hand in the running app: an intraday run on RELIANCE, check a replayed
  day's trades against the Trades tab.

## Left to the builder

- Component split inside the page, chart colours, exact card order.
- Whether `benchmark_curve` shares `EquityChart` or needs a second series prop.
- Scrubber implementation over `replay-seek`.

## Calls made by the author (not the user)

- The three styles, their intervals and default windows.
- Square-off at 15:15 IST, implemented as a strategy wrapper.
- Keeping the strategy list at three.
- Daily-bar runs replay on 5-minute bars.

## Amendments after the builder check (author's calls)

These replace the matching text above.

1. **Square-off is at 15:00 IST, not 15:15.** Orders fill at the next bar's
   open, and stored 1-minute data can end at 15:14, so a 15:15 exit could fill
   the next morning. Rule: from the bar that starts at `square_off_time` minus
   one interval, entries are dropped and an open position gets one reduce-only
   exit, which fills at the `square_off_time` open on 1m, 5m and 15m alike.
2. **No contract change.** `square_off_time` travels inside the existing
   free-form `strategy.params`; the research route takes it out before building
   the strategy. The result is already an untyped dict. `schema.json` and the
   generated `api.ts` are not regenerated.
3. **No new strategies endpoint.** `GET /api/analytics/strategies` already
   returns each backtestable strategy's parameters, types and defaults.
4. **Per-trade P&L is gross of fees** and labelled so; fees are shown as the
   run total. Attributing fees per trade is engine work and out of scope.
   `win_rate`, `profit_factor` and `expectancy` are likewise gross.
5. **Exit reason** on a round trip is the `reason` of the fill that closed it.
6. **New frontend files only.** `lib/api.ts` and `CandlestickChart.tsx` carry
   another session's uncommitted work and are not edited. The lab gets its own
   small client module and its own chart component (`LabChart`), which draws
   server-computed series only and appends bars without a full redraw.
7. **Replay speed:** 1x is one bar per second (75 seconds for a 5-minute day).

8. **Amendment 6 is withdrawn (user instruction, 2026-12-16: "use the infra we
   have and correct it as needed").** No parallel client module and no
   `LabChart`. The page reuses `lib/api.ts`, `lib/formatters.ts`,
   `MetricsCard`, `CandlestickChart`, `EquityChart`, `RiskDrawdownPanel` and
   `RunDetail`'s trades tab, and corrects them where they fall short
   (`CandlestickChart` gains stop/target lines, a server-indicators-only mode
   and in-place bar updates). The backend follows the same rule: numbers
   already computed by `tradex_analytics` / `BacktestResult` are reused, and
   only missing ones are added, next to the related code.
