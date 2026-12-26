"""3-month backtest of the live UI pipeline:
scan(abs_morn_x_or, top-3) -> v2 engine (default) + our sim, per trading day.
"""
import json, urllib.request, time, sys
import pandas as pd, numpy as np
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
from select_momentum_abs import _rank_picks, RULE_ABS_MORN_X_OR

df = pd.read_parquet('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study.parquet')
picks = []
for day, g in df.groupby('trade_date'):
    for _, r in _rank_picks(g, RULE_ABS_MORN_X_OR, 3).iterrows():
        picks.append(dict(day=day, symbol=r['symbol'],
                          morn_dir='long' if r['morning_ret'] >= 0 else 'short'))
print(f'{len(picks)} pick-trades over {df.trade_date.nunique()} days', flush=True)

def get(url):
    for _ in range(3):
        try:
            return json.load(urllib.request.urlopen(url, timeout=300))
        except Exception:
            time.sleep(2)
    return {'error': 'fetch failed'}

def work(p):
    v2 = get(f"http://127.0.0.1:8765/api/v2sim?symbol={p['symbol']}&date={p['day']}&capital=1000000&nsym=3&mult=1")
    our = get(f"http://127.0.0.1:8765/api/sim?symbol={p['symbol']}&date={p['day']}&dir={p['morn_dir']}")
    return dict(p, v2=v2, our=our)

t0 = time.time()
rows = []
with ThreadPoolExecutor(8) as ex:
    for i, r in enumerate(ex.map(work, picks)):
        rows.append(r)
        if (i+1) % 30 == 0:
            print(f'{i+1}/{len(picks)} {time.time()-t0:.0f}s', flush=True)
            json.dump(rows, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt.json','w'), default=str)
json.dump(rows, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt.json','w'), default=str)
print('done', time.time()-t0, flush=True)
