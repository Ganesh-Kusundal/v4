"""Parity gate: DuckDB batch intraday selector vs live incremental 1m bars."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.selector import SelectorSpec, rank_intraday_candidates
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


def _write_parquet(
    lake_root: Path,
    symbol: str,
    rows: list[tuple[str, str, str, datetime, float, float, float, float, int]],
) -> None:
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


def _seed_parity_universe(
    lake_root: Path,
    days: list[date],
    *,
    mutate_post_scan_on_last_day: bool = False,
) -> tuple[dict[str, PriorDayStats], list[Candle]]:
    """Create 20 trading days across 6 equity symbols (one with kind='EQ') + 1 index."""
    # (symbol, kind, base_px, gap_mult, pre_mult, scan_vol, hist_vol)
    universe = [
        ("SYM_A", "equity", 100.0, 1.01, 1.02, 4000, 1000),
        ("SYM_B", "EQ",     200.0, 1.02, 1.03, 6000, 1200),
        ("SYM_C", "equity", 300.0, 1.005, 1.015, 2500, 1000),
        ("SYM_D", "equity", 150.0, 1.03, 1.01, 5000, 1500),
        ("SYM_E", "equity", 250.0, 1.01, 1.04, 3000, 1000),
        ("SYM_F", "equity", 120.0, 0.99, 0.98, 1000, 1000),  # negative pre_ret
        ("NIFTY", "index",  22000.0, 1.05, 1.05, 99999, 1000),
    ]

    target_day = days[-1]
    baseline: dict[str, PriorDayStats] = {}
    live_bars: list[Candle] = []

    for symbol, kind, base_px, gap_mult, pre_mult, scan_vol, hist_vol in universe:
        rows: list[tuple[str, str, str, datetime, float, float, float, float, int]] = []
        prior_closes: list[Decimal] = []
        prior_scan_vols: list[int] = []

        for idx, d in enumerate(days[:-1]):
            day_open = base_px + idx * 0.5
            day_close = day_open + 0.4
            b1 = (
                symbol,
                kind,
                "1m",
                datetime.combine(d, time(9, 15)),
                day_open,
                day_open + 0.3,
                day_open - 0.2,
                day_open + 0.2,
                hist_vol // 2,
            )
            b2 = (
                symbol,
                kind,
                "1m",
                datetime.combine(d, time(9, 45)),
                day_open + 0.2,
                day_open + 0.5,
                day_open,
                day_open + 0.3,
                hist_vol - hist_vol // 2,
            )
            b3 = (
                symbol,
                kind,
                "1m",
                datetime.combine(d, time(15, 0)),
                day_open + 0.3,
                day_open + 0.6,
                day_open + 0.1,
                day_close,
                1000,
            )
            rows.extend((b1, b2, b3))
            prior_closes.append(Decimal(str(day_close)))
            prior_scan_vols.append(hist_vol)

        prev_close = prior_closes[-1]
        prev_sma = sum(prior_closes[-15:]) / Decimal(len(prior_closes[-15:]))
        avg_scan_vol = sum(Decimal(v) for v in prior_scan_vols[-14:]) / Decimal(14)

        if kind.lower() in ("equity", "eq"):
            baseline[symbol] = PriorDayStats(
                prev_close=prev_close,
                prev_sma=prev_sma,
                avg_scan_volume=avg_scan_vol,
                hist_vol_count=14,
            )

        open_px = round(float(prev_close) * gap_mult, 2)
        scan_px = round(open_px * pre_mult, 2)
        hi_px = max(open_px, scan_px) + 1.0
        lo_px = min(open_px, scan_px) - 0.5
        mid_px = round((open_px + scan_px) / 2.0, 2)

        t1 = datetime.combine(target_day, time(9, 15))
        t2 = datetime.combine(target_day, time(9, 45))
        v1 = scan_vol // 2
        v2 = scan_vol - v1
        rows.append((symbol, kind, "1m", t1, open_px, hi_px, lo_px, mid_px, v1))
        rows.append((symbol, kind, "1m", t2, mid_px, hi_px, lo_px, scan_px, v2))

        if kind.lower() in ("equity", "eq"):
            inst = Equity.of("NSE", symbol)
            live_bars.append(
                Candle(
                    instrument=inst,
                    timeframe=Timeframe.M1,
                    ohlc=OHLC(
                        Price(Decimal(str(open_px))),
                        Price(Decimal(str(hi_px))),
                        Price(Decimal(str(lo_px))),
                        Price(Decimal(str(mid_px))),
                    ),
                    volume=Quantity(Decimal(v1)),
                    timestamp=t1,
                )
            )
            live_bars.append(
                Candle(
                    instrument=inst,
                    timeframe=Timeframe.M1,
                    ohlc=OHLC(
                        Price(Decimal(str(mid_px))),
                        Price(Decimal(str(hi_px))),
                        Price(Decimal(str(lo_px))),
                        Price(Decimal(str(scan_px))),
                    ),
                    volume=Quantity(Decimal(v2)),
                    timestamp=t2,
                )
            )

        # Post-scan bars on target_day
        post_px = scan_px * 10.0 if mutate_post_scan_on_last_day else scan_px + 0.25
        post_vol = 9_999_999 if mutate_post_scan_on_last_day else 1500
        rows.append(
            (
                symbol,
                kind,
                "1m",
                datetime.combine(target_day, time(9, 46)),
                scan_px,
                post_px + 1.0,
                scan_px - 1.0,
                post_px,
                post_vol,
            )
        )
        rows.append(
            (
                symbol,
                kind,
                "1m",
                datetime.combine(target_day, time(15, 0)),
                post_px,
                post_px + 2.0,
                post_px - 1.0,
                post_px,
                post_vol,
            )
        )
        _write_parquet(lake_root, symbol, rows)

    return baseline, live_bars


@pytest.mark.parametrize(
    ("rank_by", "direction"),
    [
        ("rel_vol", "long"),
        ("pre_ret", "long"),
        ("gap_pct", "long"),
        ("orb_strength", "long"),
        ("pre_ret", "both"),
    ],
)
def test_duckdb_selector_matches_incremental_live_bars_and_ignores_post_scan_bars(
    tmp_path: Path, rank_by: str, direction: str
) -> None:
    days = _trading_days(date(2026, 3, 27), 20)
    target_day = days[-1]

    baseline, live_bars = _seed_parity_universe(tmp_path, days, mutate_post_scan_on_last_day=False)

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by=rank_by,
        top_k=5,
        direction=direction,
        min_price=Decimal("50"),
        vol_lookback_days=14,
        above_sma_days=15,
        rel_vol_min=Decimal("1.5"),
    )

    duckdb_wl = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    live_candidates = build_candidates_from_bars(
        live_bars, baseline=baseline, day=target_day, scan_time=spec.scan_time
    )
    live_wl = rank_intraday_candidates(live_candidates, spec, day=target_day)

    assert target_day in duckdb_wl
    assert duckdb_wl[target_day].picks == live_wl.picks
    assert duckdb_wl[target_day].scores == live_wl.scores
    assert "SYM_B" in duckdb_wl[target_day].picks
    assert "NIFTY" not in duckdb_wl[target_day].picks

    # Mutate all bars with time > scan_time dramatically on target_day and re-run
    _seed_parity_universe(tmp_path, days, mutate_post_scan_on_last_day=True)
    mutated_wl = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    assert mutated_wl[target_day].picks == live_wl.picks
    assert mutated_wl[target_day].scores == live_wl.scores


def test_abs_morn_x_or_matches_live_bars_and_stops_before_scan_bar(tmp_path: Path) -> None:
    """The same-day rule: no history, bars strictly before the scan, open from 09:15..09:20."""
    day = date(2026, 1, 20)
    # (symbol, first bar minute offset from 09:15, per-minute drift)
    shapes = [
        ("UP", 0, 0.10),
        ("DOWN", 0, -0.20),
        ("TIE_B", 0, 0.05),
        ("TIE_A", 0, 0.05),
        ("LATE_OPEN", 6, 0.50),  # no bar in 09:15..09:20
        ("THIN", 0, 0.50),  # 19 bars before the scan
    ]
    live_bars: list[Candle] = []
    for symbol, first, drift in shapes:
        minutes = list(range(first, 31))  # 09:45 included: must not count
        if symbol == "THIN":
            minutes = list(range(19)) + [30]
        rows = []
        for m in minutes:
            ts = datetime.combine(day, time(9, 15)) + timedelta(minutes=m)
            o = 100.0 + drift * m
            c = o + drift
            h, low = max(o, c) + 0.1, min(o, c) - 0.1
            if m == 30:
                h, c = 500.0, 400.0 if symbol == "TIE_B" else c
            rows.append((symbol, "equity", "1m", ts, o, h, low, c, 100))
            live_bars.append(
                Candle(
                    Equity.of("NSE", symbol),
                    Timeframe.M1,
                    OHLC(*(Price(Decimal(str(round(v, 8)))) for v in (o, h, low, c))),
                    Quantity(Decimal(100)),
                    ts,
                )
            )
        _write_parquet(tmp_path, symbol, rows)

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="abs_morn_x_or",
        top_k=5,
        direction="both",
        min_price=Decimal("0"),
        above_sma_days=None,
        rel_vol_min=None,
    )
    batch = select_intraday_watchlists(tmp_path, spec, day, day)[day]
    live = rank_intraday_candidates(
        build_candidates_from_bars(
            live_bars,
            baseline={},
            day=day,
            scan_time=spec.scan_time,
            before_scan=spec.before_scan_only,
        ),
        spec,
        day=day,
    )
    assert batch == live
    assert batch.picks == ("DOWN", "UP", "TIE_A", "TIE_B")
    # UP: open 100, last close before 09:45 is 103, range 99.9..103.1
    assert batch.scores["UP"] == Decimal("9.6")
