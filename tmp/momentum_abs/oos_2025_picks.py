"""OOS 2025: regenerate scanner picks per trading day, both locks,
same merge/dedup/cap-6 rules as the app."""
import sys, json, time
sys.path.insert(0, "/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs")
import pandas as pd
import select_momentum_abs as sma
from tradex_domain.market_calendar import is_trading_day
from datetime import date, timedelta
from duck_analytics.config import AnalyticsConfig, months_between
from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.query import QueryService

# trading days in 2025 from the lake itself (RELIANCE has full coverage)
cfg = AnalyticsConfig(base_path=sma.LAKE_ROOT, months=months_between(date(2024,12,1), date(2026,1,31)))
cat = DuckDBCatalog(cfg)
rows = cat.connection.execute(
    "SELECT DISTINCT ts::DATE FROM ohlcv WHERE symbol='RELIANCE' AND ts::DATE >= '2025-01-01' AND ts::DATE <= '2025-12-31' ORDER BY 1"
).fetchall()
days = [r[0].isoformat() for r in rows]
cat.close()
print(len(days), 'trading days in 2025', flush=True)

# one catalog per month-pair, reused across days
_db_cache = {}
def db_for(day_str):
    day = date.fromisoformat(day_str)
    months = tuple(sorted(set(months_between(day.replace(day=1), day)) |
                   set(months_between(sma.previous_trading_date(day).replace(day=1), day))))
    if months not in _db_cache:
        c = AnalyticsConfig(base_path=sma.LAKE_ROOT, months=months)
        cat = DuckDBCatalog(c)
        _db_cache[months] = sma.LakeQuery.__new__(sma.LakeQuery)
        _db_cache[months]._catalog = cat
        _db_cache[months]._svc = QueryService(cat, c)
    return _db_cache[months]

out = []
t0 = time.time()
for i, day in enumerate(days):
    try:
        db = db_for(day)
        f45 = sma.lock_feature_frame(day, locked_time='09:45', db=db)
        f11 = sma.lock_feature_frame(day, locked_time='11:00', db=db)
        p45 = sma._rank_picks(f45, 'abs_morn_x_or', 3)
        p11 = sma._rank_picks(f11, 'abs_morn_x_or', 3)
        rec = {'day': day, 'morning': p45['symbol'].tolist(),
               'midday_all': p11['symbol'].tolist()}
        have = set(rec['morning'])
        rec['midday_new'] = [s for s in rec['midday_all'] if s not in have][:max(0, 6-len(rec['morning']))]
        out.append(rec)
    except Exception as e:
        print(day, 'ERR', e, flush=True)
    if (i+1) % 50 == 0:
        print(f'{i+1}/{len(days)} {time.time()-t0:.0f}s', flush=True)
        json.dump(out, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/oos_2025_picks.json','w'))
json.dump(out, open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/oos_2025_picks.json','w'))
print('done', len(out), time.time()-t0, flush=True)
