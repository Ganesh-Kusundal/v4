"""New 11:00 picks at nsym=6 sizing — realistic capital split if morning
and midday positions coexist on the same book."""
import json, urllib.request, time
from concurrent.futures import ThreadPoolExecutor

ROWS = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_rescan.json'))
BT = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_bt.json'))
base = set()
for d in ROWS:
    for r in d['09:45']:
        base.add((d['day'], r['symbol']))
picks = [dict(day=d['day'], symbol=r['symbol'])
         for d in ROWS for r in d['11:00']
         if (d['day'], r['symbol']) not in base]
print(f"{len(picks)} new 11:00 picks @ nsym=6", flush=True)

def get(url):
    for _ in range(3):
        try:
            return json.load(urllib.request.urlopen(url, timeout=300))
        except Exception:
            time.sleep(2)
    return {'error': 'fetch failed'}

def work(p):
    v2 = get(f"http://127.0.0.1:8765/api/v2sim?symbol={p['symbol']}&date={p['day']}"
             f"&capital=10000000&nsym=6&mult=5&use_tsl=1&entry_start=11:05")
    return dict(p, v2=v2)

rows = []
with ThreadPoolExecutor(8) as ex:
    for r in ex.map(work, picks):
        rows.append(r)
json.dump(rows, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_bt_n6.json', 'w'), default=str)
pnls = [r['v2'].get('pnl') or 0 for r in rows]
print(f"total {sum(pnls):,.0f}  mean {sum(pnls)/len(pnls):,.0f}", flush=True)
