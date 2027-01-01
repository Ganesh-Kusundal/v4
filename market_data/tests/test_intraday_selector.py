"""Unit tests for `tradex_market_data.intraday_selector`."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.selector import SelectorSpec, rank_intraday_candidates
from tradex_domain.timezones import IST_ZONE
from tradex_market_data.intraday_selector import (
    PriorDayStats,
    build_candidates_from_bars,
    select_intraday_watchlists,
)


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
    """Write Hive-partitioned 1m parquet rows: (symbol, kind, timeframe, ts, o, h, lo, c, v)."""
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


def _seed_20_day_lake(lake_root: Path, end_day: date) -> list[date]:
    days = _trading_days(end_day, 20)
    # Specs for each symbol: (kind, base_px, last_day_open, last_day_scan_close, last_day_vol)
    configs = {
        "AAA": ("equity", 100.0, 111.0, 113.0, 5000),
        "BBB": ("EQ", 200.0, 212.0, 218.0, 9000),       # kind='EQ' must be included!
        "CCC": ("equity", 150.0, 160.5, 162.0, 3000),
        "NIFTY50": ("index", 22000.0, 22500.0, 23000.0, 999999),  # kind='index' must be excluded!
    }
    for symbol, (kind, base_px, last_open, last_scan_px, last_vol) in configs.items():
        rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
        for idx, d in enumerate(days):
            is_last = idx == len(days) - 1
            if not is_last:
                day_px = base_px + idx * 0.5
                for hh, mm, o, h, lo, c, v in (
                    (9, 15, day_px, day_px + 0.5, day_px - 0.5, day_px + 0.2, 500),
                    (9, 45, day_px + 0.2, day_px + 0.6, day_px - 0.2, day_px + 0.4, 500),
                    (15, 0, day_px + 0.4, day_px + 0.8, day_px, day_px + 0.5, 1000),
                ):
                    rows.append(
                        (symbol, kind, "1m", datetime.combine(d, time(hh, mm)), o, h, lo, c, v)
                    )
            else:
                for hh, mm, o, h, lo, c, v in (
                    (
                        9,
                        15,
                        last_open,
                        last_open + 1.0,
                        last_open - 0.5,
                        last_open + 0.5,
                        last_vol // 2,
                    ),
                    (
                        9,
                        45,
                        last_open + 0.5,
                        last_scan_px + 0.5,
                        last_open,
                        last_scan_px,
                        last_vol - last_vol // 2,
                    ),
                    (
                        15,
                        0,
                        last_scan_px,
                        last_scan_px + 1.0,
                        last_scan_px - 1.0,
                        last_scan_px + 0.2,
                        1000,
                    ),
                ):
                    rows.append(
                        (symbol, kind, "1m", datetime.combine(d, time(hh, mm)), o, h, lo, c, v)
                    )
        _write_symbol_parquet(lake_root, symbol, rows)
    return days


def test_select_intraday_watchlists_includes_eq_excludes_index(tmp_path: Path) -> None:
    end_day = date(2026, 3, 27)
    days = _seed_20_day_lake(tmp_path, end_day)
    target_day = days[-1]

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=5,
        direction="long",
        min_price=Decimal("50"),
        vol_lookback_days=14,
        above_sma_days=15,
        rel_vol_min=Decimal("1.5"),
    )

    watchlists = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    assert target_day in watchlists
    wl = watchlists[target_day]
    assert "NIFTY50" not in wl.picks
    assert wl.picks == ("BBB", "AAA", "CCC")


def test_select_intraday_watchlists_prunes_unrelated_partitions(tmp_path: Path) -> None:
    end_day = date(2026, 3, 27)
    days = _seed_20_day_lake(tmp_path, end_day)
    target_day = days[-1]

    # Create a corrupt/unreadable parquet file far outside the lookback window.
    old_part = tmp_path / "ohlcv" / "symbol=AAA" / "year=2020" / "month=01"
    old_part.mkdir(parents=True, exist_ok=True)
    (old_part / "data.parquet").write_bytes(b"not a valid parquet file")

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=5,
        vol_lookback_days=14,
        above_sma_days=15,
        rel_vol_min=Decimal("1.5"),
    )
    watchlists = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    assert target_day in watchlists
    assert "AAA" in watchlists[target_day].picks


def test_select_intraday_watchlists_respects_symbols_filter_and_empty_lake(tmp_path: Path) -> None:
    assert (
        select_intraday_watchlists(tmp_path, SelectorSpec(), date(2026, 3, 1), date(2026, 3, 2))
        == {}
    )

    end_day = date(2026, 3, 27)
    days = _seed_20_day_lake(tmp_path, end_day)
    target_day = days[-1]

    spec = SelectorSpec(vol_lookback_days=14, above_sma_days=15)
    watchlists = select_intraday_watchlists(
        tmp_path, spec, target_day, target_day, symbols=["AAA", "CCC"]
    )
    assert set(watchlists[target_day].picks) == {"AAA", "CCC"}


def test_build_candidates_from_bars_handles_utc_and_open_bars() -> None:
    day = date(2026, 3, 27)
    inst = Equity.of("NSE", "AAA")
    baseline = {
        "AAA": PriorDayStats(
            prev_close=Decimal("100"),
            prev_sma=Decimal("99"),
            avg_scan_volume=Decimal("1000"),
            hist_vol_count=14,
        )
    }

    # 09:15 IST = 03:45 UTC; 09:45 IST = 04:15 UTC; 09:46 IST = 04:16 UTC (excluded)
    bars = [
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                Price(Decimal("101")),
                Price(Decimal("102")),
                Price(Decimal("100.5")),
                Price(Decimal("101.5")),
            ),
            volume=Quantity(Decimal(1500)),
            timestamp=datetime(2026, 3, 27, 3, 45, tzinfo=UTC),
            closed=True,
        ),
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                Price(Decimal("101.5")),
                Price(Decimal("104")),
                Price(Decimal("101")),
                Price(Decimal("103")),
            ),
            volume=Quantity(Decimal(2000)),
            timestamp=datetime(2026, 3, 27, 9, 45, tzinfo=IST_ZONE),
            closed=True,
        ),
        # Forming bar at 09:45 should be ignored when closed=False
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                Price(Decimal("103")),
                Price(Decimal("120")),
                Price(Decimal("103")),
                Price(Decimal("120")),
            ),
            volume=Quantity(Decimal(99999)),
            timestamp=datetime(2026, 3, 27, 9, 45, tzinfo=IST_ZONE),
            closed=False,
        ),
        # Post-scan bar at 09:46 IST should be ignored
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                Price(Decimal("103")),
                Price(Decimal("110")),
                Price(Decimal("103")),
                Price(Decimal("110")),
            ),
            volume=Quantity(Decimal(50000)),
            timestamp=datetime(2026, 3, 27, 4, 16, tzinfo=UTC),
            closed=True,
        ),
    ]

    candidates = build_candidates_from_bars(bars, baseline=baseline, day=day, scan_time="09:45")
    assert len(candidates) == 1
    c = candidates[0]
    assert c.open_px == Decimal("101")
    assert c.scan_px == Decimal("103")
    assert c.hi_scan == Decimal("104")
    assert c.lo_scan == Decimal("100.5")
    assert c.scan_volume == 3500

    wl = rank_intraday_candidates(candidates, SelectorSpec(vol_lookback_days=14), day=day)
    assert wl.picks == ("AAA",)


def test_mixed_schema_lake_keeps_legacy_and_equity_and_excludes_index(tmp_path: Path) -> None:
    from tradex_market_data.intraday_selector import load_prior_day_stats

    end_day = date(2026, 3, 27)
    days = _trading_days(end_day, 20)
    target_day = days[-1]

    # Write AAA WITHOUT a `kind` column (legacy schema-less equity partition)
    legacy_rows: dict[tuple[int, int], list[tuple]] = {}
    for idx, d in enumerate(days):
        base = 100.0 + idx * 0.5
        is_last = idx == len(days) - 1
        bars = (
            (9, 15, base + 10, base + 11, base + 9, base + 10.5, 2500),
            (9, 45, base + 10.5, base + 13, base + 10, base + 12, 2500),
            (15, 0, base + 12, base + 13, base + 11, base + 12.2, 1000),
        ) if is_last else (
            (9, 15, base, base + 0.5, base - 0.5, base + 0.2, 500),
            (9, 45, base + 0.2, base + 0.6, base - 0.2, base + 0.4, 500),
            (15, 0, base + 0.4, base + 0.8, base, base + 0.5, 1000),
        )
        for hh, mm, o, h, lo, c, v in bars:
            ts = datetime.combine(d, time(hh, mm))
            legacy_rows.setdefault((ts.year, ts.month), []).append(
                ("AAA", "1m", ts, o, h, lo, c, v)
            )

    for (year, month), mrows in sorted(legacy_rows.items()):
        part_dir = tmp_path / "ohlcv" / "symbol=AAA" / f"year={year}" / f"month={month:02d}"
        part_dir.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TABLE bars ("
                "symbol VARCHAR, timeframe VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)"
            )
            con.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?)", mrows)
            con.execute("COPY bars TO ? (FORMAT PARQUET)", [str(part_dir / "data.parquet")])
        finally:
            con.close()

    # Write BBB (kind='equity') and NIFTY50 (kind='index') WITH `kind` column
    for symbol, kind, base_px in (("BBB", "equity", 200.0), ("NIFTY50", "index", 22000.0)):
        rows = []
        for idx, d in enumerate(days):
            base = base_px + idx * 0.5
            is_last = idx == len(days) - 1
            bars = (
                (9, 15, base + 12, base + 13, base + 11, base + 12.5, 4500),
                (9, 45, base + 12.5, base + 15, base + 12, base + 14.5, 4500),
                (15, 0, base + 14.5, base + 15, base + 13, base + 14.8, 1000),
            ) if is_last else (
                (9, 15, base, base + 0.5, base - 0.5, base + 0.2, 500),
                (9, 45, base + 0.2, base + 0.6, base - 0.2, base + 0.4, 500),
                (15, 0, base + 0.4, base + 0.8, base, base + 0.5, 1000),
            )
            for hh, mm, o, h, lo, c, v in bars:
                rows.append((symbol, kind, "1m", datetime.combine(d, time(hh, mm)), o, h, lo, c, v))
        _write_symbol_parquet(tmp_path, symbol, rows)

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=5,
        vol_lookback_days=14,
        above_sma_days=15,
        rel_vol_min=Decimal("1.5"),
    )
    watchlists = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    assert target_day in watchlists
    picks = watchlists[target_day].picks
    assert "AAA" in picks
    assert "BBB" in picks
    assert "NIFTY50" not in picks

    stats = load_prior_day_stats(tmp_path, spec, target_day)
    assert "AAA" in stats
    assert "BBB" in stats
    assert "NIFTY50" not in stats


def test_open_read_connection_caps_threads() -> None:
    from tradex_market_data.intraday_selector import _open_read_connection

    with _open_read_connection() as con:
        threads, autoinstall, autoload = con.execute(
            "SELECT current_setting('threads'), "
            "current_setting('autoinstall_known_extensions'), "
            "current_setting('autoload_known_extensions')"
        ).fetchone()
    assert threads == 4
    assert autoinstall is False
    assert autoload is False


def test_scan_coverage_retries_transient_parquet_replace_error(
    tmp_path: Path, monkeypatch
) -> None:
    import tradex_market_data.intraday_selector as selector_mod
    from tradex_market_data.intraday_selector import scan_coverage

    end_day = date(2026, 3, 27)
    days = _seed_20_day_lake(tmp_path, end_day)
    target_day = days[-1]

    real_open = selector_mod._open_read_connection
    calls = 0

    class _FailingOnceConnection:
        def __init__(self, inner: duckdb.DuckDBPyConnection) -> None:
            self._inner = inner

        def __enter__(self) -> _FailingOnceConnection:
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            self._inner.close()

        def execute(self, *_args, **_kwargs):
            raise duckdb.Error("TProtocolException: Invalid data")

        def close(self) -> None:
            self._inner.close()

    def _flaky_open(threads: int = 4):
        nonlocal calls
        calls += 1
        con = real_open(threads=threads)
        if calls == 1:
            return _FailingOnceConnection(con)
        return con

    monkeypatch.setattr(selector_mod, "_open_read_connection", _flaky_open)
    ready, expected = scan_coverage(tmp_path, target_day, "09:46")
    assert (ready, expected) == (3, 3)
    assert calls == 2


def test_execute_with_replace_retry_reraises_after_attempts() -> None:
    import pytest
    from tradex_market_data.intraday_selector import _execute_with_replace_retry

    transient_calls = 0

    def _always_torn() -> None:
        nonlocal transient_calls
        transient_calls += 1
        raise duckdb.Error("TProtocolException: Invalid data")

    with pytest.raises(duckdb.Error, match="TProtocolException"):
        _execute_with_replace_retry(_always_torn, attempts=3, delay_s=0.0)
    assert transient_calls == 3

    io_calls = 0

    def _always_io_torn() -> None:
        nonlocal io_calls
        io_calls += 1
        raise duckdb.IOException("don't know what type")

    with pytest.raises(duckdb.IOException, match="don't know what type"):
        _execute_with_replace_retry(_always_io_torn, attempts=2, delay_s=0.0)
    assert io_calls == 2

    parser_calls = 0

    def _parser_error() -> None:
        nonlocal parser_calls
        parser_calls += 1
        raise duckdb.ParserException("syntax error at or near SELECT")

    with pytest.raises(duckdb.ParserException):
        _execute_with_replace_retry(_parser_error, attempts=3, delay_s=0.0)
    assert parser_calls == 1


def test_scan_coverage_includes_live_delta_bars(tmp_path: Path) -> None:
    import pandas as pd
    from tradex_market_data.intraday_selector import scan_coverage
    from tradex_market_data.live_delta import LiveDeltaStore

    prev_day = date(2026, 3, 26)
    target_day = date(2026, 3, 27)
    for sym in ("AAA", "BBB"):
        _write_symbol_parquet(
            tmp_path,
            sym,
            [
                (
                    sym,
                    "equity",
                    "1m",
                    datetime.combine(prev_day, time(15, 0)),
                    100.0,
                    101.0,
                    99.0,
                    100.0,
                    500,
                )
            ],
        )

    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                {
                    "symbol": "AAA",
                    "exchange": "NSE",
                    "kind": "equity",
                    "timeframe": "1m",
                    "timestamp": datetime.combine(target_day, time(9, 45)),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 200,
                }
            ]
        )
    )

    assert scan_coverage(tmp_path, target_day, "09:46") == (1, 2)


def test_scan_coverage_recollects_files_on_transient_io_retry(
    tmp_path: Path, monkeypatch
) -> None:
    import pandas as pd
    import tradex_market_data.intraday_selector as selector_mod
    from tradex_market_data.intraday_selector import scan_coverage
    from tradex_market_data.live_delta import LiveDeltaStore

    prev_day = date(2026, 3, 26)
    target_day = date(2026, 3, 27)
    _write_symbol_parquet(
        tmp_path,
        "AAA",
        [
            (
                "AAA",
                "equity",
                "1m",
                datetime.combine(prev_day, time(15, 0)),
                100.0,
                101.0,
                99.0,
                100.0,
                500,
            )
        ],
    )
    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                {
                    "symbol": "AAA",
                    "exchange": "NSE",
                    "kind": "equity",
                    "timeframe": "1m",
                    "timestamp": datetime.combine(target_day, time(9, 45)),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 200,
                }
            ]
        )
    )
    delta_file = delta.delta_files(target_day, target_day)[0]
    real_open = selector_mod._open_read_connection
    seen_file_lists: list[list[str]] = []

    class _UnlinkOnceConnection:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._inner.close()

        def execute(self, _sql, params):
            seen_file_lists.append(list(params[0]))
            delta_file.unlink()
            raise duckdb.IOException(f"Cannot open file '{delta_file}': No such file or directory")

    class _RecordingConnection:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._inner.close()

        def execute(self, sql, params):
            seen_file_lists.append(list(params[0]))
            return self._inner.execute(sql, params)

    attempt = 0

    def _flaky_open(threads: int = 4):
        nonlocal attempt
        attempt += 1
        con = real_open(threads=threads)
        return _UnlinkOnceConnection(con) if attempt == 1 else _RecordingConnection(con)

    monkeypatch.setattr(selector_mod, "_open_read_connection", _flaky_open)
    assert scan_coverage(tmp_path, target_day, "09:46") == (0, 1)
    assert len(seen_file_lists) == 2
    assert str(delta_file) in seen_file_lists[0]
    assert str(delta_file) not in seen_file_lists[1]
