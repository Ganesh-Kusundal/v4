"""v2sim the BB-breakout midday picks (top-3/day by dist_pct), mult=0.3,
nsym=6 sizing, entry_start = breakout bar close +1m."""
import sys, json, subprocess, tempfile, time, os
sys.path.insert(0, "/tmp/candle_viewer")
from pathlib import Path
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import serve

V2PY, V2ROOT, V2WORKER = serve.V2PY, serve.V2ROOT, serve.V2WORKER
OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/bt_bb_midday_2024.jsonl'
MULT = 0.3

ev = pd.read_parquet('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_bb_events_2024.parquet')
ev['day'] = pd.to_datetime(ev.day).dt.strftime('%Y-%m-%d')
top = ev.sort_values('dist_pct', ascending=False).groupby('day').head(3).copy()
# entry_start = event bucket start + 5m (bar close) -> next minute
es = (pd.to_datetime(top['t']) + pd.Timedelta(minutes=5)).dt.strftime('%H:%M')
jobs = [{'day': r.day, 'symbol': r.symbol, 'lock': 'BB',
         'entry_start': e, 'dist': float(r.dist_pct)}
        for (_, r), e in zip(top.iterrows(), es)]
print(f'{len(jobs)} jobs', flush=True)

done = set()
if os.path.exists(OUT):
    for line in open(OUT):
        try:
            j = json.loads(line); done.add((j['day'], j['symbol']))
        except Exception: pass
jobs = [j for j in jobs if (j['day'], j['symbol']) not in done]
print(f'{len(done)} done, {len(jobs)} to run', flush=True)

barcache = {}
def bars_for(day_s, sym):
    k = (day_s, sym)
    if k not in barcache:
        raw, _ = serve._session_bars(sym, date.fromisoformat(day_s), days=10)
        barcache[k] = [{"t": b["time"] + 19800, "o": b["open"], "h": b["high"],
                        "l": b["low"], "c": b["close"], "v": b["volume"]} for b in raw]
    return barcache[k]

def run_one(j):
    inp = {"bars": bars_for(j['day'], j['symbol']), "partial": False,
           "investment": 10_000_000/6*5, "candles": 30, "profile": "halftrend",
           "max_trades_per_day": 4, "max_trades_on_loss_day": 3,
           "position_size_pct": 0.95, "trailing_stop_atr_mult": MULT,
           "use_tsl": True, "entry_start": j['entry_start'],
           "disable_reverse_after_loss": True, "max_daily_loss_pct": 0.05}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(inp, f); ip = f.name
    op = ip + ".out"
    try:
        p = subprocess.run([str(V2PY), str(V2WORKER), ip, op], cwd=str(V2ROOT),
                           capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            return {**{k: j[k] for k in ('day','symbol','lock','entry_start','dist')},
                    'mult': MULT, 'error': p.stderr[-200:]}
        o = json.loads(Path(op).read_text())
        rec = {k: j[k] for k in ('day','symbol','lock','entry_start','dist')}
        rec.update({'mult': MULT, 'pnl': o.get('pnl'), 'n_trades': o.get('n_trades'),
                    'fills': o.get('fills'), 'open': o.get('open')})
        return rec
    except Exception as e:
        return {**{k: j[k] for k in ('day','symbol','lock','entry_start','dist')},
                'mult': MULT, 'error': str(e)}
    finally:
        for x in (ip, op):
            try: Path(x).unlink()
            except OSError: pass

t0 = time.time(); n = 0
with open(OUT, 'a') as out:
    with ThreadPoolExecutor(8) as ex:
        for r in ex.map(run_one, jobs):
            out.write(json.dumps(r) + '\n'); out.flush()
            n += 1
            if n % 50 == 0:
                print(f'{n}/{len(jobs)} {time.time()-t0:.0f}s', flush=True)
print('done', n, time.time()-t0, flush=True)
