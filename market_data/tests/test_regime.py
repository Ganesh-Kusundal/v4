"""Unit tests for Point-in-Time `MarketRegime` & Breadth Provider."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from tradex_domain.regime import VIX_HIGH, VIX_LOW, MarketRegimePoint

from tradex_market_data.regime import RegimeSeries, load_regime_series


def _trading_days(end_day: date, count: int) -> list[date]:
    days: list[date] = []
    cur = end_day
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    return days


def _write_symbol_parquet(
    lake_root: Path,
    symbol: str,
    rows: list[tuple[str, str, str, datetime, float, float, float, float, int]],
) -> None:
    """Write Hive-partitioned 1m parquet rows: (symbol, kind, timeframe, ts, o, h, l, c, v)."""
    by_month: dict[tuple[int, int], list[tuple]] = {}
    for row in rows:
        ts = row[3]
        by_month.setdefault((ts.year, ts.month), []).append(row)

    for (year, month), month_rows in sorted(by_month.items()):
        part_dir = (
            lake_root
            / "ohlcv"
            / f"symbol={symbol}"
            / f"year={year}"
            / f"month={month:02d}"
        )
        part_dir.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TABLE bars ("
                "symbol VARCHAR, kind VARCHAR, timeframe VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)"
            )
            con.executemany(
                "INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", month_rows
            )
            con.execute(
                "COPY bars TO ? (FORMAT PARQUET)",
                [str(part_dir / "data.parquet")],
            )
        finally:
            con.close()


def _seed_equity_bars(
    lake_root: Path,
    days: list[date],
    *,
    last_day_crash: bool = False,
) -> None:
    """Seed equities with both kind='equity' and kind='EQ'."""
    # AAA (equity): rising -> above SMA(20)
    # BBB (EQ): falling -> below SMA(20)
    for symbol, kind, slope in (
        ("AAA", "equity", 1.0),
        ("BBB", "EQ", -1.0),
    ):
        rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
        for idx, d in enumerate(days):
            is_last = idx == len(days) - 1
            px = 200.0 + idx * slope
            if is_last and last_day_crash:
                px = 50.0 if slope > 0 else 500.0
            for hh, mm in ((9, 15), (12, 0), (15, 29)):
                rows.append(
                    (symbol, kind, "1m", datetime.combine(d, time(hh, mm)), px, px + 1.0, px - 1.0, px, 1000)
                )
        _write_symbol_parquet(lake_root, symbol, rows)


def test_regime_series_is_strictly_causal_and_fails_closed_without_indices(tmp_path: Path) -> None:
    days = _trading_days(date(2025, 1, 10), 25)
    _seed_equity_bars(tmp_path, days)

    # Lake with equities only (no NIFTY / INDIAVIX) -> source == "unavailable", vix_level is None
    series = load_regime_series(tmp_path, date(2025, 1, 2), date(2025, 1, 10))
    pt = series.at(datetime(2025, 1, 5, 10, 0))
    assert pt is not None
    assert pt.source == "unavailable"
    assert pt.vix_level is None
    assert pt.vix_bucket is None
    assert pt.index_trend is None

    # With synthetic_proxy=True -> source == "synthetic_proxy" and breadth_pct uses PRIOR completed day only
    proxy = load_regime_series(tmp_path, date(2025, 1, 2), date(2025, 1, 10), synthetic_proxy=True)
    proxy_pt = proxy.at(datetime(2025, 1, 10, 10, 0))
    assert proxy_pt is not None
    assert proxy_pt.source == "synthetic_proxy"
    assert proxy_pt.vix_level is None
    assert proxy_pt.index_trend is None
    # AAA is above SMA, BBB is below SMA -> 50%
    assert proxy_pt.breadth_pct == Decimal("50")

    # Crash on 2025-01-10 must NOT affect breadth_pct at 2025-01-10 10:00 (prior completed day only)
    crash_lake = tmp_path / "crash"
    _seed_equity_bars(crash_lake, days, last_day_crash=True)
    proxy_crash = load_regime_series(crash_lake, date(2025, 1, 2), date(2025, 1, 10), synthetic_proxy=True)
    assert proxy_crash.at(datetime(2025, 1, 10, 10, 0)).breadth_pct == Decimal("50")


def test_vix_bucket_classification_and_causality(tmp_path: Path) -> None:
    assert VIX_LOW == Decimal("13")
    assert VIX_HIGH == Decimal("18")

    day = date(2025, 1, 6)
    vix_rows = [
        ("INDIAVIX", "index", "1m", datetime.combine(day, time(9, 15)), 12.5, 12.5, 12.5, 12.5, 0),
        ("INDIAVIX", "index", "1m", datetime.combine(day, time(9, 30)), 13.0, 13.0, 13.0, 13.0, 0),
        ("INDIAVIX", "index", "1m", datetime.combine(day, time(9, 45)), 18.0, 18.0, 18.0, 18.0, 0),
        ("INDIAVIX", "index", "1m", datetime.combine(day, time(10, 0)), 18.5, 18.5, 18.5, 18.5, 0),
        ("INDIAVIX", "index", "1m", datetime.combine(day, time(10, 15)), 25.0, 25.0, 25.0, 25.0, 0),
    ]
    _write_symbol_parquet(tmp_path, "INDIAVIX", vix_rows)

    series = load_regime_series(tmp_path, day, day, timeframe="15m")
    assert series.at(datetime.combine(day, time(9, 14))) is None

    pt_low = series.at(datetime.combine(day, time(9, 20)))
    assert pt_low is not None and pt_low.vix_level == Decimal("12.5") and pt_low.vix_bucket == "low"

    pt_norm_lo = series.at(datetime.combine(day, time(9, 35)))
    assert pt_norm_lo is not None and pt_norm_lo.vix_level == Decimal("13.0") and pt_norm_lo.vix_bucket == "normal"

    pt_norm_hi = series.at(datetime.combine(day, time(9, 50)))
    assert pt_norm_hi is not None and pt_norm_hi.vix_level == Decimal("18.0") and pt_norm_hi.vix_bucket == "normal"

    # At 10:00, 10:15 VIX=25.0 must NOT be visible
    pt_high = series.at(datetime.combine(day, time(10, 0)))
    assert pt_high is not None and pt_high.vix_level == Decimal("18.5") and pt_high.vix_bucket == "high"
    assert pt_high.source == "indices"


def test_index_trend_resampling_and_causality(tmp_path: Path) -> None:
    days = _trading_days(date(2025, 1, 8), 3)
    nifty_rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
    px = 22000.0
    for d in days:
        for minute_offset in range(0, 360, 15):
            ts = datetime.combine(d, time(9, 15)) + timedelta(minutes=minute_offset)
            px += 10.0
            nifty_rows.append(("NIFTY", "index", "1m", ts, px, px + 5.0, px - 5.0, px, 1000))
    _write_symbol_parquet(tmp_path, "NIFTY", nifty_rows)

    series = load_regime_series(tmp_path, days[0], days[-1], timeframe="15m")
    pt = series.at(datetime.combine(days[-1], time(12, 0)))
    assert pt is not None
    assert pt.source == "indices"
    assert pt.index_trend == "up"
    assert pt.vix_level is None


def test_sector_rs_from_sector_indices(tmp_path: Path) -> None:
    days = _trading_days(date(2025, 1, 8), 5)
    nifty_rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
    bank_rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
    for idx, d in enumerate(days):
        n_px = 22000.0 + idx * 10.0
        b_px = 48000.0 + idx * 500.0
        for hh, mm in ((9, 15), (15, 29)):
            nifty_rows.append(("NIFTY", "index", "1m", datetime.combine(d, time(hh, mm)), n_px, n_px, n_px, n_px, 1000))
            bank_rows.append(("NIFTYBANK", "index", "1m", datetime.combine(d, time(hh, mm)), b_px, b_px, b_px, b_px, 1000))
    _write_symbol_parquet(tmp_path, "NIFTY", nifty_rows)
    _write_symbol_parquet(tmp_path, "NIFTYBANK", bank_rows)

    series = load_regime_series(tmp_path, days[-1], days[-1], timeframe="15m")
    pt = series.at(datetime.combine(days[-1], time(10, 0)))
    assert pt is not None
    assert "NIFTYBANK" in pt.sector_rs
    assert pt.sector_rs["NIFTYBANK"] > Decimal("0")


def test_index_trend_down_chop_and_tz_aware_lookup(tmp_path: Path) -> None:
    from datetime import UTC

    days = _trading_days(date(2025, 1, 8), 3)
    down_rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
    px = 23000.0
    for d in days:
        for minute_offset in range(0, 360, 15):
            ts = datetime.combine(d, time(9, 15)) + timedelta(minutes=minute_offset)
            px -= 15.0
            down_rows.append(("NIFTY", "index", "1m", ts, px, px + 5.0, px - 5.0, px, 1000))
    _write_symbol_parquet(tmp_path / "down", "NIFTY", down_rows)

    down_series = load_regime_series(tmp_path / "down", days[0], days[-1], timeframe="15m")
    pt_down = down_series.at(datetime.combine(days[-1], time(12, 0)))
    assert pt_down is not None and pt_down.index_trend == "down"

    # UTC 06:30 == IST 12:00
    pt_utc = down_series.at(datetime.combine(days[-1], time(6, 30), tzinfo=UTC))
    assert pt_utc == pt_down

    chop_rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
    for d in days:
        for minute_offset in range(0, 360, 15):
            ts = datetime.combine(d, time(9, 15)) + timedelta(minutes=minute_offset)
            chop_rows.append(("NIFTY", "index", "1m", ts, 22000.0, 22005.0, 21995.0, 22000.0, 1000))
    _write_symbol_parquet(tmp_path / "chop", "NIFTY", chop_rows)

    chop_series = load_regime_series(tmp_path / "chop", days[0], days[-1], timeframe="15m")
    pt_chop = chop_series.at(datetime.combine(days[-1], time(12, 0)))
    assert pt_chop is not None and pt_chop.index_trend == "chop"


def test_sector_rs_from_fundamentals_parquet_and_breadth_excludes_indices(tmp_path: Path) -> None:
    days = _trading_days(date(2025, 1, 10), 10)
    _seed_equity_bars(tmp_path, days)
    # Add an index symbol that must be excluded from equity breadth_pct
    idx_rows = [
        ("FININDEX", "index", "1m", datetime.combine(d, time(15, 29)), 1000.0 + i * 50, 1000.0 + i * 50, 1000.0 + i * 50, 1000.0 + i * 50, 10000)
        for i, d in enumerate(days)
    ]
    _write_symbol_parquet(tmp_path, "FININDEX", idx_rows)

    fund_dir = tmp_path / "fundamentals"
    fund_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE f (symbol VARCHAR, sector VARCHAR)")
        con.executemany("INSERT INTO f VALUES (?, ?)", [("AAA", "IT"), ("BBB", "BANKING")])
        con.execute("COPY f TO ? (FORMAT PARQUET)", [str(fund_dir / "fundamentals.parquet")])
    finally:
        con.close()

    series = load_regime_series(tmp_path, days[-1], days[-1], synthetic_proxy=True)
    pt = series.at(datetime.combine(days[-1], time(10, 0)))
    assert pt is not None
    # Still 50% (1 of 2 equities above SMA); FININDEX excluded
    assert pt.breadth_pct == Decimal("50")
    assert pt.sector_rs["IT"] > Decimal("0")
    assert pt.sector_rs["BANKING"] < Decimal("0")
