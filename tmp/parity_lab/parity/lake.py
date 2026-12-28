"""Lake access for the replay desk — self-contained, no test/app imports.

Reads 1m OHLCV parquet partitions. Lake root is configurable:
    PARITY_LAKE=/path/to/ohlcv   (default v4/data/ohlcv)
"""
from __future__ import annotations

import os
from datetime import date, time, timedelta
from pathlib import Path

import pandas as pd

LAKE = Path(os.environ.get("PARITY_LAKE",
    "/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/data/ohlcv"))
CACHE = Path(__file__).resolve().parent.parent / ".cache"
CACHE.mkdir(exist_ok=True)


def _parquet_files(symbol: str, day: date, back: int = 45) -> list[Path]:
    start = day - timedelta(days=back)
    out = []
    cur = start.replace(day=1)
    while cur <= day:
        out += sorted((LAKE / ("symbol=" + symbol)).glob(
            "year=%d/month=%02d/data.parquet" % (cur.year, cur.month)))
        cur = (cur.replace(day=28) + timedelta(days=8)).replace(day=1)
    return out


def load_1m(symbol: str, day: date, days: int = 10) -> pd.DataFrame:
    """read_1m behind a pickle cache (one file per symbol-day; delete .cache/*.pkl after changing read_1m)."""
    if day >= date.today():   # the session is still filling: a saved copy would freeze it
        return read_1m(symbol, day, days)
    cache = CACHE / ("%s_%s_d%d.pkl" % (symbol, day.isoformat(), days))
    if cache.exists():
        return pd.read_pickle(cache)
    raw = read_1m(symbol, day, days)
    raw.to_pickle(cache)
    return raw


def read_1m(symbol: str, day: date, days: int = 10, back: int = 45) -> pd.DataFrame:
    """1m OHLCV for the `days` trading sessions ending at `day`, straight from the lake.

    `back`: calendar days of files looked through; raise it when `days` is more than about 30.

    Naive-IST-wall DatetimeIndex + Open/High/Low/Close/Volume, session bars only (09:15..15:29).
    """
    files = _parquet_files(symbol, day, back)
    if not files:
        raise FileNotFoundError("no lake data for %s" % symbol)
    raw = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    raw["timestamp"] = pd.to_datetime(raw["timestamp"])
    # "EQ": 2026-12-16 after 12:23 was written under the exchange's series name, not "equity"
    raw = raw[(raw["timeframe"] == "1m") & raw["kind"].isin(("equity", "EQ"))]
    ts = raw["timestamp"]
    # the session's last 1m bar is 15:29. The lake has a bar stamped 15:30 on 229 days of 2022, 2024
    # and 2026 that is not a closing print (in 2026 it is the 10:00 bar stamped 5.5 hours late)
    raw = raw[(ts.dt.date <= day) & (ts.dt.date >= day - timedelta(days=back)) & (ts.dt.time < time(15, 30))]
    raw = raw.set_index("timestamp").sort_index()
    raw = raw[~raw.index.duplicated(keep="last")]
    raw = raw.rename(columns={
        "open": "Open", "high": "High", "low": "Low",
        "close": "Close", "volume": "Volume"})
    raw = raw[["Open", "High", "Low", "Close", "Volume"]]
    dates = sorted({d for d in raw.index.date if d <= day})
    keep = set(dates[-days:])
    return raw[[d in keep for d in raw.index.date]]
