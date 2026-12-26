"""Breakout Radar study v2 — separate experiment, does NOT touch the app.

Two questions:
  A) At the 09:50 lock, does box/breakout state (on 1m bars, 20-candle box)
     predict post-lock excursion?  -> stock SELECTION signal
  B) Calibration: how far do NSE breakouts actually go, trap rate,
     and do box width / breakout volume / close-beyond-edge predict winners?
     -> validates or kills the '1-in-2 / 1-in-5' lines on our market
"""
import sys, datetime as dt
sys.path.insert(0, '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs')
import numpy as np
import pandas as pd
from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig, months_between

LAKE = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv'
STUDY = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/study_6m.parquet'
OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/breakout_bars.parquet'
EVT_OUT = '/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/breakout_events.parquet'

BOX_N = 20          # candles sideways to confirm (1m for lock-state, 5m for events)
ZONE_BARS = 20      # bars measured after breakout
BOX_PCT = 0.010     # tightness: window range <= 1.0% of price
LOCK_MIN = 9 * 60 + 50
MORNING_END = "10:30:00"


def trading_months(a, b):
    months = set()
    d = a.replace(day=1)
    while d <= b:
        months |= set(months_between(d, d))
        m = d.month + 1
        d = dt.date(d.year + (m - 1) // 12, (m - 1) % 12 + 1, 1)
    return tuple(sorted(months))


def pull_bars(symbols, d0, d1, bucket_min, t_end=None):
    cat = DuckDBCatalog(AnalyticsConfig(
        base_path=LAKE, symbols=tuple(symbols),
        months=trading_months(d0, d1)))
    try:
        in_list = ",".join(f"'{s}'" for s in symbols)
        tfilter = f"AND CAST(ts AS TIME) <= TIME '{t_end}'" if t_end else ""
        rows = cat.connection.execute(f"""
            SELECT symbol, ts::DATE AS d,
                   time_bucket(INTERVAL '{bucket_min} minutes', ts) AS bucket,
                   arg_min(open, ts) AS o, max(high) AS h,
                   min(low) AS l, arg_max(close, ts) AS c,
                   sum(volume) AS v
            FROM ohlcv
            WHERE symbol IN ({in_list})
              AND ts::DATE BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
              {tfilter}
            GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
        """, [d0.isoformat(), d1.isoformat()]).fetchall()
    finally:
        cat.close()
    df = pd.DataFrame(rows, columns=["symbol", "d", "bucket", "o", "h", "l", "c", "v"])
    df["tmin"] = (df["bucket"].dt.hour * 60 + df["bucket"].dt.minute)
    return df


class BoxTracker:
    """Sequential box state machine; emits lock-state + breakout events."""

    def __init__(self, box_n, zone_bars, box_pct):
        self.N, self.Z, self.PCT = box_n, zone_bars, box_pct

    def run(self, g, lock_min=None, collect_events=False):
        g = g.sort_values("bucket")
        n = len(g)
        if n < self.N + 2:
            return {}, []
        h = g["h"].to_numpy(); l = g["l"].to_numpy(); c = g["c"].to_numpy()
        v = g["v"].to_numpy(); tmin = g["tmin"].to_numpy()

        box_hi = box_lo = mid = np.nan
        confirmed_i = -1
        status = "none"
        broke_i = -1; dirn = 0; mfe = 0.0; trap_i = -1
        vol_brk = edge_dist = np.nan
        lock_state = {}
        events = []
        cur = None  # open breakout event dict

        def snap(i):
            return dict(
                status=status, dirn=dirn,
                age=i - confirmed_i if confirmed_i >= 0 else -1,
                width=(box_hi - box_lo) / c[i] * 100
                if status != "none" and c[i] else np.nan,
                since_brk=(i - broke_i) if broke_i >= 0 else -1,
                mfe_so_far=mfe, trapped=(trap_i >= 0 and trap_i <= i),
                vol_brk=vol_brk, edge_dist=edge_dist)

        def close_event(reason, i):
            nonlocal cur
            if cur is not None:
                cur["mfe"] = round(mfe, 4)
                cur["trapped"] = bool(trap_i >= 0)
                cur["bars_to_trap"] = (trap_i - broke_i) if trap_i >= 0 else -1
                cur["end_reason"] = reason
                cur["end_i"] = i
                events.append(cur)
                cur = None

        lock_idx = int(np.searchsorted(tmin, lock_min)) if lock_min else -1

        for i in range(n):
            # zone expiry
            if (confirmed_i >= 0 and status in ("up", "down")
                    and i - confirmed_i > self.Z):
                close_event("expired", i)
                status = "expired"
            # arm a fresh box when flat
            if i >= self.N - 1 and status in ("none", "expired", "trapped"):
                w_h = h[i - self.N + 1:i + 1].max()
                w_l = l[i - self.N + 1:i + 1].min()
                w_c = c[i]
                rng_pct = (w_h - w_l) / w_c if w_c else np.inf
                if rng_pct <= self.PCT and w_l <= c[i] <= w_h:
                    box_hi, box_lo = w_h, w_l
                    mid = (w_h + w_l) / 2
                    confirmed_i = i
                    status = "inside"
                    broke_i = -1; dirn = 0; mfe = 0.0; trap_i = -1
                    vol_brk = edge_dist = np.nan
            if status == "inside" and not np.isnan(box_hi):
                if c[i] > box_hi:
                    status, dirn, broke_i = "up", 1, i
                    edge_dist = (c[i] / box_hi - 1) * 100
                    medv = np.median(v[max(0, i - 20):i]) if i else v[i]
                    vol_brk = v[i] / medv if medv else np.nan
                    if collect_events:
                        cur = dict(dirn=dirn, box_w=(box_hi - box_lo) / box_hi * 100,
                                   confirmed_i=confirmed_i, broke_i=broke_i,
                                   tmin=int(tmin[i]), vol_brk=vol_brk,
                                   edge_dist=edge_dist)
                elif c[i] < box_lo:
                    status, dirn, broke_i = "down", -1, i
                    edge_dist = (1 - c[i] / box_lo) * 100
                    medv = np.median(v[max(0, i - 20):i]) if i else v[i]
                    vol_brk = v[i] / medv if medv else np.nan
                    if collect_events:
                        cur = dict(dirn=dirn, box_w=(box_hi - box_lo) / box_lo * 100,
                                   confirmed_i=confirmed_i, broke_i=broke_i,
                                   tmin=int(tmin[i]), vol_brk=vol_brk,
                                   edge_dist=edge_dist)
            elif status in ("up", "down") and broke_i >= 0:
                fav = ((h[i] - box_hi) / box_hi * 100 if dirn > 0
                       else (box_lo - l[i]) / box_lo * 100)
                mfe = max(mfe, fav)
                if trap_i < 0 and ((dirn > 0 and c[i] < mid)
                                   or (dirn < 0 and c[i] > mid)):
                    trap_i = i
                    status = "trapped"
                    close_event("trapped", i)
            if i == lock_idx and not lock_state:
                lock_state = snap(i)
        close_event("eod", n - 1)
        if not lock_state:
            lock_state = snap(n - 1)
        lock_state["final_status"] = status
        return lock_state, events


def main():
    study = pd.read_parquet(STUDY)
    study["trade_date"] = pd.to_datetime(study["trade_date"])
    d0, d1 = study["trade_date"].min().date(), study["trade_date"].max().date()
    symbols = sorted(study["symbol"].unique())
    print(f"{len(symbols)} symbols, {d0}..{d1}")

    # ---- A: 1m morning bars -> lock state ----
    m1 = pull_bars(symbols, d0, d1, 1, t_end=MORNING_END)
    print(f"{len(m1)} 1m morning bars")
    m1["d"] = pd.to_datetime(m1["d"])
    trk = BoxTracker(BOX_N, ZONE_BARS, BOX_PCT)
    rows = []
    for (sym, d), g in m1.groupby(["symbol", "d"], sort=False):
        st, _ = trk.run(g, lock_min=LOCK_MIN)
        if st:
            st["symbol"] = sym; st["trade_date"] = d
            rows.append(st)
    bx = pd.DataFrame(rows)
    out = study.merge(bx, on=["symbol", "trade_date"], how="left")
    out.to_parquet(OUT, index=False)
    print(f"saved {OUT}: coverage {out['status'].notna().mean():.1%}")

    # ---- B: 5m all-day -> breakout events + calibration ----
    m5 = pull_bars(symbols, d0, d1, 5)
    print(f"{len(m5)} 5m bars")
    m5["d"] = pd.to_datetime(m5["d"])
    trk5 = BoxTracker(BOX_N, ZONE_BARS, BOX_PCT)
    ev_rows = []
    for (sym, d), g in m5.groupby(["symbol", "d"], sort=False):
        _, evs = trk5.run(g, collect_events=True)
        for e in evs:
            e["symbol"] = sym; e["trade_date"] = d
            ev_rows.append(e)
    ev = pd.DataFrame(ev_rows)
    if len(ev):
        ev.to_parquet(EVT_OUT, index=False)
        print(f"saved {EVT_OUT}: {len(ev)} breakout events, "
              f"trap_rate={ev['trapped'].mean():.1%}")

    # ---------- report ----------
    out["state"] = out["status"].fillna("none")
    pd.set_option("display.width", 160)
    print("\n=== A) box state at 09:50 lock vs post-lock excursion ===")
    print(out.groupby("state").agg(
        n=("max_exc", "size"), up_exc=("up_exc", "mean"),
        dn_exc=("dn_exc", "mean"), max_exc=("max_exc", "mean"),
        p75=("max_exc", lambda s: s.quantile(0.75))).round(3))

    print("\n=== breakout direction at lock ===")
    bd = out[out["state"].isin(["up", "down"])].copy()
    bd["dir_up"] = bd["state"] == "up"
    print(bd.groupby("dir_up").agg(
        n=("max_exc", "size"), up_exc=("up_exc", "mean"),
        dn_exc=("dn_exc", "mean"), max_exc=("max_exc", "mean")).round(3))

    if len(ev):
        print("\n=== B) calibration on all 5m breakouts (NSE, 6m) ===")
        print(f"events={len(ev)}  median MFE={ev['mfe'].median():.2f}%  "
              f"p80={ev['mfe'].quantile(0.8):.2f}%  trap={ev['trapped'].mean():.1%}")
        print("\n-- MFE by direction")
        print(ev.groupby("dirn").agg(n=("mfe", "size"), mfe_med=("mfe", "median"),
                                     mfe_p80=("mfe", lambda s: s.quantile(0.8)),
                                     trap=("trapped", "mean")).round(3))
        print("\n-- does box width predict outcome? (terciles)")
        ev["wq"] = pd.qcut(ev["box_w"].rank(method="first"), 3, labels=["tight", "mid", "wide"])
        print(ev.groupby("wq", observed=True).agg(
            n=("mfe", "size"), mfe=("mfe", "median"), trap=("trapped", "mean")).round(3))
        print("\n-- breakout volume ratio")
        ev["vq"] = pd.qcut(ev["vol_brk"].rank(method="first"), 3, labels=["low", "mid", "high"])
        print(ev.groupby("vq", observed=True).agg(
            n=("mfe", "size"), mfe=("mfe", "median"), trap=("trapped", "mean")).round(3))
        print("\n-- close distance beyond edge")
        ev["eq"] = pd.qcut(ev["edge_dist"].rank(method="first"), 3, labels=["near", "mid", "far"])
        print(ev.groupby("eq", observed=True).agg(
            n=("mfe", "size"), mfe=("mfe", "median"), trap=("trapped", "mean")).round(3))

    print("\n=== does lock-state add anything on the actual scanner picks? ===")
    # top-3 abs_morn_x_or picks per day ~= high rvol_morn; proxy: rvol_morn top decile
    picks = out[out["rvol_morn"] >= out["rvol_morn"].quantile(0.9)].copy()
    picks["state"] = picks["status"].fillna("none")
    print(picks.groupby("state").agg(
        n=("max_exc", "size"), max_exc=("max_exc", "mean"),
        up_exc=("up_exc", "mean"), dn_exc=("dn_exc", "mean")).round(3))


if __name__ == "__main__":
    main()
