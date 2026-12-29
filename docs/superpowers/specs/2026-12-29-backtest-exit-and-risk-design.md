# Backtest exits and risk rules: findings and design

Date: 2026-12-29. Reviewed commit: `17f9a524`. Plan: `docs/superpowers/plans/2026-12-29-backtest-exit-and-risk-fixes.md`.

## Summary

The accounting is right: cash rebuilt from fills and fees matched final equity exactly in four 300-bar runs with long and short bracket trades. The problems are in exits, protection and risk gates. The existing tests stay green (`replay` 218, `strategy` 509, parity 211 passed) because several of them pin the faulty behaviour.

Backtest, replay, paper and live share one risk manager and one strategy engine, so F1, F3 and F5 reach paper and live. `2026-12-28-audit-remediation.md` treats the execution core as clean and off limits. This work changes `execution/src/tradex_execution/risk.py` on purpose, on the evidence in F1.

## What was checked, and how

Probe scripts ran against an export of the reviewed commit, on made-up bars with known answers and on stored March to August 2026 bars. F1 was shown on `RiskManager` with supplied positions and in backtests, not through a broker. The Lab page was read, not opened in a browser.

## Findings

| # | Finding | Evidence |
|---|---|---|
| F1 | Risk gates refuse orders that close a position: order value, cash (covering a short), position value, gross, net and rate limit. | With an order cap of ₹1,005 and 10 shares bought at 100.05, the exit at 110 was refused twice; the shares sold at 79.96. With one order a minute, a stop was refused twice and sold at 49.975. Paper and live carry an order cap and a rate limit by default. |
| F2 | A reduce-only exit is cut to the order cap. | 900 held, 833 sold, 67 left open. |
| F3 | A stop without a target is dropped. The entry goes in unprotected. | Price fell to 60 with a stop declared; nothing was sold. |
| F4 | Only one lot per strategy exits on a bar. | Two lots with stop 95: one sold at 94.7625, the other a bar later at 80. |
| F5 | An entry that opens past its own stop is placed without protection. | Open 94, stop 95: filled, no stop. |
| F6 | The default stop price is the worst price of the bar. | Stop 95, bar falling 99 to 90: sold at 90. The documents say 94.7625. |
| F7 | Recording-only strategies (they append signals and return nothing) bypass the held-quantity check. | Sell 50 with 10 held sold 50; a reduce-only sell while flat opened a short. |
| F8 | Partial fills give fractions of a share. | 6.6 shares. |
| F9 | One lot is traded even when its risk is above the budget. | ₹5,000 risked against a ₹1,000 budget. |
| F10 | A strategy that returns a list of signals is ignored silently. | No order, no log line. |
| F11 | The Lab page offers no risk, sizing or stop-price input. Unknown sizing keys and extra symbols are accepted and ignored by the API. | `sizing: {}` is sent every time; a two-symbol plan runs the first symbol only. |

Effect of F6 on `bracket_breakout`, net result on ₹1 lakh, March to August 2026:

| Bars | Symbol | Worst price (now) | Realistic price (proposed) |
|---|---|---:|---:|
| 5m | RELIANCE | −48,217 | −36,425 |
| 5m | INFY | −44,880 | −32,221 |
| 5m | SBIN | −49,476 | −35,384 |
| 15m | RELIANCE | −18,746 | −13,324 |
| 15m | INFY | −27,876 | −20,458 |
| 15m | SBIN | −34,729 | −26,601 |
| 1h | RELIANCE | −14,431 | −12,362 |
| 1h | INFY | −5,447 | +122 |
| 1h | SBIN | −18,754 | −14,036 |

The strategy still loses in eight of nine cases, so F6 is not hiding a good strategy.

## Decisions

**D1. A proven reduction is never refused by a size, cash, exposure or rate gate.** An order is a proven reduction when positions are readable, the instrument is held on the opposite side, and the order quantity plus every same-side working or reserved quantity is no more than what is held. Two closes for one position therefore cannot flip it. The live-orders switch still applies. A reduction still counts in the rate window. Anything not proven goes through every gate as today. A reduce-only exit is sized to everything held.

**D2. Every triggered lot exits on the bar that triggers it**, at its own price, once per bar. A refused lot is retried on the next bar, not in a loop.

**D3. A stop without a target is valid** in the signal, the sizer, strict mode and simulated venues. A target without a stop stays invalid. Brokers here accept stops only as a stop and target pair, so the live source refuses a plain order carrying a stop or a trail before anything is sent. A refused entry is safer than an unprotected one.

**D4. An entry whose stop or target is on the wrong side of its fill price is refused and logged**, in every mode. This is the existing `strict_brackets=True`, made the default. Signals with no levels are unaffected, and a reduce-only exit is never refused for its levels. Runs that filled such entries will show fewer trades.

**D5. The default stop price is the realistic one (`ohlc`).** If the bar opens past the stop, it fills at the open. Otherwise it fills at the stop less 25 bps, never outside the bar. `stress` (the worst price of the bar) stays as an option. The user confirmed this on 2026-12-29; past results change. The API's existing `fill_model` field carries it: `simulated` means realistic, `stress` means worst price. Stored runs labelled `simulated` before this change used the worst price; they are not rewritten.

**D6. Recording-only strategies use the same sizing and protection path as the others.**

**D7. Partial fills are whole lots** (whole shares for equities). A cap below one lot fills nothing on that bar.

**D8. If one lot risks more than the budget, the entry is refused** with the reason logged. This replaces the documented one-lot floor on the stop-distance path only. The fixed-amount path keeps it.

**D9. An ignored return value is logged once per strategy.**

**D10. The API refuses unknown sizing keys, unknown `fill_model` values and more than one symbol for a backtested run (422).** The Lab page gets four optional inputs: risk per trade, maximum order value, maximum daily loss, and stop price rule.

**D11. One table entry adds a strategy.** Factories and parameter types are derived from it.

## Kept as it is

- Entry at the next bar's open plus 5 bps. Stop wins when one bar touches both levels.
- A target fills 5 bps below its level (109.945 for 110). A real limit order would get 110, so this slightly understates results. Making it a limit order risks it never filling in the paper order-book mode.
- Tick exits model four prices per bar and are not real ticks. Under the realistic rule they can be worse than bar mode, because the next modelled price may be the low.
- Sizing uses starting capital; it does not compound.

## Not in this work

Limit entries, several targets per trade, compounding, one run over several symbols, the separate simulator in `routes/lake_simulator.py`, and the Tick Lab strategy table (it has uncommitted changes).
