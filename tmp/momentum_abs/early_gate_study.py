"""Early continuation gate research: does 'no favorable move within N min of
entry' predict losers? Post-hoc on existing fills + lake 1m bars."""
import json, glob
import numpy as np
import pandas as pd

IST = pd.Timedelta(hours=5, minutes=30)
d = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m_m5.json'))

trades = []
for r in d:
    v = r['v2']
    fills = v.get('fills', [])
    ent = next((f for f in fills if f['reason'] == 'entry'), None)
    if not ent:
        continue
    trades.append({
        'day': r['day'], 'sym': r['symbol'], 'pnl': v.get('pnl') or 0,
        'dir': 1 if ent['side'] == 'buy' else -1,
        't': ent['t'], 'px': ent['px'], 'qty': ent['qty'],
        'n_fills': len(fills),
    })
tr = pd.DataFrame(trades)
tr['ts_ist'] = pd.to_datetime(tr['t'], unit='s') + IST
tr['month'] = tr['day'].str[:7]
print('trades with entry:', len(tr))

# load bars per symbol-month, keep only needed days
bars = {}
for (sym, mon), g in tr.groupby(['sym', 'month']):
    yr, mm = mon.split('-')
    for f in glob.glob(f'/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv/symbol={sym}/year={yr}/month={mm}/*.parquet'):
        b = pd.read_parquet(f, columns=['timestamp','open','high','low','close'])
        b = b[b['timestamp'].dt.strftime('%Y-%m-%d').isin(set(g['day']))]
        bars[(sym, mon)] = pd.concat([bars.get((sym, mon), pd.DataFrame()), b])
print('bar groups loaded:', len(bars))

WINS = [15, 30, 60]
rows = []
for t in tr.itertuples():
    b = bars.get((t.sym, t.month))
    if b is None or b.empty:
        continue
    b = b.set_index('timestamp').sort_index()
    after = b[b.index > t.ts_ist.floor('min')]
    if after.empty:
        continue
    out = {'day': t.day, 'sym': t.sym, 'pnl': t.pnl, 'dir': t.dir}
    for w in WINS:
        win = after[after.index <= t.ts_ist.floor('min') + pd.Timedelta(minutes=w)]
        if win.empty:
            out[f'mfe{w}'] = np.nan; out[f'mae{w}'] = np.nan; out[f'px{w}'] = np.nan
            continue
        fav = ((win['high'] - t.px) if t.dir == 1 else (t.px - win['low'])) / t.px * 100
        adv = ((t.px - win['low']) if t.dir == 1 else (win['high'] - t.px)) / t.px * 100
        out[f'mfe{w}'] = fav.max()
        out[f'mae{w}'] = adv.max()
        out[f'px{w}'] = win['close'].iloc[-1]
    # whole post-entry excursion for reference
    fav_all = ((after['high'] - t.px) if t.dir == 1 else (t.px - after['low'])) / t.px * 100
    out['mfe_all'] = fav_all.max()
    rows.append(out)

R = pd.DataFrame(rows)
R.to_parquet('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/early_gate.parquet')
print('joined:', len(R), 'of', len(tr))

# association: early MFE bucket vs final pnl
for w in WINS:
    R[f'b{w}'] = pd.cut(R[f'mfe{w}'], [-1, 0.1, 0.3, 0.6, 1.0, 99],
                        labels=['<0.1', '0.1-0.3', '0.3-0.6', '0.6-1.0', '>1.0'])
print('\n=== pnl by MFE within first N min (mean Rs, win%) ===')
for w in WINS:
    g = R.groupby(f'b{w}', observed=True)['pnl'].agg(['mean', 'count', lambda x: (x > 0).mean() * 100])
    g.columns = ['mean_pnl', 'n', 'win%']
    print(f'\n{w}min:'); print(g.round(0).to_string())

# gate estimate: cut if mfe30 < thr, exit at close of 30min bar
print('\n=== GATE ESTIMATE (cut at +30min close if mfe30 < thr) ===')
base = R.pnl.sum()
for thr in [0.1, 0.2, 0.3, 0.5]:
    cut = R['mfe30'] < thr
    # exit px at horizon close; pnl approx dir*(px30-px)*qty - rough cost already in pnl? use gross proxy:
    # scale: use per-rupee move. qty not stored per row? it is in tr not R — recompute via merge on idx? add qty
    pass
