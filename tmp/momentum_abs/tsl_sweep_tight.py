"""TSL parameter sweep — research only. Replays the 375 pick-trades through the
v2 worker with different trailing_stop_atr_mult, identical sizing to the
adopted backtest (capital=1e7, nsym=3, mult=5, use_tsl=1, partial=False)."""
import sys, json, subprocess, tempfile, time
sys.path.insert(0, "/tmp/candle_viewer")
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import serve

V2PY, V2ROOT, V2WORKER = serve.V2PY, serve.V2ROOT, serve.V2WORKER
GRID = [0.3, 0.5, 0.75]

d = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m_m5.json'))
trades = [(r['day'], r['symbol']) for r in d]
print(f"{len(trades)} trades x {len(GRID)} configs", flush=True)

# build bar payloads once (identical to _v2sim for historical days)
payloads = {}
t0 = time.time()
for i, (day_s, sym) in enumerate(trades):
    day = serve.date.fromisoformat(day_s) if hasattr(serve, 'date') else __import__('datetime').date.fromisoformat(day_s)
    raw, partial = serve._session_bars(sym, day, days=10)
    payloads[(day_s, sym)] = [{"t": b["time"] + 19800, "o": b["open"], "h": b["high"],
                               "l": b["low"], "c": b["close"], "v": b["volume"]} for b in raw]
    if (i + 1) % 50 == 0:
        print(f"bars {i+1}/{len(trades)} {time.time()-t0:.0f}s", flush=True)
json.dump({f"{k[0]}|{k[1]}": len(v) for k, v in payloads.items()}, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/_sweep_barcheck2.json','w'))

def run_one(args):
    (day_s, sym), mult = args
    inp = {
        "bars": payloads[(day_s, sym)], "partial": False,
        "investment": 10_000_000.0 / 3 * 5.0, "candles": 30,
        "profile": "halftrend", "max_trades_per_day": 4,
        "max_trades_on_loss_day": 3, "position_size_pct": 0.95,
        "trailing_stop_atr_mult": mult, "use_tsl": True,
        "entry_start": None, "disable_reverse_after_loss": True,
        "max_daily_loss_pct": 0.05,
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(inp, f); ip = f.name
    op = ip + ".out"
    try:
        p = subprocess.run([str(V2PY), str(V2WORKER), ip, op],
                           cwd=str(V2ROOT), capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            return {"day": day_s, "symbol": sym, "mult": mult, "error": p.stderr[-200:]}
        o = json.loads(Path(op).read_text())
        return {"day": day_s, "symbol": sym, "mult": mult,
                "pnl": o.get("pnl"), "n_trades": o.get("n_trades")}
    except Exception as e:
        return {"day": day_s, "symbol": sym, "mult": mult, "error": str(e)}
    finally:
        for x in (ip, op):
            try: Path(x).unlink()
            except OSError: pass

jobs = [((day, sym), m) for (day, sym) in trades for m in GRID]
res = []
t0 = time.time()
with ThreadPoolExecutor(8) as ex:
    for i, r in enumerate(ex.map(run_one, jobs)):
        res.append(r)
        if (i + 1) % 200 == 0:
            print(f"{i+1}/{len(jobs)} {time.time()-t0:.0f}s", flush=True)
            json.dump(res, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/tsl_sweep_tight.json', 'w'))
json.dump(res, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/tsl_sweep_tight.json', 'w'))
print('done', time.time() - t0, flush=True)
