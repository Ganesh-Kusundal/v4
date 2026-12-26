# Tick Lab as a native strategy: design

Status: proposed, 2026-12-27. Nothing is built yet.

## Goal

Move `tmp/tick_lab` (HalfTrend on the three 09:45 momentum picks) into the app.
One strategy object, one selector and one pipeline must serve backtest, replay,
paper and live. Stops and targets are checked on every tick in every mode. A new
"Tick Lab" tab shows a day's picks and replays each one.

Chosen by the owner on 2026-12-27: HalfTrend on 09:45 picks first, and tick level
exit checks in every mode.

## What "zero parity" means here

Given the same tick tape, backtest, replay, paper and live produce the same fills,
positions and cash. That is testable and is the acceptance gate.

It does not mean a past day replayed from the lake equals what live did that day.
The lake holds 1 minute bars, so backtest and replay use modelled ticks (open,
first extreme, other extreme, close). Live sees real ticks. The two tapes differ,
so their results can differ. Only recorded real ticks can close that gap.

## What exists and is reused

| Need | Native part |
|---|---|
| One pipeline for all modes | `build_pipeline` in `application/pipeline.py`, proven by `trading/tests/parity/test_four_mode_boot_parity.py` (per candle today) |
| Strategy contract | `Strategy` protocol, `build_signal`, `protective_request`, `SquareOff` |
| HalfTrend maths | `tradex_analytics` indicator `halftrend` (golden tested) |
| Pick at a time, causal | `SelectorSpec`, `rank_intraday_candidates`, `select_intraday_watchlists` (history), `build_candidates_from_bars` (live), `test_selector_parity` |
| Modelled ticks | `SyntheticTickGenerator`, method `ohlc` |
| Replay that trades | `ReplayRun` in `replay/drivers.py` (exists, no caller yet) |
| Fees and slippage | `schedule_for(INTRADAY)`, `SlippageModel` |
| Page parts | `CandlestickChart`, `EquityChart`, `TradesTab`, `SetupBar` |

## What is missing and must be added

1. **Selector rule.** Tick lab ranks by `abs_morn_x_or` (size of the morning move
   times the opening range). The native kernel ranks by `rel_vol`, `pre_ret`,
   `gap_pct` or `orb_strength`. Add the rule to `domain/selector.py` and to both
   builders. The decision at 09:45 uses bars that started before 09:45 only.
2. **Strategy.** New `extensions/strategies/halftrend_momentum.py`. It reads 5
   minute bars, enters on a HalfTrend flip after the entry start time, reverses on
   the opposite signal under the v2 rule, caps trades per day, and is flat by the
   square off time. It trades long and short. It must be added to `__all__` and to
   the table in `application/backtest_runs.py`.
3. **Tick level exits in the shared pipeline.** Today `ProtectiveExitModel` looks
   at finished candles only. Add a quote path so a resting stop or target fills on
   the tick that crosses it, and an entry decided on a finished bar fills on the
   next tick. This is opt in through a new `ExecutionKnobs` field, default off, so
   every existing strategy and its proven per candle parity stay as they are.
4. **Ticks in a backtest.** The backtest driver expands each 1 minute bar into
   modelled ticks before the pipeline sees it, when the knob is on. Tick lab uses
   16 ticks a minute on straight lines; the native `ohlc` method gives 4. Use the
   native 4: the extra 12 are interpolation and add no information.
5. **Selection inside a run.** A day run service picks the stocks, then feeds the
   picks' bars through one pipeline with one strategy instance per pick on shared
   cash. No such service or API exists.
6. **Replay that trades.** Wire `ReplayRun` to the day run so the tab can play,
   pause, step and seek with real pipeline fills. The chart stream replay stays
   as it is (a test forbids it from reaching the execution engine).
7. **Strategy on paper orders.** `tradex serve` wires strategies in live mode
   only. Allow it for paper orders with live data, from `TRADEX_STRATEGY_IDS`.
8. **Leverage.** Tick lab sizes at 5x with 95% of buying power. Native sizing and
   the paper cash check use full notional and nothing models leverage.

## Known differences from the tick lab page

- **Fees.** Tick lab uses the v2 ledger with two corrections. Native uses
  `schedule_for(INTRADAY)`. Numbers will differ slightly.
- **HalfTrend entry rules.** Tick lab calls v2's profile code in
  `/Users/apple/Downloads/v2/src`. The port rewrites those rules on the native
  indicator. A comparison test on real stock days measures the gap.
- **No stop on the page.** The tick lab page runs HalfTrend with no stop. The
  tick stop exists only in `sim.py` for its audit. The native strategy takes the
  stop as a parameter, off by default, so the baseline matches the page.

## Build order

| Phase | Delivers | Risk |
|---|---|---|
| 1 | Selector rule, strategy, day run service, `POST /api/ticklab/run`, the tab, on the existing per candle path | Low. No shared code changes. |
| 2 | Tick level exits behind the knob, ticks in the backtest, a four mode parity test on a tick tape | High. Changes the pipeline every strategy uses. |
| 3 | `ReplayRun` wired to the tab | Medium |
| 4 | Strategy on paper orders with live data | Medium. Touches both serve paths. |
| 5 | Leverage in sizing and the paper cash check | High. Money maths. |

Phase 1 is useful by itself and gives the comparison against `tmp/tick_lab`
before the core is touched.

## Acceptance

- `test_four_mode_boot_parity` passes with the new strategy on a candle tape
  (phase 1) and on a tick tape with the knob on (phase 2).
- The strategy parity gate for everything in `__all__` passes.
- Selector parity: lake picks equal live bar picks for the new rule.
- A comparison on 15 stock days against `tmp/tick_lab/sim.py` reports the pick
  list match and the fill differences, with each difference explained.
- The full Python and UI suites show no new failures against the baseline.

## Open decisions

1. Leverage: build 5x natively (phase 5), or run the native version at 1x?
2. Short selling is off by default outside the backtest. Turn it on for this
   strategy in paper and live?
3. Recorded real ticks: a `TapeRecorder` exists. Whether it stores enough to
   replay a past day with real ticks is not checked yet.
