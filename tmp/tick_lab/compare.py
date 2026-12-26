"""Run every 09:45 case through Tick Lab at several stop widths and with the stop off.

    python compare.py                 # resumes: finished (case, config) rows are skipped
    python compare.py --summary       # print the table from what is on disk
    python compare.py --slippage 5    # same, with 5 bps against you on every fill

Rows go to .cache/compare.jsonl, one per (day, symbol, config).
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE.parent / "parity_lab" / "data" / "cases.jsonl"
OUT = HERE / ".cache" / "compare.jsonl"
CONFIGS = [("tick", 0.3), ("tick", 0.5), ("tick", 1.0), ("tick", 1.5), ("tick", 2.0), ("tick", 3.0), ("tick", 4.0),
           ("bar", 0.3), ("bar", 1.0), ("bar", 2.0), ("bar", 3.0), ("none", 0.3)]


def name(stop, mult):
    return "no stop" if stop == "none" else f"{mult} x ATR" + (" v2" if stop == "bar" else "")


def run(case):
    import sim
    from parity.lake import load_1m
    day, symbol, todo, slip = case
    rows = []
    try:
        m1 = load_1m(symbol, date.fromisoformat(day))
        for stop, mult in todo:
            r = sim.simulate(symbol, date.fromisoformat(day), stop=stop, mult=mult, m1=m1,
                             costs={"slippage_bps": slip})
            exits = [f for f in r["fills"] if f["reason"] != "entry"]
            rows.append({"day": day, "symbol": symbol, "config": name(stop, mult), "slip": slip,
                         "pnl": r["pnl"], "trades": len(exits),
                         "stopped": sum(f["reason"] == "trail" for f in exits),
                         "wins": sum(f["dpnl"] > 0 for f in exits),
                         "check_ok": not r["check"]["mismatches"] and abs(r["check"]["pnl_gap"]) < 1})
    except Exception as e:  # one bad stock-day must not sink the batch; it is reported
        rows.append({"day": day, "symbol": symbol, "error": repr(e)})
    return rows


def load():
    return [json.loads(l) for l in OUT.open()] if OUT.exists() else []


def summary(slip=0.0):
    # the results files still hold rows from the removed entry filters; only plain HalfTrend rows count
    rows = [r for r in load() if r.get("slip", 0.0) == slip and r.get("entry", "any") == "any"]
    print(f"slippage {slip} bps per fill")
    errs = [r for r in rows if "error" in r]
    by = defaultdict(list)
    for r in rows:
        if "error" not in r:
            by[r["config"]].append(r)
    print(f"{'config':<13} {'cases':>5} {'total P&L':>13} {'case win%':>9} {'day win%':>8} "
          f"{'max DD':>12} {'trades':>6} {'trade win%':>10} {'stopped%':>8} {'check':>5}")
    for stop, mult in CONFIGS:
        rs = by.get(name(stop, mult), [])
        if not rs:
            continue
        days = defaultdict(float)
        for r in rs:
            days[r["day"]] += r["pnl"]
        eq = peak = dd = 0.0
        for d in sorted(days):
            eq += days[d]
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        t = sum(r["trades"] for r in rs) or 1
        print(f"{name(stop, mult):<13} {len(rs):>5} {sum(r['pnl'] for r in rs):>13,.0f} "
              f"{100 * sum(r['pnl'] > 0 for r in rs) / len(rs):>8.0f}% "
              f"{100 * sum(v > 0 for v in days.values()) / len(days):>7.0f}% {dd:>12,.0f} "
              f"{t:>6} {100 * sum(r['wins'] for r in rs) / t:>9.0f}% "
              f"{100 * sum(r['stopped'] for r in rs) / t:>7.0f}% "
              f"{sum(r['check_ok'] for r in rs):>5}")
    if errs:
        print(f"{len(errs)} errors, e.g. {errs[0]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--slippage", type=float, default=0.0, help="bps per fill")
    ap.add_argument("--cases", help="another case list (jsonl with day, symbol, lock); needs --out")
    ap.add_argument("--out", help="results file for --cases, kept apart from the main one")
    a = ap.parse_args()
    if bool(a.cases) != bool(a.out):
        ap.error("--cases and --out go together")
    if a.cases:
        global CASES, OUT
        CASES, OUT = Path(a.cases), Path(a.out)
    configs = CONFIGS if not a.cases else [("bar", 2.0), ("tick", 4.0), ("none", 0.3)]
    if not a.summary:
        done = {(r["day"], r["symbol"], r.get("config")) for r in load()
                if r.get("slip", 0.0) == a.slippage and r.get("entry", "any") == "any"}
        cases = [json.loads(l) for l in CASES.open()]
        cases = [c for c in cases if c["lock"] == "09:45"][: a.limit]
        work = []
        for c in cases:
            todo = [cf for cf in configs if (c["day"], c["symbol"], name(*cf)) not in done]
            if todo:
                work.append((c["day"], c["symbol"], todo, a.slippage))
        OUT.parent.mkdir(exist_ok=True)
        with Pool(a.workers) as pool, OUT.open("a") as f:
            for k, rows in enumerate(pool.imap_unordered(run, work), 1):
                for r in rows:
                    f.write(json.dumps(r) + "\n")
                f.flush()
                if k % 20 == 0:
                    print(f"{k}/{len(work)} cases", flush=True)
    summary(a.slippage)


if __name__ == "__main__":
    main()
