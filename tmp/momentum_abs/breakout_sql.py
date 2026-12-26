"""Breakout-as-entry study — all symbols, all day, pure DuckDB windows.

Entry signal (SQL-computable, no python state machine):
  prior-20-bar window tight: (roll_hi-roll_lo)/close <= BOX_PCT
  breakout up:   close > roll_hi  (roll over the 20 bars BEFORE this bar)
  breakout down: close < roll_lo
  entry price = NEXT bar's open (no lookahead)

Outcomes over the next ZONE bars after the breakout bar:
  mfe  = best excursion in breakout dir from entry, %
  mae  = worst adverse excursion, %
  trap = any close back through box mid within the zone
  r2   = MFE as multiple of risk (entry -> box mid distance)

Outputs breakout_events2.parquet + console report.
"""
import sys, datetime as dt
sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
import numpy as np
import pandas as pd
from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig, months_between

LAKE = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv'
STUDY = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet'
OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/breakout_events2.parquet'

BOX_N = 20
ZONE = 20
BOX_PCT = 0.010
MIN_MIN = 9 * 60 + 30      # no entries before 09:30 (need box history)
MAX_MIN = 14 * 60 + 30     # need ~100min of zone left in session


def trading_months(a, b):
    months = set()
    d = a.replace(day=1)
    while d <= b:
        months |= set(months_between(d, d))
        m = d.month + 1
        d = dt.date(d.year + (m - 1) // 12, (m - 1) % 12 + 1, 1)
    return tuple(sorted(months))


SQL = """
WITH b AS (
    SELECT symbol, ts::DATE AS d,
           time_bucket(INTERVAL '5 minutes', ts) AS bucket,
           arg_min(open, ts) AS o, max(high) AS h,
           min(low) AS l, arg_max(close, ts) AS c,
           sum(volume) AS v
    FROM ohlcv
    WHERE ts::DATE BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
    GROUP BY 1, 2, 3
),
w AS (
    SELECT *,
        -- prior BOX_N bars (excluding current): the candidate box
        max(h) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN {N} PRECEDING AND 1 PRECEDING) AS rhi,
        min(l) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN {N} PRECEDING AND 1 PRECEDING) AS rlo,
        avg(v) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN {N} PRECEDING AND 1 PRECEDING) AS vavg,
        -- forward zone: next ZONE bars after this one
        max(h) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN 1 FOLLOWING AND {Z} FOLLOWING) AS fhi,
        min(l) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN 1 FOLLOWING AND {Z} FOLLOWING) AS flo,
        min(c) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN 1 FOLLOWING AND {Z} FOLLOWING) AS fminc,
        max(c) OVER (PARTITION BY symbol, d ORDER BY bucket
                     ROWS BETWEEN 1 FOLLOWING AND {Z} FOLLOWING) AS fmaxc,
        -- next bar open = realistic entry
        lead(o, 1) OVER (PARTITION BY symbol, d ORDER BY bucket) AS entry_px,
        -- bars remaining after this one (zone completeness)
        count(*) OVER (PARTITION BY symbol, d ORDER BY bucket
                       ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS bars_left
    FROM b
),
ev AS (
    SELECT *,
        (rhi - rlo) / NULLIF(c, 0) AS box_pct,
        (rhi + rlo) / 2.0 AS mid,
        CASE WHEN c > rhi THEN 1 WHEN c < rlo THEN -1 ELSE 0 END AS dirn,
        CASE WHEN c > rhi THEN (c - rhi) / rhi
             WHEN c < rlo THEN (rlo - c) / rlo END AS edge_dist,
        v / NULLIF(vavg, 0) AS vol_brk
    FROM w
    WHERE rhi IS NOT NULL AND c IS NOT NULL
      AND ((c > rhi) OR (c < rlo))
      AND (rhi - rlo) / NULLIF(c, 0) <= {PCT}
)
SELECT symbol, d AS trade_date, bucket, dirn, box_pct, mid,
       edge_dist, vol_brk, c AS sig_close, entry_px,
       extract(hour FROM bucket) * 60 + extract(minute FROM bucket) AS tmin,
       bars_left,
       -- outcomes from entry_px over the zone
       CASE WHEN dirn = 1 THEN (fhi - entry_px) / entry_px * 100
            WHEN dirn = -1 THEN (entry_px - flo) / entry_px * 100 END AS mfe,
       CASE WHEN dirn = 1 THEN (entry_px - flo) / entry_px * 100
            WHEN dirn = -1 THEN (fhi - entry_px) / entry_px * 100 END AS mae,
       CASE WHEN dirn = 1 THEN (fminc < mid) WHEN dirn = -1 THEN (fmaxc > mid)
            ELSE NULL END AS trapped,
       -- risk unit: entry -> box mid
       CASE WHEN dirn = 1 THEN (entry_px - mid) / entry_px
            WHEN dirn = -1 THEN (mid - entry_px) / entry_px END AS risk_pct,
       -- same-window opposite excursion (did it go the other way first?)
       CASE WHEN dirn = 1 THEN (flo - entry_px) / entry_px * 100
            WHEN dirn = -1 THEN (entry_px - fhi) / entry_px * 100 END AS opp_exc
FROM ev
WHERE entry_px IS NOT NULL AND bars_left >= {Z} + 2
  AND tmin BETWEEN {T0} AND {T1}
""".format(N=BOX_N, Z=ZONE, PCT=BOX_PCT, T0=MIN_MIN, T1=MAX_MIN)


def main():
    study = pd.read_parquet(STUDY)
    study["trade_date"] = pd.to_datetime(study["trade_date"])
    d0, d1 = study["trade_date"].min().date(), study["trade_date"].max().date()

    cat = DuckDBCatalog(AnalyticsConfig(base_path=LAKE,
                                      months=trading_months(d0, d1)))
    try:
        ev = cat.connection.execute(SQL, [d0.isoformat(), d1.isoformat()]).df()
    finally:
        cat.close()
    ev.to_parquet(OUT, index=False)
    print(f"{len(ev)} breakout-entry events -> {OUT}")

    pd.set_option("display.width", 160)
    print("\n=== headline: entry at next open after tight-range breakout ===")
    print(ev["mfe"].describe(percentiles=[.1, .25, .5, .75, .9]).round(3))
    print(f"trap rate: {ev['trapped'].mean():.1%}   "
          f"mfe>0.5%: {(ev['mfe'] > 0.5).mean():.1%}   "
          f"mfe>1%: {(ev['mfe'] > 1.0).mean():.1%}")

    print("\n=== expectancy by feature terciles ===")
    ev["win"] = ev["mfe"] > ev["mae"]          # did it travel further than it hurt
    for feat, labels in [
        ("box_pct", ["tight", "mid", "wide"]),
        ("vol_brk", ["low", "mid", "high"]),
        ("edge_dist", ["near", "mid", "far"]),
        ("tmin", ["early", "mid", "late"]),
        ("dirn", ["short", "long"]),
    ]:
        ev["q"] = pd.qcut(ev[feat].rank(method="first"), 3, labels=labels)
        t = ev.groupby("q", observed=True).agg(
            n=("mfe", "size"), mfe_med=("mfe", "median"),
            mfe_p75=("mfe", lambda s: s.quantile(0.75)),
            mae_med=("mae", "median"), trap=("trapped", "mean"),
            win=("win", "mean")).round(3)
        print(f"-- {feat}\n{t}")

    print("\n=== R-multiple view: MFE / risk(entry->mid) ===")
    ev["r"] = ev["mfe"] / (ev["risk_pct"] * 100)
    print(ev["r"].describe(percentiles=[.25, .5, .75, .9]).round(2))
    print(f"P(R>=1)={ (ev['r'] >= 1).mean():.1%}  P(R>=2)={(ev['r'] >= 2).mean():.1%}  "
          f"P(R>=3)={(ev['r'] >= 3).mean():.1%}")

    # per-day best/worst: are a few days/symbols driving it?
    print("\n=== concentration: events per day ===")
    print(ev.groupby(ev["trade_date"].dt.date).size().describe().round(1))


if __name__ == "__main__":
    main()
