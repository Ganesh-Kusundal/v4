"""Phase-1 validation (research only, no app changes):
A) slippage stress on the 375 live-sizing v2 sims
B) walk-forward stability: do the 8 scanner rules rank the same out-of-sample?
C) rank-1 vs rank-3 conviction check
"""
import json
import numpy as np
import pandas as pd

d = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m_m5.json'))

# ---------- A) slippage stress ----------
# every fill crosses the spread once: cost = qty*px*bps/1e4, subtracted from pnl
fills_by_trade = []
for r in d:
    v = r['v2']
    gross = sum(f['qty'] * f['px'] for f in v.get('fills',[]))
    fills_by_trade.append({'pnl': v.get('pnl') or 0, 'turnover': gross})
tr = pd.DataFrame(fills_by_trade)
print('=== A) SLIPPAGE STRESS (per-fill haircut, both sides) ===')
print(f"base:      total {tr.pnl.sum()/1e5:8.1f}L  mean {tr.pnl.mean():9.0f}  win% {(tr.pnl>0).mean()*100:.1f}")
for bps in (3, 5, 10, 20):
    cost = tr.turnover * bps / 1e4
    adj = tr.pnl - cost
    day_adj = adj.groupby(pd.Series([r['day'] for r in d])).sum() if False else None
    print(f"{bps:2d}bps:   total {adj.sum()/1e5:8.1f}L  mean {adj.mean():9.0f}  win% {(adj>0).mean()*100:.1f}  cost {cost.sum()/1e5:6.1f}L")

# ---------- B) walk-forward rule stability ----------
st = pd.read_parquet('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet')
st['day'] = pd.to_datetime(st['trade_date'])
st['absret'] = st['morning_ret'].abs()
st['orw'] = st['or_width']
st['rvol'] = st['rvol_morn'].replace([np.inf, -np.inf], np.nan).fillna(1.0)
st['abs_morn_x_or'] = st['absret'] * st['orw']
st['or_x_rvol'] = st['orw'] * st['rvol']
st['sqrt_or_x_abs'] = np.sqrt(st['orw'].clip(lower=0)) * st['absret']
st['or_sq_x_abs'] = st['orw'] ** 2 * st['absret']
st['top_or'] = st['orw']
st['top_abs_morn'] = st['absret']
st['top_rvol'] = st['rvol']
# wide_or_top_rvol needs per-day quantile — approximate with global 70th pct mask per day
def wide_or_score(g):
    thr = g['orw'].quantile(0.70)
    pool = g[g['orw'] >= thr] if (g['orw'] >= thr).any() else g
    return pool['rvol']
st['wide_or_top_rvol'] = np.nan
for day, g in st.groupby('day'):
    st.loc[g.index, 'wide_or_top_rvol'] = wide_or_score(g).reindex(g.index).fillna(g['rvol'])

RULES = ['abs_morn_x_or','or_x_rvol','sqrt_or_x_abs','or_sq_x_abs','top_or','top_abs_morn','top_rvol','wide_or_top_rvol']
days = sorted(st.day.unique())
half = len(days)//2
splits = {'H1(Jun-Aug)': days[:half], 'H2(Sep-Dec)': days[half:]}
print('\n=== B) WALK-FORWARD: mean max_exc of top-3 picks per rule ===')
for name, ds in splits.items():
    sub = st[st.day.isin(ds)]
    res = {}
    for rule in RULES:
        top = sub.sort_values(rule, ascending=False).groupby('day').head(3)
        res[rule] = top['max_exc'].mean()
    s = pd.Series(res).sort_values(ascending=False)
    print(f"\n{name} ({len(ds)}d):")
    print('  ' + '  '.join(f"{k}={v:.2f}" for k,v in s.items()))
    print('  best:', s.index[0], '| adopted rank:', list(s.index).index('abs_morn_x_or')+1)

# adopted rule pnl per half
df = pd.DataFrame([{'day': r['day'], 'pnl': r['v2'].get('pnl') or 0} for r in d])
df['day'] = pd.to_datetime(df['day'])
h1, h2 = set(days[:half]), set(days[half:])
for name, ds in [('H1', h1), ('H2', h2)]:
    p = df[df.day.isin(ds)].pnl
    print(f"\nadopted-strategy {name}: total {p.sum()/1e5:.1f}L  mean/day {p.sum()/len(ds)/1e5:.2f}L  win-day% {(df[df.day.isin(ds)].groupby('day').pnl.sum()>0).mean()*100:.0f}")

# ---------- C) rank conviction ----------
print('\n=== C) RANK vs OUTCOME (excursion proxy) ===')
sub = st.copy()
sub['rank'] = sub.groupby('day')['abs_morn_x_or'].rank(ascending=False, method='first')
top3 = sub[sub['rank'] <= 3]
print(top3.groupby('rank')['max_exc'].agg(['mean','median','count']).round(2))
