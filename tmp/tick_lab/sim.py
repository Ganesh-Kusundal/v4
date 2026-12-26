"""Tick-driven replay of the HalfTrend engine (reuses parity_lab's ParityEngine).

The lake has 1-minute bars, not ticks. Each minute becomes a tick path
open -> first extreme -> other extreme -> close (v4 SyntheticTickGenerator's
"ohlc" method, with straight lines between the four prints). So a stop fires in
the right minute at a price that minute traded, but the order of high and low
inside one minute is a guess.

Fill rules:
  - stop: a resting order checked on every tick, filled at the tick that crosses it
  - entries / HalfTrend exits: decided when a 5m bar completes, filled at the next tick
  - slippage (bps) moves every fill against the trader before tick rounding

Ledger corrections applied here and nowhere else (see market()): brokerage on
both legs, and capital after a short moves by the trade's P&L.
"""
from __future__ import annotations

import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd

LAB = Path(__file__).resolve().parent.parent / "parity_lab"
for _p in ("/Users/apple/Downloads/v2", "/Users/apple/Downloads/v2/src", str(LAB)):
    sys.path.insert(0, _p)

import broker.charges as _charges                       # noqa: E402
import broker.ledger as _ledger                         # noqa: E402
import parity.engine as _pe                             # noqa: E402
from broker.money import round_money, round_to_tick, tick_size_for_price  # noqa: E402
from marketdata.resample import resample_ohlcv          # noqa: E402
from parity.drivers import to_fills                     # noqa: E402
from parity.engine import ParityEngine                  # noqa: E402
from parity.lake import load_1m                         # noqa: E402

CAPITAL = 1_000_000.0   # total across the day's picks (was 1 crore until 2026-12-26)
STEPS = 5  # ticks per leg; 3 legs -> 16 ticks a minute
# fractions of traded value, except brokerage_cap (rupees an order) and slippage_bps
DEFAULT_COSTS = {**_charges.RATES, "slippage_bps": 0.0}
_LEDGER = ("open_long", "open_short", "close_long", "close_short")


@contextmanager
def market(costs: dict):
    """Run one simulation under `costs`. Patches module globals, so callers serialise runs.

    shortcut: process-wide patch restored on exit, fine for one sim at a time;
    pass a ledger object into the engine if sims ever need to run in parallel.
    """
    rates0, v1 = dict(_charges.RATES), _ledger.calculate_brokerage_v1
    orig = {n: getattr(_ledger, n) for n in _LEDGER}
    slip = costs["slippage_bps"] / 1e4

    def close_short(i, cover, short_price, qty, short_brok, cash, *a, **k):
        r = orig["close_short"](i, cover * (1 + slip), short_price, qty, short_brok, cash, *a, **k)
        # the v2 ledger books a short like a purchase, so cash moves opposite to the
        # P&L; put back the cash held before the short, plus the trade's P&L
        fixed = round_money(cash + qty * round_to_tick(short_price) - round_money(short_brok)
                            + r.transaction["Profit"])
        r.transaction["Final Investment"] = fixed
        return replace(r, final_investment=fixed)

    patched = {
        "open_long": lambda i, px, cash, pct=0.95: orig["open_long"](i, px * (1 + slip), cash, pct),
        "open_short": lambda i, px, cash, pct=0.95: orig["open_short"](i, px * (1 - slip), cash, pct),
        "close_long": lambda i, px, *a, **k: orig["close_long"](i, px * (1 - slip), *a, **k),
        "close_short": close_short,
    }
    try:
        _charges.RATES.update({k: costs[k] for k in rates0})
        # v2 charges brokerage on the sell leg only; a broker charges every order
        _ledger.calculate_brokerage_v1 = lambda q, px, action: round_money(
            _charges.calculate_brokerage(int(q), round_to_tick(px), action))
        for n, f in patched.items():
            setattr(_pe, n, f)
        yield
    finally:
        _charges.RATES.update(rates0)
        _ledger.calculate_brokerage_v1 = v1
        for n in _LEDGER:
            setattr(_pe, n, orig[n])


