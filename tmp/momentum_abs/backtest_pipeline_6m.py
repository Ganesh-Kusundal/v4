"""6-month pipeline backtest: scan(abs_morn_x_or, top-3) -> v2 engine (TSL path).
Reads study_6m.parquet, calls /api/v2sim per pick, flat capital per day.
"""
import json, urllib.request, time, sys
import pandas as pd
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
from select_momentum_abs import _rank_picks, RULE_ABS_MORN_X_OR

STUDY = sys.argv[1] if len(sys.argv) > 1 else '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet'
OUT = sys.argv[2] if len(sys.argv) > 2 else '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m.json'
CAPITAL = sys.argv[3] if len(sys.argv) > 3 else '1000000'   # flat ₹10L/day
MULT = sys.argv[4] if len(sys.argv) > 4 else '1'
TSL = sys.argv[5] if len(sys.argv) > 5 else '1'   # 0 = disable trailing stop

df = pd.read_parquet(STUDY)
picks = []
for day, g in df.groupby('trade_date'):
    for _, r in _rank_picks(g, RULE_ABS_MORN_X_OR, 3).iterrows():
        picks.append(dict(day=str(day)[:10], symbol=r['symbol']))
print(f'{len(picks)} pick-trades over {df.trade_date.nunique()} days', flush=True)

def get(url):
    for _ in range(3):
        try:
            return json.load(urllib.request.urlopen(url, timeout=300))
        except Exception:
            time.sleep(2)
    return {'error': 'fetch failed'}

def work(p):
    v2 = get(f"http://127.0.0.1:8765/api/v2sim?symbol={p['symbol']}&date={p['day']}"
             f"&capital={CAPITAL}&nsym=3&mult={MULT}&use_tsl={TSL}")
    return dict(p, v2=v2)

t0 = time.time()
rows = []
with ThreadPoolExecutor(8) as ex:
    for i, r in enumerate(ex.map(work, picks)):
        rows.append(r)
        if (i + 1) % 25 == 0:
            print(f'{i+1}/{len(picks)} {time.time()-t0:.0f}s', flush=True)
            json.dump(rows, open(OUT, 'w'), default=str)
json.dump(rows, open(OUT, 'w'), default=str)
print('done', time.time() - t0, flush=True)
