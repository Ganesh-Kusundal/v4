"""Midday stock selection via Nifty BB-breakout logic — separate research.

Adaptation of the 5m BB(20,2)+body-filter breakout strategy to single-stock
selection: for each symbol-day, find the FIRST qualifying breakout in the
midday window, then measure forward excursion. Ranks candidates per day.
"""
import sys, datetime as dt
sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
import numpy as np
import pandas as pd
from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig, months_between

LAKE = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv'
STUDY = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet'  # symbols only
EVT_OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_bb_events_2025.parquet'

WIN_START, WIN_END = "11:20:00", "13:25:00"   # Nifty study's best window
BB_N, BB_K = 20, 2.0
BODY_MIN = 0.5
HORIZON_BARS = 20     # ~100min of 5m bars, capped at 15:15 anyway

def trading_months(a, b):
    months = set()
    d = a.replace(day=1)
    while d <= b:
        months |= set(months_between(d, d))
        m = d.month + 1
        d = dt.date(d.year + (m - 1) // 12, (m - 1) % 12 + 1, 1)
    return tuple(sorted(months))

st = pd.read_parquet(STUDY, columns=['symbol'])
symbols = sorted(st.symbol.unique())
_probe = DuckDBCatalog(AnalyticsConfig(base_path=LAKE, symbols=('RELIANCE',),
                    months=trading_months(dt.date(2024,12,1), dt.date(2025,12,31))))
_days = _probe.connection.execute(
    "SELECT DISTINCT ts::DATE FROM ohlcv WHERE symbol='RELIANCE' "
    "AND ts::DATE BETWEEN '2025-01-01' AND '2025-12-31' ORDER BY 1").fetchall()
_probe.close()
days = [r[0] for r in _days]
d0, d1 = days[0], days[-1]
print(f"{len(symbols)} symbols x {len(days)} days {d0}..{d1}", flush=True)

cat = DuckDBCatalog(AnalyticsConfig(base_path=LAKE, symbols=tuple(symbols),
                                    months=trading_months(d0, d1)))
try:
    in_list = ",".join(f"'{x}'" for x in symbols)
    rows = cat.connection.execute(f"""
        SELECT symbol, ts::DATE AS d,
               time_bucket(INTERVAL '5 minutes', ts) AS bucket,
               arg_min(open, ts) AS o, max(high) AS h,
               min(low) AS l, arg_max(close, ts) AS c,
               sum(volume) AS v
        FROM ohlcv
        WHERE symbol IN ({in_list})
          AND ts::DATE BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
        GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
    """, [d0.isoformat(), d1.isoformat()]).fetchall()
finally:
    cat.close()
df = pd.DataFrame(rows, columns=["symbol","d","bucket","o","h","l","c","v"])
df['d'] = pd.to_datetime(df['d']).dt.date
df['bucket'] = pd.to_datetime(df['bucket'])
print('bars', len(df), flush=True)

# restrict to study universe+days
dayset = set(days); symset = set(symbols)
df = df[df.d.isin(dayset) & df.symbol.isin(symset)]
df = df.sort_values(['symbol','d','bucket'])

# per symbol-day: BB on closes (causal rolling), session window 09:15+
events = []
for (sym, d), g in df.groupby(['symbol','d'], sort=False):
    g = g.reset_index(drop=True)
    c = g['c'].astype(float)
    sma = c.rolling(BB_N).mean()
    sd = c.rolling(BB_N).std()
    upper, lower = sma + BB_K*sd, sma - BB_K*sd
    tod = g['bucket'].dt.strftime('%H:%M:%S')
    vavg = g['v'].astype(float).rolling(BB_N).mean()
    found = 0
    for i in range(len(g)):
        if found or tod[i] < WIN_START or tod[i] > WIN_END:
            continue
        if pd.isna(upper[i]) or pd.isna(vavg[i]) or vavg[i] <= 0:
            continue
        o,h,l,cl,v = float(g.o[i]),float(g.h[i]),float(g.l[i]),float(g.c[i]),float(g.v[i])
        rng = h - l
        if rng <= 0: continue
        body = abs(cl - o)
        if body / rng < BODY_MIN: continue
        green = cl > o
        # breakout: close beyond band in candle's direction
        if green and cl > upper[i]:
            dirn = 1
        elif (not green) and cl < lower[i]:
            dirn = -1
        else:
            continue
        # forward excursion over next HORIZON_BARS bars (same day only)
        fut = g.iloc[i+1:i+1+HORIZON_BARS]
        if dirn == 1:
            mfe = (fut['h'].max() - cl) / cl * 100 if len(fut) else np.nan
            mae = (cl - fut['l'].min()) / cl * 100 if len(fut) else np.nan
        else:
            mfe = (cl - fut['l'].min()) / cl * 100 if len(fut) else np.nan
            mae = (fut['h'].max() - cl) / cl * 100 if len(fut) else np.nan
        edge = upper[i] if dirn == 1 else lower[i]
        dist = (cl - edge) / cl * 100 * dirn
        events.append({
            'symbol': sym, 'day': d, 't': g.bucket[i], 'dir': dirn,
            'dist_pct': dist, 'body_ratio': body/rng,
            'vol_ratio': v/vavg[i], 'bw_pct': (upper[i]-lower[i])/sma[i]*100,
            'mfe': mfe, 'mae': mae,
        })
        found += 1   # first qualifying breakout per symbol-day only

ev = pd.DataFrame(events)
ev.to_parquet(EVT_OUT)
print('events', len(ev), 'days with events', ev.day.nunique() if len(ev) else 0, flush=True)
if len(ev):
    print('\nevents/day:', ev.groupby('day').size().describe()[['mean','50%','max']].round(1).to_dict())
    print('dir split:', ev.dir.value_counts().to_dict())
    print('\nMFE pctiles by dir:')
    print(ev.groupby('dir').mfe.describe()[['mean','25%','50%','75%']].round(2))
    # expectancy proxy: mfe - mae
    ev['edge'] = ev.mfe - ev.mae
    print('\nedge mean/median:', round(ev.edge.mean(),3), round(ev.edge.median(),3))
    print('P(mfe>1%):', round((ev.mfe>1).mean()*100,1), 'P(mfe>2%):', round((ev.mfe>2).mean()*100,1))
