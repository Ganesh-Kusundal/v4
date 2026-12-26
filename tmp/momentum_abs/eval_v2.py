"""Head-to-head: v2 engine vs our tuned sim on the same 222 picks.
Normalizes P&L to per-₹10L-traded basis for comparison."""
import json, pickle, urllib.request, sys, time
import numpy as np
picks = pickle.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/picks.pkl','rb'))
days = sorted({p['day'] for p in picks})
TE = set(days[50:])

def get(url):
    for _ in range(3):
        try:
            return json.load(urllib.request.urlopen(url, timeout=300))
        except Exception as e:
            time.sleep(2)
    return {"error": "fetch failed"}

rows = []
t0 = time.time()
for i, p in enumerate(picks):
    if p['day'] not in TE:  # test period only (24 days, 72 picks)
        continue
    v2 = get(f"http://127.0.0.1:8765/api/v2sim?symbol={p['symbol']}&date={p['day']}&capital=10000000&nsym=3&mult=5")
    ours = get(f"http://127.0.0.1:8765/api/sim?symbol={p['symbol']}&date={p['day']}&dir={p['morn_dir']}")
    # normalize: v2 pnl on session cash (capital/3*5=1.667Cr); ours on 10L
    v2cash = v2.get('capital_base') or 1
    rows.append(dict(day=p['day'], symbol=p['symbol'],
                     v2_pnl=v2.get('pnl',0), v2_n=v2.get('n_trades',0),
                     v2_ret=(v2.get('pnl',0)/v2cash*100) if v2cash else 0,
                     our_pnl=ours.get('pnl',0) if 'pnl' in ours else 0,
                     our_ret=(ours.get('pnl',0)/1e7*100) if 'pnl' in ours else 0,
                     v2_err=v2.get('error')))
    if (i+1) % 10 == 0:
        print(f'{i+1} done {time.time()-t0:.0f}s', flush=True)
        # checkpoint
        json.dump(rows, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/eval_v2.json','w'))
json.dump(rows, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/eval_v2.json','w'))
a = np.array([r['v2_pnl'] for r in rows]); b = np.array([r['our_pnl'] for r in rows])
print(f"\nTEST PERIOD ({len(TE)} days, {len(rows)} picks)")
print(f"v2 engine : total={a.sum():>12,.0f}  mean={a.mean():>8,.0f}  pos={int((a>0).sum())}/{len(a)}")
print(f"our tuned : total={b.sum():>12,.0f}  mean={b.mean():>8,.0f}  pos={int((b>0).sum())}/{len(b)}")
# normalized to same 10L basis
v2n = np.array([r['v2_ret'] for r in rows]); ourn = np.array([r['our_ret'] for r in rows])
print(f"v2 ret%   : mean={v2n.mean():+.3f}%  total%={v2n.sum():+.1f}%")
print(f"our ret%  : mean={ourn.mean():+.3f}%  total%={ourn.sum():+.1f}%")
