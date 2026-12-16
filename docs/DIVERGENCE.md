# Backtest / paper / live divergences

Ledger of the differences between backtest, paper and live execution.
A row is either **open** (a difference nobody has pinned) or **accepted**
(a deliberate difference with a test that fails if it changes). A fixed
difference leaves the table and is listed under "Fixed" with its test.

Swept against the tree on 2026-12-16. Owner of every row: the project
maintainer. Next review: 2027-03-31.

## Open

None.

## Accepted (pinned)

| Difference | Modes | Why it stays | Test |
|---|---|---|---|
| Pending expiry — backtest `0` (never), paper/live `pending_max_age_bars` (default 3) | backtest vs paper/live | a tape is finite, so a backtest order cannot go stale | `test_mode_clock_and_timestamps.py::TestConfigExplicitness::test_pending_expiry_is_named_per_mode` |
| Session gate — paper refuses fills outside 09:15–15:30 IST (`enforce_session`); backtest has no gate | paper vs backtest | historical bars are in session by construction | `…::TestPaperSessionGate` |
| Clock — paper/live default to the wall clock; a simulated fill needs a reference timestamp or an injected clock and raises without one | paper/live vs backtest | paper and live happen in real time | `…::TestDeterministicFillTimestamp` |
| Fill timestamps — a live fill carries the venue's trade time in IST; one with no venue time is stamped with the wall clock and counted as a fallback | live vs backtest/paper | the venue's time is the true record | `execution/tests/test_live_fill_per_trade_price.py` (`test_venue_trade_timestamp_is_stamped_in_ist`, `test_fallback_fill_is_marked_and_counted`) |
| Sizer equity — backtest sizes from the ledger's cash, live from broker cash | backtest vs live | each mode's own cash is the money it can spend | `strategy/tests/test_sizing_available_cash.py`, `replay/tests/test_backtest_sizes_to_cash.py` |
| Per-bar ordering — backtest sets the clock, applies corporate actions and advances volume-capped resting orders before strategies see a bar; paper runs the same steps after them, live skips them. Backtest alone records a per-bar mark-to-market | backtest vs paper/live | no effect today: boot passes no corporate actions, never enables `partial_fills`, and the wall clock cannot be set. Turning any of those on for paper needs the ordering fixed first | `…::TestPerBarOrdering` |

Tests named `test_mode_clock_and_timestamps.py` are in `trading/tests/parity/`.

## Fixed

- **Indicator path fork.** `build_pipeline` is the one place a strategy engine
  is built and it always supplies `AnalyticsRuntime`; the hand-rolled fallback
  is gone. `…::TestAnalyticsPathParity`, `test_paper_live_analytics_wiring.py`.
- **Traded-bar freeze.** Boot binds `OrderFilled` to the aggregator
  (`FeedService.bind_bar_aggregator`). `…::TestTradedBarFreeze`,
  `market_data/tests/feed/test_fill_freezes_bar.py`.
- **Cash gating.** Every mode builds the engine with `allow_negative_cash=False`.
  `…::TestConfigExplicitness::test_backtest_cash_is_gated_like_paper`.
- **Costs.** A backtest given no calculator gets the schedule `FeeCalculator`.
  `…::test_backtest_charges_fees_without_being_asked`,
  `test_backtest_capped_fee_parity.py`.
- **Replay never trades.** The replay modules import nothing that can place an
  order. `…::TestReplayNeverTrades`.
- **15:30 final bar (A5), late-tick revisions (T1, A4).** `SessionCloseFlush`;
  `test_eod_flush.py`, `test_sba_late_tick_parity.py`.

Source: `docs/audit/2026-11-06-principal-architecture-review.md` §4.3.
