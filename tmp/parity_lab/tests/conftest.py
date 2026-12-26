"""Fixtures: real lake 1m bars for symbol-days, shaped exactly like the
v2sim_worker input (naive-IST-wall index, OHLCV columns)."""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

V2 = Path("/Users/apple/Downloads/v2")
sys.path.insert(0, str(V2 / "src"))
sys.path.insert(0, str(V2))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from parity.lake import load_1m as _load_1m, LAKE  # noqa: E402
CACHE = Path("/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/parity_lab/.cache")
CACHE.mkdir(exist_ok=True)

# (symbol, day, entry_start) cases drawn from bt_tsl03.jsonl
CASES = [
    ("PPLPHARMA", date(2026, 6, 23), None),
    ("COHANCE", date(2026, 6, 23), None),
    ("SJVN", date(2026, 12, 22), None),
    ("CGCL", date(2026, 12, 22), None),
    ("HFCL", date(2026, 10, 16), None),
    ("NIACL", date(2026, 6, 23), "11:05"),
]


def _parquet_files(symbol, day):
    start = day - timedelta(days=45)
    out = []
    cur = start.replace(day=1)
    while cur <= day:
        out += sorted((LAKE / ("symbol=" + symbol)).glob(
            "year=%d/month=%02d/data.parquet" % (cur.year, cur.month)))
        cur = (cur.replace(day=28) + timedelta(days=8)).replace(day=1)
    return out


def load_1m(symbol, day, days=10):
    """1m OHLCV for the `days` trading sessions ending at `day`.

    Naive-IST-wall DatetimeIndex + Open/High/Low/Close/Volume — identical
    to what v2sim_worker builds from serve._session_bars.
    """
    try:
        return _load_1m(symbol, day, days)
    except FileNotFoundError:
        pytest.skip("no lake data for " + symbol)


@pytest.fixture(scope="session")
def cases():
    return CASES


@pytest.fixture(scope="session")
def day_bars():
    from marketdata.resample import resample_ohlcv
    out = {}
    for sym, day, _es in CASES:
        m1 = load_1m(sym, day)
        if m1.empty:
            continue
        b5 = resample_ohlcv(m1, "5min")
        out[(sym, day)] = (m1, b5)
    return out
