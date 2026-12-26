"""Midday re-scan backtest: does re-ranking at 11:00 / 13:00 find movers
the 09:45 lock missed? Selection quality via post-lock excursion labels.

For each trading day and each lock in LOCKS:
  feats = lock_feature_frame(day, locked_time=lock)   # 09:15 -> lock window
  top3  = abs_morn_x_or rank
  excursion = (high/low after lock+5m -> 15:15) vs first open after lock
"""
import sys, datetime as dt, json
sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
import numpy as np, pandas as pd
from select_momentum_abs import (LakeQuery, _rank_picks, RULE_ABS_MORN_X_OR,
                                 lock_feature_frame, previous_trading_date)
from tradex_domain.market_calendar import is_trading_day
from duck_analytics.config import AnalyticsConfig, months_between

LAKE = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv'
STUDY = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet'
OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/midday_rescan.json'
LOCKS = ["09:45", "11:00", "13:00"]
EXC_END = "15:15:00"

study = pd.read_parquet(STUDY)
days = sorted(study['trade_date'].unique())
print(f"{len(days)} days x {len(LOCKS)} locks", flush=True)

_cache = {}
def db_for(day_str):
    day = dt.datetime.strptime(day_str, '%Y-%m-%d').date()
    prev = previous_trading_date(day)
    key = tuple(sorted({(day.year, day.month), (prev.year, prev.month)}))
    if key not in _cache:
        months = set()
        for (y, m) in key:
            months |= set(months_between(dt.date(y, m, 1), day))
        _cache[key] = LakeQuery(AnalyticsConfig(base_path=LAKE,
                                                months=tuple(sorted(months))))
    return _cache[key]

def post_lock_exc(db, day_str, lock_hhmm, syms):
    """up/dn excursion % for symbols, window = lock+5m -> 15:15."""
    lt = f"{lock_hhmm}:00"
    aft_open_t = (dt.datetime.strptime(lt, "%H:%M:%S")
                  + dt.timedelta(minutes=5)).strftime("%H:%M:%S")
    in_list = ",".join(f"'{s}'" for s in syms)
    df = db.query(f"""
        SELECT symbol,
               arg_min(open, ts) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}') AS aft_open,
               max(high) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}'
                                 AND CAST(ts AS TIME) <= TIME '{EXC_END}') AS aft_high,
               min(low) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}'
                                AND CAST(ts AS TIME) <= TIME '{EXC_END}') AS aft_low
        FROM ohlcv
        WHERE ts::DATE = CAST(? AS DATE) AND symbol IN ({in_list})
        GROUP BY 1""", [day_str])
    for c in ("aft_open", "aft_high", "aft_low"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["up_exc"] = (df["aft_high"] / df["aft_open"] - 1) * 100
    df["dn_exc"] = (1 - df["aft_low"] / df["aft_open"]) * 100
    df["max_exc"] = df[["up_exc", "dn_exc"]].max(axis=1)
    return df.set_index("symbol")[["up_exc", "dn_exc", "max_exc"]]

rows = []
for i, day in enumerate(days):
    day_str = str(day)[:10]
    db = db_for(day_str)
    dayrec = {"day": day_str}
    for lock in LOCKS:
        feats = lock_feature_frame(day_str, locked_time=lock, db=db)
        top = _rank_picks(feats, RULE_ABS_MORN_X_OR, 3)
        syms = top["symbol"].tolist()
        exc = post_lock_exc(db, day_str, lock, syms) if syms else pd.DataFrame()
        recs = []
        for j, (_, r) in enumerate(top.iterrows()):
            e = exc.loc[r["symbol"]] if r["symbol"] in exc.index else None
            recs.append({
                "rank": j + 1, "symbol": r["symbol"],
                "morning_ret": float(r.get("morning_ret", np.nan)),
                "or_width": float(r.get("or_width", np.nan)),
                "rvol_morn": float(r.get("rvol_morn", np.nan)),
                "up_exc": float(e["up_exc"]) if e is not None else None,
                "dn_exc": float(e["dn_exc"]) if e is not None else None,
                "max_exc": float(e["max_exc"]) if e is not None else None,
            })
        dayrec[lock] = recs
    rows.append(dayrec)
    if (i + 1) % 10 == 0:
        print(f"{i+1}/{len(days)} days", flush=True)
        json.dump(rows, open(OUT, 'w'), default=str)
json.dump(rows, open(OUT, 'w'), default=str)
print("saved", OUT, flush=True)