def bar_ticks(t: int, o: float, h: float, l: float, c: float,
              path: str = "ohlc") -> list[tuple[int, float]]:
    """path "ohlc": an up minute prints its low first. "reverse": the other order."""
    low_first = (c >= o) != (path == "reverse")
    a = (o, l, h, c) if low_first else (o, h, l, c)
    n = 3 * STEPS
    out = []
    for i in range(n + 1):
        s = min(i // STEPS, 2)
        f = (i - s * STEPS) / STEPS
        out.append((t + round(i * 59 / n), round(a[s] + (a[s + 1] - a[s]) * f, 2)))
    return out


def check(fills: list[dict], ticks: list[tuple[int, float]], pnl: float,
          slippage_bps: float = 0.0) -> dict:
    """Every fill must sit on the tick tape the page replays, after slippage, within one price tick."""
    at, first = dict(ticks), {}
    for t, px in ticks:
        first.setdefault(t - t % 60, px)
    bad = []
    for f in fills:
        if f["reason"] == "eod":            # booked at the day's last print
            ref = ticks[-1][1]
        elif f["t"] in at and f["reason"] == "trail":
            ref = at[f["t"]]                # a resting stop: the tick that crossed it
        else:
            ref = first.get(f["t"])         # bar decision: first tick of the next minute
        want = None if ref is None else round_to_tick(
            ref * (1 + (1 if f["side"] == "buy" else -1) * slippage_bps / 1e4))
        if want is None or abs(want - f["px"]) > tick_size_for_price(f["px"]) + 1e-6:
            bad.append({"t": f["t"], "action": f["action"], "px": f["px"], "tick": want})
    return {"fills": len(fills), "mismatches": bad,
            "pnl_gap": round(sum(f["dpnl"] for f in fills) - pnl, 2)}


def simulate(symbol: str, day: date, *, stop: str = "tick", mult: float = 0.3,
             nsym: int = 3, costs: dict | None = None, path: str = "ohlc",
             m1: pd.DataFrame | None = None, flip: bool = False,
             entry_start: str | None = None, max_trades: int | None = None) -> dict:
    """HalfTrend (the v2 engine) on one stock-day. `m1` overrides the lake read (the look-ahead test
    passes a truncated day).

    stop: "none" = no stop, the page's only mode; "tick" = resting order hit on any tick; "bar" = v2's
    rule, looked at only when a 5m bar completes and only acted on if its momentum guards agree, filled
    at the next tick. The two stop modes are kept for compare.py and audit.py.

    entry_start: "HH:MM", no entries before it; None keeps the 09:50 default.

    flip: v2 reverses on an opposite signal only when the trade it closes was not a loss; True reverses
    on every opposite signal.

    max_trades: entries allowed per stock per day. None keeps v2's caps (4, or 3 once a trade has lost).
    """
    if max_trades is not None and max_trades < 1:
        raise ValueError("max_trades must be at least 1")
    if stop not in ("tick", "bar", "none"):
        raise ValueError(f"unknown stop mode {stop!r}")
    costs = {**DEFAULT_COSTS, **(costs or {})}
    if m1 is None:
        m1 = load_1m(symbol, day)
    with market(costs):
        return _run(symbol, day, stop, mult, nsym, costs, path, m1, flip, entry_start, max_trades)


def _run(symbol, day, stop, mult, nsym, costs, path, m1, flip=False, entry_start=None, max_trades=None):
    b5 = resample_ohlcv(m1, "5min")  # labelled by the bucket's last minute
    eng = ParityEngine(
        investment=CAPITAL / nsym * 5.0, candles=30, profile_name="halftrend",
        use_tsl=stop != "none", entry_start=entry_start, max_trades_per_day=max_trades or 4,
        max_trades_on_loss_day=max_trades or 3, position_size_pct=0.95,
        trailing_stop_atr_mult=mult, disable_reverse_after_loss=not flip,
        max_daily_loss_pct=0.05, trade_day=day, precompute_indicators=True,
        indicator_template=b5)
    # the engine fills at the 1m open "label + 6 min"; shifting the tape 5 min
    # makes that the next tick after the bar completes (label + 1 min)
    shifted = m1.copy()
    shifted.index = shifted.index + pd.Timedelta(minutes=5)
    eng.set_m1(shifted)
    n, i = len(b5), 0
    ticks, stops = [], []

    def level():
        return float(eng.trailing_stop_loss) if (eng.in_trade or eng.in_short) and stop != "none" else None

    def feed(k):
        before = len(eng.transactions)
        if k < n - 1:
            eng.on_bar5(b5.iloc[k], next_open=float(b5.iloc[k + 1]["Open"]))
        else:
            eng.eod_exit(b5.iloc[k])
        when = b5.index[k] + pd.Timedelta(minutes=1)
        for tx in eng.transactions[before:]:
            tx["Time"] = when  # booked at the next tick, not at the bar label
            if stop == "tick" and tx.get("Action") in ("Buy", "Short"):
                # the engine's first trail can sit at or beyond the fill price, which a
                # resting order would hit on the entry tick; start it mult x ATR away
                gap = mult * float(eng._ind.frame.loc[b5.index[k], "ATR"])
                if tx["Action"] == "Buy":
                    eng.trailing_stop_loss = min(eng.trailing_stop_loss, eng.buy_price - gap)
                else:
                    eng.trailing_stop_loss = max(eng.trailing_stop_loss, eng.short_price + gap)
        if when.date() == day:
            stops.append((when.value // 10**9, level()))

    for ts, r in m1.iterrows():
        while i < n and b5.index[i] < ts:  # every 5m bar that completed before this minute
            feed(i)
            i += 1
        if ts.date() != day:
            continue
        for t, px in bar_ticks(ts.value // 10**9, r.Open, r.High, r.Low, r.Close, path):
            ticks.append((t, px))
            if stop != "tick":
                continue
            sl = eng.trailing_stop_loss
            if eng.in_trade and px <= sl:
                eng._apply_close(_pe.close_long(
                    pd.Timestamp(t, unit="s"), px, eng.buy_price, eng.quantity,
                    eng.buy_brokerage, eng.final_investment, eng.cumulative_profit,
                    eng.total_profit, action="TSL Sell"), "Sell")
                stops.append((t, None))
            elif eng.in_short and px >= sl:
                eng._apply_close(_pe.close_short(
                    pd.Timestamp(t, unit="s"), px, eng.short_price, eng.quantity,
                    eng.short_brokerage, eng.final_investment, eng.cumulative_profit,
                    eng.total_profit, action="TSL Cover"), "Cover")
                stops.append((t, None))
    while i < n:
        feed(i)
        i += 1

    fills = to_fills(eng.transactions)
    warm = m1[m1.index.date < day]
    pnl = round(float(eng.total_profit), 2)
    return {
        "symbol": symbol, "day": day.isoformat(), "stop": stop, "mult": mult,
        "pnl": pnl,
        "capital": {"per_stock": CAPITAL / nsym, "leverage": 5.0, "size_pct": 0.95,
                    "buying_power": CAPITAL / nsym * 5.0 * 0.95},
        "costs": costs, "path": path,
        "check": check(fills, ticks, pnl, costs["slippage_bps"]),
        "n_trades": sum(f["reason"] == "entry" for f in fills),
        "fills": fills, "ticks": ticks, "stops": stops,
        "warm": [(ts.value // 10**9, float(r.Open), float(r.High), float(r.Low), float(r.Close))
                 for ts, r in warm.iterrows()],
    }
