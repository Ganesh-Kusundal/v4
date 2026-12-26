"""Midday re-scan backtest: v2sim top-3 picks at 11:00/13:00 locks,
entry_start = lock+5m, live sizing (capital=1e7 nsym=3 mult=5 tsl=1)."""
import json, urllib.request, time, sys
import pandas as pd
from concurrent.futures import ThreadPoolExecutor

ROWS = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_rescan.json'))
OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_bt.json'
LOCK_ENTRY = {"11:00": "11:05", "13:00": "13:05"}

picks = []
for d in ROWS:
    for lock, es in LOCK_ENTRY.items():
        for r in d[lock]:
            picks.append(dict(day=d['day'], lock=lock, entry_start=es,
                              symbol=r['symbol'], rank=r['rank']))
print(f"{len(picks)} pick-trades", flush=True)

def get(url):
    for _ in range(3):
        try:
            return json.load(urllib.request.urlopen(url, timeout=300))
        except Exception:
            time.sleep(2)
    return {'error': 'fetch failed'}

def work(p):
    v2 = get(f"http://127.0.0.1:8765/api/v2sim?symbol={p['symbol']}&date={p['day']}"
             f"&capital=10000000&nsym=3&mult=5&use_tsl=1&entry_start={p['entry_start']}")
    return dict(p, v2=v2)

t0 = time.time()
rows = []
with ThreadPoolExecutor(8) as ex:
    for i, r in enumerate(ex.map(work, picks)):
        rows.append(r)
        if (i + 1) % 50 == 0:
            print(f"{i+1}/{len(picks)} {time.time()-t0:.0f}s", flush=True)
            json.dump(rows, open(OUT, 'w'), default=str)
json.dump(rows, open(OUT, 'w'), default=str)
print('done', time.time() - t0, flush=True)
