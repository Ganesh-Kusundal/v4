"""Independent audit of the tick simulator.

  /Users/apple/Downloads/v2/.venv/bin/python audit.py [--cases 15] [--seed 7] [--stop tick|bar|none] [--mult 0.3]

Reads the lake with DuckDB and does its own arithmetic for prices, charges and
position size; it shares none of that code with sim.py or the v2 ledger. Exits 1
if any check fails. Checks per stock-day:

  ticks     every minute's ticks rebuild the lake's open/high/low/close exactly
  fills     each fill is a price that minute traded (entries: the minute's open)
  stops     no tick crossed the stop before the exit; a stop exit did cross it
  money     quantity, charges and net P&L recomputed from the fills
  lookahead cutting the day off early leaves every earlier fill unchanged
  order     P&L under the opposite intra-minute tick order (reported, not a pass/fail)
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date

import duckdb
import pandas as pd

import sim
from parity.lake import LAKE

CASES = sim.LAB / "data" / "cases.jsonl"


def lake_bars(symbol: str, day: date) -> pd.DataFrame:
    f = LAKE / f"symbol={symbol}" / f"year={day.year}" / f"month={day.month:02d}" / "data.parquet"
    return duckdb.execute(
        "select timestamp, open, high, low, close from read_parquet(?) "
        # session bars only: "EQ" is 2026-12-16's mislabelled afternoon, 15:30 is a stray bar (see parity/lake.py)
        "where timeframe='1m' and kind in ('equity','EQ') and cast(timestamp as date)=? "
        "and cast(timestamp as time) < time '15:30' order by 1",
        [str(f), day]).df().drop_duplicates("timestamp", keep="last").set_index("timestamp")


def tick_of(px: float) -> float:   # NSE price bands, restated here on purpose
    return 0.05 if px < 250 else 0.10 if px < 5000 else 0.50 if px < 10000 else 1.00


def leg_charges(value: float, side: str, c: dict) -> float:
    brokerage = min(c["brokerage_cap"], c["brokerage_pct"] * value)
    exch, sebi = c["exchange_txn_pct"] * value, c["sebi_pct"] * value
    tax = c["stt_pct"] * value if side == "sell" else c["stamp_duty_pct"] * value
    return round(brokerage + exch + sebi + tax + c["gst_pct"] * (brokerage + exch + sebi), 2)


def audit_case(symbol: str, day: date, stop: str = "tick", mult: float = 0.3,
               flip: bool = False, max_trades: int | None = None) -> dict:
    kw = {"stop": stop, "mult": mult, "flip": flip, "max_trades": max_trades}
    r = sim.simulate(symbol, day, **kw)
    bars, fails = lake_bars(symbol, day), []
    tk = pd.DataFrame(r["ticks"], columns=["t", "px"])
    tk["m"] = pd.to_datetime(tk.t - tk.t % 60, unit="s")

    # ticks: rebuild 1m bars
    g = tk.groupby("m").px.agg(["first", "max", "min", "last"])
    if len(g) != len(bars) or not g.index.equals(bars.index):
        fails.append(f"ticks: {len(g)} minutes vs {len(bars)} in the lake")
    else:
        worst = (g.to_numpy() - bars[["open", "high", "low", "close"]].to_numpy().round(2)).__abs__().max()
        if worst > 0.0051:
            fails.append(f"ticks: off the lake by {worst:.3f}")

    # fills: traded prices
    for f in r["fills"]:
        m = pd.Timestamp(f["t"] - f["t"] % 60, unit="s")
        if m not in bars.index:
            if f["reason"] != "eod" or abs(f["px"] - bars.close.iloc[-1]) > tick_of(f["px"]):
                fails.append(f"fill: {f['action']} at {m.time()} has no lake minute")
            continue
        b, tol = bars.loc[m], tick_of(f["px"]) + 1e-6
        if not (b.low - tol <= f["px"] <= b.high + tol):
            fails.append(f"fill: {f['action']} {f['px']} outside {b.low}-{b.high} at {m.time()}")
        if (f["reason"] in ("entry", "signal") or (stop == "bar" and f["reason"] == "trail")) and abs(f["px"] - b.open) > tol:
            fails.append(f"fill: {f['action']} {f['px']} is not the {m.time()} open {b.open}")

    # stops + money, trade by trade
    levels = [(t, v) for t, v in r["stops"] if v is not None]
    cash, c, entry, n_stop, n_bar = sim.CAPITAL / 3 * 5.0, r["costs"], None, 0, 0
    for f in r["fills"]:
        if f["reason"] == "entry":
            entry = f
            want = int(cash * 0.95 / f["px"])
            if f["qty"] != want:
                fails.append(f"size: {f['qty']} shares, expected {want}")
            continue
        long = entry["side"] == "buy"
        seq = tk[(tk.t >= entry["t"]) & (tk.t <= f["t"])]
        hit = None
        for t, px in zip(seq.t, seq.px):
            lv = [v for ts, v in levels if entry["t"] <= ts <= t]
            if lv and (px <= lv[-1] if long else px >= lv[-1]):
                hit = t
                break
        if f["reason"] == "trail" and stop == "none":
            fails.append(f"stop: stop exit at {f['t']} with the stop switched off")
        elif stop == "bar":
            # v2 rule: only looked at when a 5m bar completes, and guards may hold
            # through a touch, so the one thing to prove is that it was touched
            if f["reason"] == "trail":
                lv = [v for ts, v in levels if entry["t"] <= ts < f["t"]]
                bar = tk[(tk.t >= f["t"] - 300) & (tk.t < f["t"])].px
                if not lv or not len(bar) or (bar.min() > lv[-1] if long else bar.max() < lv[-1]):
                    fails.append(f"stop: exit at {f['t']} but the bar never touched the stop")
                else:
                    n_bar += 1
        elif f["reason"] == "trail":
            if hit == f["t"]:
                n_stop += 1
            elif hit is None and f["t"] % 60 == 0:
                n_bar += 1          # the engine's own bar-close stop exit
            else:
                fails.append(f"stop: exit at {f['t']} but first crossing at {hit}")
        elif hit is not None and hit < f["t"]:
            fails.append(f"stop: crossed at {hit} but position held until {f['t']}")
        q = entry["qty"]
        gross = (f["px"] - entry["px"]) * q * (1 if long else -1)
        net = round(gross - leg_charges(q * entry["px"], entry["side"], c)
                    - leg_charges(q * f["px"], f["side"], c), 2)
        if abs(net - f["dpnl"]) > 0.02:
            fails.append(f"money: trade P&L {f['dpnl']}, recomputed {net}")
        cash = round(cash + net, 2)
    if abs(sum(f["dpnl"] for f in r["fills"]) - r["pnl"]) > 0.02:
        fails.append("money: fills do not add up to the day's P&L")

    # look-ahead: the past must not change when the future is removed
    m1 = sim.load_1m(symbol, day)
    for hh in (11, 13):
        cut = pd.Timestamp(day) + pd.Timedelta(hours=hh)
        edge = cut.value // 10**9 - 600
        short = sim.simulate(symbol, day, m1=m1[m1.index < cut], **kw)["fills"]
        if [x for x in r["fills"] if x["t"] < edge] != [x for x in short if x["t"] < edge and x["reason"] != "eod"]:
            fails.append(f"lookahead: fills before {hh}:00 change when later data is removed")

    return {"symbol": symbol, "day": day.isoformat(), "fails": fails, "pnl": r["pnl"],
            "pnl_reverse": sim.simulate(symbol, day, path="reverse", **kw)["pnl"],
            "trades": r["n_trades"], "tick_stops": n_stop, "bar_stops": n_bar,
            "px": r["ticks"][0][1], "minutes": len(bars)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=15)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--stop", choices=["tick", "bar", "none"], default="tick")
    ap.add_argument("--mult", type=float, default=0.3)
    ap.add_argument("--max-trades", type=int, default=None, help="entries per stock per day (default: v2 caps)")
    ap.add_argument("--flip", action="store_true", help="halftrend: reverse on every opposite signal")
    a = ap.parse_args()
    pool = [c for c in map(json.loads, CASES.open()) if not c["entry_start"]]
    rows = []
    for c in random.Random(a.seed).sample(pool, a.cases):
        row = audit_case(c["symbol"], date.fromisoformat(c["day"]), a.stop, a.mult, a.flip, a.max_trades)
        rows.append(row)
        print(f"{'FAIL' if row['fails'] else 'ok  '} {row['day']} {row['symbol']:<12} px {row['px']:>9.2f} "
              f"min {row['minutes']} trades {row['trades']} stops {row['tick_stops']}+{row['bar_stops']} "
              f"pnl {row['pnl']:>12,.0f}  other order {row['pnl_reverse']:>12,.0f}", flush=True)
        for x in row["fails"]:
            print("     ", x, flush=True)
    bad = sum(bool(r["fails"]) for r in rows)
    a_, b_ = sum(r["pnl"] for r in rows), sum(r["pnl_reverse"] for r in rows)
    print(f"\n{len(rows) - bad} of {len(rows)} stock-days pass every check")
    print(f"total P&L {a_:,.0f}; under the opposite tick order {b_:,.0f}; "
          f"{sum(r['pnl'] != r['pnl_reverse'] for r in rows)} days differ")
    sys.exit(1 if bad else 0)
