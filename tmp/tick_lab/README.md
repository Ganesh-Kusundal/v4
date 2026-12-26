# Tick Lab

Pick a date, see that day's 09:45 momentum picks, and replay each one tick by
tick with the HalfTrend strategy trading on the same ticks.

    /Users/apple/Downloads/v2/.venv/bin/python server.py --port 8791   # then open http://localhost:8791
    /Users/apple/Downloads/v2/.venv/bin/python audit.py --cases 15     # independent audit, exits 1 on any failure
    /Users/apple/Downloads/v2/.venv/bin/python -m pytest test_sim.py test_audit.py

## What is real and what is modelled

- **Prices are real to the minute.** The lake has 1-minute bars, no ticks. Each
  minute becomes 16 ticks: open, first extreme, other extreme, close, joined by
  straight lines. Which extreme came first inside a minute is a guess; `audit.py`
  reports P&L under the opposite order so the size of that guess is visible.
- **Selection** is `tmp/momentum_abs/select_momentum_abs.py`, top 3 at 09:45.
- **Strategy** is parity_lab's `ParityEngine` (HalfTrend, v2 port), fed each
  5-minute bar only after a later minute has arrived.

## Fill rules

| Event | Decided | Filled at |
|---|---|---|
| Entry, HalfTrend exit | when a 5m bar completes | the next tick |
| Stop, "tick" mode | every tick, as a resting order | the tick that crosses it |
| Stop, "bar" mode (v2's rule) | when a 5m bar completes, if the bar touched the stop and v2's momentum guards agree | the next tick (v2 itself books the stop level) |
| End of day | last bar | the day's last print |

Slippage (bps) moves every fill against the trader, then the price is rounded
to the exchange tick. A new position's stop starts `ATR × multiple` from the fill.

## Differences from the v2 ledger (deliberate, only inside Tick Lab)

- Brokerage is charged on both legs (v2 charges the sell leg only).
- Capital after a short moves by the trade's P&L (v2 moves it the opposite way,
  which mis-sizes the next trade by about 1%).
- Charges and slippage are inputs (`sim.DEFAULT_COSTS`, the Costs form on the page).

## Not modelled

Market impact and partial fills for large orders, real intra-minute order of
prices, circuit limits, the 11:05 midday picks, survivorship (the universe is
today's Nifty 500), and corporate-action adjustment of prices.

## Server reload and trades per day

- `server.py` restarts itself (same process id) within about a second of any `*.py` here or in
  `../parity_lab/parity/` changing. `ui/` files are read on every request and need no restart.
- "Max trades" on the page (`max_trades` on `/api/scan`, `/api/sim`, `sim.simulate`, `audit.py --max-trades`)
  sets entries per stock per day. Left out, v2's caps apply: 4, or 3 once a trade has lost. The page sends 10.

## Reset to the baseline (2026-12-26)

Tick Lab is back to one thing: HalfTrend (v2) on the three 09:45 momentum picks, with no stop loss. The
band, Renko, hold, price-action and pullback-only strategies, the entry filters, the model and price-action
pick lists, and the screener, RSI and VT Robot studies were removed, with their result files. The full copy
from before the reset, results included, is in `tmp/_backups/tick_lab_2026-12-26_full/`.

`sim.py` still has the two stop modes ("tick" and "bar") because `compare.py` and `audit.py` measure them;
the page and the server always run with no stop.
