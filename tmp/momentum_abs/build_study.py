"""Dump lock-time features + post-09:50 excursion for ALL universe symbols,
per trading day, over a date range. Reuses select_momentum_abs plumbing."""
import sys, datetime as dt
sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
import numpy as np, pandas as pd
from select_momentum_abs import (LakeQuery, _scoped_db, lock_feature_frame,
                                 previous_trading_date, _lock_sql_time)
from tradex_domain.market_calendar import is_trading_day

START = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.date(2026, 9, 1)
END = dt.date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else dt.date(2026, 12, 18)
OUT = sys.argv[3] if len(sys.argv) > 3 else '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study.parquet'

def trading_days(a, b):
    d = a
    while d <= b:
        if is_trading_day(d):
            yield d.isoformat()
        d += dt.timedelta(days=1)

# cache LakeQuery per (year,month) pair used by _scoped_db
_cache = {}
def db_for(day_str):
    day = dt.datetime.strptime(day_str, '%Y-%m-%d').date()
    prev = previous_trading_date(day)
    key = tuple(sorted({(day.year, day.month), (prev.year, prev.month)}))
    if key not in _cache:
        from duck_analytics.config import AnalyticsConfig, months_between
        months = set()
        for (y, m) in key:
            months |= set(months_between(dt.date(y, m, 1), day))
        _cache[key] = LakeQuery(AnalyticsConfig(base_path='/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv',
                                                months=tuple(sorted(months))))
    return _cache[key]

rows = []
days = list(trading_days(START, END))
print(f'{len(days)} trading days')
for i, day in enumerate(days):
    db = db_for(day)
    feats = lock_feature_frame(day, db=db)
    if feats.empty:
        continue
    # post-lock excursion for all symbols that day
    aft = db.query(f"""
        SELECT symbol,
               arg_min(open, ts) FILTER (WHERE CAST(ts AS TIME) >= TIME '09:50:00') AS aft_open,
               max(high)  FILTER (WHERE CAST(ts AS TIME) >= TIME '09:50:00'
                                 AND CAST(ts AS TIME) <= TIME '15:15:00') AS aft_high,
               min(low)   FILTER (WHERE CAST(ts AS TIME) >= TIME '09:50:00'
                                  AND CAST(ts AS TIME) <= TIME '15:15:00') AS aft_low,
               max(high)  FILTER (WHERE CAST(ts AS TIME) <= TIME '15:15:00') AS day_high,
               min(low)   FILTER (WHERE CAST(ts AS TIME) <= TIME '15:15:00') AS day_low
        FROM ohlcv WHERE ts::DATE = CAST(? AS DATE)
        GROUP BY 1""", [day])
    for c in ('aft_open','aft_high','aft_low','day_high','day_low'):
        aft[c] = pd.to_numeric(aft[c], errors='coerce')
    df = feats.merge(aft, on='symbol', how='inner')
    df['trade_date'] = day
    rows.append(df)
    if (i+1) % 10 == 0:
        print(f'{i+1}/{len(days)} days, {sum(len(r) for r in rows)} rows')

all_df = pd.concat(rows, ignore_index=True)
# labels
ao = all_df['aft_open']
all_df['up_exc']  = (all_df['aft_high']/ao - 1)*100
all_df['dn_exc']  = (1 - all_df['aft_low']/ao)*100
all_df['max_exc'] = all_df[['up_exc','dn_exc']].max(axis=1).abs()
all_df['range_exc']= (all_df['day_high']/all_df['day_low'] - 1)*100  # full-day range pct
all_df.to_parquet(OUT, index=False)
print('saved', OUT, len(all_df), 'rows,', all_df['trade_date'].nunique(), 'days')
print(all_df['max_exc'].describe())
