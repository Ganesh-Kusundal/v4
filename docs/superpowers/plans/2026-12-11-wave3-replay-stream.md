# Wave 3, replay stream: card-level plan (T11 → T12, then T14 → T15)

> **SUPERSEDED 2026-12-11** by `2026-12-11-single-process-refactor.md` (owner decision). Do not execute from this file.

**Date:** 2026-12-11 · **Owner of `replay/.../backtest.py`:** one writer for the whole stream.
**Decisions taken today:** the TradingLoop redesign is **declined** (0009 section 7 gate): 0008 section 4 stands, no new loop, no splits of `startup.py` / `engine.py` / `backtest.py`. Replay goes first.

## What can actually run now

| Card | Can start? | Why |
|---|---|---|
| T11 logical orders | yes | Depends only on T02, and the acceptance evidence can come from recorded lake bars (see below) |
| T12 terminal / multi-symbol policy | after T11 | Same file; needs T04 consumer (R16 is partial) |
| T14 fee conservation | **no** | Needs T09 (strategy stream) and **T13 (blocked: no external fee-rate evidence)** |
| T15 equity and net metrics | **no** | Needs T14 |

So this stream delivers T11 and T12 now; T14 and T15 wait. Do not substitute default fee rates to unblock them (0009 section 8).

## T11, what the code does today (`backtest.py`, to be confirmed by a failing test first)

* `_on_fill` queues the unfilled remainder in `pending_remainder`; `_flush_remainder` re-submits it at the next bar's open as a **new** `OrderRequest` with a freshly minted `backtest-remainder-N` correlation id. Identity changes on every chase.
* The chase request is rebuilt from `instrument, side, qty, stop/target/trailing` only. Product, binding and the original order's fee-cap family are not carried.
* A zero-fill chase re-queues the same record and then mints another new order next bar, so a zero-fill ACK is never advanced under its own identity; each bar adds an order to the book.
* Only `partial_fills=True` runs reach this path (opt-in, `max_fill_fraction` of bar volume).

## T11, work items (each starts with a failing test)

1. Cumulative fill of a logical order never exceeds its requested quantity, across partials and zero-fill bars.
2. The chase keeps the original order id (or an explicit parent link) and the original product, binding and protection levels.
3. A zero-fill bar advances the pending order under its identity instead of minting a new one.
4. At terminal state (data ends, cancel, expiry) only the unfilled remainder is released and the outstanding quantity is counted.
5. New `replay/tests/test_recorded_order_lifecycle.py`, driven by **recorded lake bars** for a thin symbol, with `partial_fills=True`. Assert the test actually enters the partial and zero-fill branches (otherwise it proves nothing). If no recorded symbol/day enters them, acceptance is **blocked**, not faked (card rule).

## T12, work items (after T11)

Timestamp-keyed multi-symbol event boundaries; explicit gap/stop/target priority (stop already wins ties); no fill before decision; ordinary protection on the final observable bar; an unobservable 15:15 square-off stays unresolved. New `replay/tests/test_recorded_terminal_calendar.py`. `lake_simulator.py` is retired by T22, not patched here.

## Rules for the writer

* Edit in place (the editable venv defeats worktrees, CLAUDE.md lesson 1); run `cd replay && ../.venv/bin/python -m pytest -q -p no:cacheprovider --rootdir .`.
* `backtest.py` already has uncommitted changes (`gross_metrics` label, R09): integrate on top, do not revert.
* Review by an independent A8 pass before T12 starts; T14 may not start before T09 and T13.
