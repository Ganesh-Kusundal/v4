"""Ongoing parity audit: run ParityEngine vs v2sim_worker on real symbol-days.

Usage (v2 venv):
  /Users/apple/Downloads/v2/.venv/bin/python tools/parity_check.py SYM DAY [SYM DAY ...]
  /Users/apple/Downloads/v2/.venv/bin/python tools/parity_check.py --file picks.jsonl

picks.jsonl rows: {"symbol": "X", "day": "2026-06-23", "entry_start": "11:05"|null}
Prints per-case PASS/FAIL on exact fill equality + pnl delta.
"""
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, "/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/parity_lab/tests")

from conftest import load_1m
from marketdata.resample import resample_ohlcv
from parity.drivers import replay_fills
from parity.engine import ParityEngine
from test_parity import run_worker, _key, engine_fills


def check(sym, day_s, entry_start=None, mult=0.3, nsym=3):
    day = date.fromisoformat(day_s)
    m1 = load_1m(sym, day)
    if m1.empty:
        return (sym, day_s, "SKIP", "no bars")
    b5 = resample_ohlcv(m1, "5min")
    w = run_worker(m1, day, entry_start=entry_start, mult=mult, nsym=nsym)
    eng = ParityEngine(investment=10_000_000.0 / nsym * 5.0, candles=30,
                       profile_name="halftrend", use_tsl=True,
                       entry_start=entry_start, max_trades_per_day=4,
                       max_trades_on_loss_day=3, position_size_pct=0.95,
                       trailing_stop_atr_mult=mult,
                       disable_reverse_after_loss=True,
                       max_daily_loss_pct=0.05,
                       trade_day=day, precompute_indicators=True,
                       indicator_template=b5)
    e = replay_fills(eng, m1, b5, eod=True)
    wk = [_key(f) for f in engine_fills(w)]
    ek = [_key(f) for f in engine_fills(e)]
    ok = wk == ek and abs(e["pnl"] - w["pnl"]) < 0.01
    return (sym, day_s, "PASS" if ok else "FAIL",
            f"fills w={len(wk)} e={len(ek)} pnl w={w['pnl']:.2f} e={e['pnl']:.2f}")


def main():
    args = sys.argv[1:]
    cases = []
    if args and args[0] == "--file":
        for line in open(args[1]):
            d = json.loads(line)
            cases.append((d["symbol"], d["day"], d.get("entry_start")))
    else:
        for i in range(0, len(args), 2):
            cases.append((args[i], args[i + 1], None))
    npass = 0
    for sym, day, es in cases:
        try:
            r = check(sym, day, es)
        except Exception as exc:
            r = (sym, day, "ERROR", str(exc)[:120])
        npass += r[2] == "PASS"
        print(f"{r[2]:5} {r[0]:14} {r[1]} es={r[0] and ''}{''} {r[3]}", flush=True)
    print(f"\n{npass}/{len(cases)} parity checks passed")
    sys.exit(0 if npass == len(cases) else 1)


if __name__ == "__main__":
    main()
