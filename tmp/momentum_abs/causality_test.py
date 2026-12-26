"""Causality check: truncate bars at 12:00 IST, fills before cutoff must be
identical to the full-day run. Any difference = lookahead."""
import sys, json, subprocess, tempfile
sys.path.insert(0, "/tmp/candle_viewer")
from pathlib import Path
from datetime import date, datetime
import serve

V2PY, V2ROOT, V2WORKER = serve.V2PY, serve.V2ROOT, serve.V2WORKER
CUTOFF_H = 12  # IST hour
MULT = 0.3

d = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m_m5.json'))
# pick 8 trades spread across the period
picks = [d[i] for i in [0, 50, 100, 150, 200, 250, 300, 350]]

def run(bars, mult):
    inp = {"bars": bars, "partial": False, "investment": 10_000_000/3*5,
           "candles": 30, "profile": "halftrend", "max_trades_per_day": 4,
           "max_trades_on_loss_day": 3, "position_size_pct": 0.95,
           "trailing_stop_atr_mult": mult, "use_tsl": True,
           "entry_start": None, "disable_reverse_after_loss": True,
           "max_daily_loss_pct": 0.05}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(inp, f); ip = f.name
    op = ip + ".out"
    subprocess.run([str(V2PY), str(V2WORKER), ip, op], cwd=str(V2ROOT),
                   capture_output=True, text=True, timeout=300)
    o = json.loads(Path(op).read_text())
    for x in (ip, op):
        try: Path(x).unlink()
        except OSError: pass
    return o

ok = bad = 0
for r in picks:
    day = date.fromisoformat(r['day']); sym = r['symbol']
    raw, _ = serve._session_bars(sym, day, days=10)
    bars = [{"t": b["time"] + 19800, "o": b["open"], "h": b["high"],
             "l": b["low"], "c": b["close"], "v": b["volume"]} for b in raw]
    # naive-IST epoch cutoff at 12:00 on trade day
    cut = int((datetime(day.year, day.month, day.day, CUTOFF_H) - datetime(1970,1,1)).total_seconds())
    trunc = [b for b in bars if b["t"] < cut]
    full = run(bars, MULT)
    part = run(trunc, MULT)
    ff = [f for f in full.get('fills', []) if f['t'] < cut and f['reason'] != 'eod']
    pf = [f for f in part.get('fills', []) if f['reason'] != 'eod']
    same = ff == pf
    ok += same; bad += (not same)
    print(f"{r['day']} {sym}: full_fills<{CUTOFF_H}={len(ff)} trunc_fills={len(pf)} identical={same}")
    if not same:
        for a, b in zip(ff, pf):
            if a != b: print('  DIFF', a, '||', b)
print(f"\n{ok} identical, {bad} diverged")
