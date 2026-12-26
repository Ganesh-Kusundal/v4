"""Drivers: replay (batch), backtest (= replay + eod + stats), live step.

All drivers feed the same ParityEngine the same closed 5m bars in the same
order. The only differences are bar source and WHEN a bar becomes feedable:
replay/backtest feed immediately (all data known); live feeds a 5m bar only
once its T+6 1m reference bar exists on the tape — which is exactly when the
sim's assumed fill would occur.
"""
from __future__ import annotations

import pandas as pd

from parity.engine import ParityEngine


def to_fills(transactions: list[dict]) -> list[dict]:
    """v2sim_worker fill conversion — kept identical for artifact parity."""
    EPOCH = pd.Timestamp("1970-01-01")
    fills = []
    pos_side = None
    for txn in transactions:
        act = str(txn.get("Action", ""))
        al = act.lower()
        t = txn.get("Time")
        ts = int((pd.Timestamp(t) - EPOCH).total_seconds()) if t is not None else 0
        is_entry = act in ("Buy", "Short")
        if is_entry:
            side = "buy" if act == "Buy" else "sell"
            px = txn.get("Buy Price")
            pos_side = side
            reason = "entry"
        elif act in ("Sell", "Cover") or "tsl" in al or "eod" in al:
            if "cover" in al:
                side = "buy"
            elif "eod" in al:
                side = "sell" if pos_side == "buy" else "buy"
            else:
                side = "sell"
            px = txn.get("Sell Price")
            if "eod" in al:
                reason = "eod"
            elif "tsl" in al:
                reason = "trail"
            else:
                reason = "signal"
            pos_side = None
        else:
            continue
        qty = int(txn.get("Shares") or 0)
        if qty <= 0:
            continue
        fills.append({"t": ts, "px": float(px or 0), "qty": qty,
                      "reason": reason, "side": side,
                      "dpnl": float(txn.get("Profit") or 0.0),
                      "action": act})
    return fills


def feed_bar5(engine: ParityEngine, m1: pd.DataFrame, bar: pd.Series,
              next_open=None) -> None:
    """One feed step shared by every driver: set tape view, then decide."""
    engine.set_m1(m1)
    engine.on_bar5(bar, next_open=next_open)


def feed_seq(engine: ParityEngine, m1: pd.DataFrame, b5: pd.DataFrame,
             start: int, stop: int) -> None:
    """Feed b5.iloc[start:stop] with the same next_open rule as replay."""
    engine.set_m1(m1)
    n = len(b5)
    for i in range(start, stop):
        nxt = float(b5.iloc[i + 1]["Open"]) if i + 1 < n else None
        engine.on_bar5(b5.iloc[i], next_open=nxt)


def replay_fills(engine: ParityEngine, m1: pd.DataFrame, b5: pd.DataFrame,
                 *, eod: bool = True, from_bar: int = 0) -> dict:
    """Batch replay: feed 5m bars [from_bar, n-1) then optional EOD exit.

    Mirrors IntradaySession.run(): loop covers all but the last bar; the
    last bar is only used by _eod_exit.
    """
    engine.set_m1(m1)
    n = len(b5)
    for i in range(from_bar, n - 1):
        nxt = float(b5.iloc[i + 1]["Open"]) if i + 1 < n else None
        engine.on_bar5(b5.iloc[i], next_open=nxt)
    if eod:
        engine.eod_exit(b5.iloc[-1], m1)
    fills = to_fills(engine.transactions)
    first = next((f for f in fills if f["reason"] == "entry"), None)
    open_pos = None
    if engine.in_trade:
        open_pos = {"side": "buy", "qty": int(engine.quantity),
                    "entry_px": float(engine.buy_price)}
    elif engine.in_short:
        open_pos = {"side": "sell", "qty": int(engine.quantity),
                    "entry_px": float(engine.short_price)}
    return {
        "fills": fills,
        "transactions": engine.transactions,
        "pnl": float(engine.total_profit),
        "open": open_pos,
        "n_trades": sum(1 for f in fills if f["reason"] == "entry"),
        "direction": ("long" if first and first["side"] == "buy"
                      else ("short" if first else None)),
        "skipped": None if fills else "no trades",
    }


def engine_fills(result: dict) -> list[dict]:
    return result["fills"]


def backtest_stats(result: dict) -> dict:
    """Book-level stats over a replay result."""
    fills = result["fills"]
    pnls = [f["dpnl"] for f in fills if f["reason"] in ("signal", "trail", "eod")]
    return {
        "pnl": result["pnl"],
        "n_fills": len(fills),
        "n_entries": result["n_trades"],
        "closed_pnl_sum": round(sum(pnls), 2),
    }
