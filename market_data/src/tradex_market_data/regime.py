"""Point-in-time causal MarketRegime and breadth series loader."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import duckdb
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.regime import MarketRegimePoint, classify_vix
from tradex_domain.timeframe import bucket_start, interval_seconds

_MARKET_OPEN = time(9, 15, 0)
_MARKET_CLOSE = time(15, 30, 0)
_EMA_PERIOD = 20
_EMA_ALPHA = Decimal("2") / Decimal(str(_EMA_PERIOD + 1))
_TREND_DEADBAND = Decimal("0.001")
_Q2 = Decimal("0.01")
_INDEX_EXCLUDES = frozenset({"NIFTY", "INDIAVIX"})


@dataclass(frozen=True, slots=True)
class RegimeSeries:
    """Sorted time series of :class:`MarketRegimePoint` with causal ``at(ts)`` lookup."""

    _points: tuple[MarketRegimePoint, ...]
    _timestamps: tuple[datetime, ...]

    @classmethod
    def from_points(cls, points: list[MarketRegimePoint]) -> RegimeSeries:
        ordered = tuple(sorted(points, key=lambda p: p.timestamp))
        stamps = tuple(p.timestamp for p in ordered)
        return cls(_points=ordered, _timestamps=stamps)

    @property
    def points(self) -> tuple[MarketRegimePoint, ...]:
        return self._points

    def __len__(self) -> int:
        return len(self._points)

    def at(self, ts: datetime) -> MarketRegimePoint | None:
        """Return the latest regime point with ``timestamp <= ts``, or ``None``."""
        query_ts = to_ist_naive(ts)
        idx = bisect_right(self._timestamps, query_ts) - 1
        if idx < 0:
            return None
        return self._points[idx]


def _month_pairs(start: date, end: date) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        pairs.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return pairs


def _resolve_ohlcv_dir(lake_root: Path) -> Path | None:
    ohlcv_dir = lake_root / "ohlcv" if (lake_root / "ohlcv").is_dir() else lake_root
    return ohlcv_dir if ohlcv_dir.is_dir() else None


def _collect_symbol_files(
    ohlcv_dir: Path,
    symbol: str,
    start: date,
    end: date,
) -> list[Path]:
    sym_dir = ohlcv_dir / f"symbol={symbol}"
    if not sym_dir.is_dir():
        return []
    files: list[Path] = []
    for year, month in _month_pairs(start, end):
        candidate = sym_dir / f"year={year}" / f"month={month:02d}" / "data.parquet"
        if candidate.is_file():
            files.append(candidate)
    return sorted(files)


def _collect_all_other_files(
    ohlcv_dir: Path,
    start: date,
    end: date,
) -> list[Path]:
    ym_pairs = _month_pairs(start, end)
    files: list[Path] = []
    for sym_dir in sorted(ohlcv_dir.glob("symbol=*")):
        if not sym_dir.is_dir():
            continue
        sym_name = sym_dir.name.split("=", 1)[1]
        if sym_name in _INDEX_EXCLUDES:
            continue
        for year, month in ym_pairs:
            candidate = sym_dir / f"year={year}" / f"month={month:02d}" / "data.parquet"
            if candidate.is_file():
                files.append(candidate)
    return sorted(files)


def _escape_paths(paths: list[Path]) -> str:
    return ", ".join("'" + str(p).replace("'", "''") + "'" for p in paths)


def _view_has_column(con: duckdb.DuckDBPyConnection, table_name: str, col: str) -> bool:
    rows = con.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall()
    return any(str(row[0]).lower() == col.lower() for row in rows)


def _to_decimal(val: object) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(round(float(val), 8)))


def _classify_trend(close: Decimal, ema: Decimal) -> str:
    if ema <= Decimal("0"):
        return "chop"
    diff_ratio = (close - ema) / ema
    if diff_ratio > _TREND_DEADBAND:
        return "up"
    if diff_ratio < -_TREND_DEADBAND:
        return "down"
    return "chop"


def _load_nifty_trends(
    con: duckdb.DuckDBPyConnection,
    ohlcv_dir: Path,
    lookback_start: date,
    end: date,
    tf_seconds: int,
) -> tuple[list[tuple[datetime, str]], dict[date, Decimal]]:
    """Return ``(trend_series, daily_closes)`` from NIFTY 1m bars."""
    files = _collect_symbol_files(ohlcv_dir, "NIFTY", lookback_start, end)
    if not files:
        return [], {}

    con.execute(
        f"CREATE OR REPLACE TEMP VIEW nifty_raw AS "
        f"SELECT timestamp, close FROM read_parquet([{_escape_paths(files)}], union_by_name=true) "
        f"WHERE timestamp::DATE >= DATE '{lookback_start.isoformat()}' "
        f"  AND timestamp::DATE <= DATE '{end.isoformat()}' "
        f"  AND timestamp::TIME >= TIME '09:15:00' "
        f"  AND timestamp::TIME <= TIME '15:30:00' "
        f"ORDER BY timestamp"
    )
    rows = con.execute("SELECT timestamp, close FROM nifty_raw").fetchall()
    if not rows:
        return [], {}

    buckets: dict[datetime, tuple[datetime, Decimal]] = {}
    daily_closes: dict[date, Decimal] = {}
    for raw_ts, raw_close in rows:
        if raw_close is None:
            continue
        ts = to_ist_naive(raw_ts)
        close = _to_decimal(raw_close)
        daily_closes[ts.date()] = close
        b_start = bucket_start(ts, tf_seconds)
        buckets[b_start] = (ts, close)

    trend_series: list[tuple[datetime, str]] = []
    ema: Decimal | None = None
    for b_start in sorted(buckets):
        max_ts, close = buckets[b_start]
        if ema is None:
            ema = close
        else:
            ema = _EMA_ALPHA * close + (Decimal("1") - _EMA_ALPHA) * ema
        trend_series.append((max_ts, _classify_trend(close, ema)))

    return trend_series, daily_closes


def _load_vix_series(
    con: duckdb.DuckDBPyConnection,
    ohlcv_dir: Path,
    lookback_start: date,
    end: date,
) -> list[tuple[datetime, Decimal]]:
    """Return sorted ``(timestamp, vix_close)`` from INDIAVIX bars."""
    files = _collect_symbol_files(ohlcv_dir, "INDIAVIX", lookback_start, end)
    if not files:
        return []

    con.execute(
        f"CREATE OR REPLACE TEMP VIEW vix_raw AS "
        f"SELECT timestamp, close FROM read_parquet([{_escape_paths(files)}], union_by_name=true) "
        f"WHERE timestamp::DATE >= DATE '{lookback_start.isoformat()}' "
        f"  AND timestamp::DATE <= DATE '{end.isoformat()}' "
        f"  AND timestamp::TIME >= TIME '09:15:00' "
        f"  AND timestamp::TIME <= TIME '15:30:00' "
        f"ORDER BY timestamp"
    )
    rows = con.execute("SELECT timestamp, close FROM vix_raw").fetchall()
    out: list[tuple[datetime, Decimal]] = []
    for raw_ts, raw_close in rows:
        if raw_close is None:
            continue
        out.append((to_ist_naive(raw_ts), _to_decimal(raw_close)))
    return out


def _load_daily_breadth_and_sector_data(
    con: duckdb.DuckDBPyConnection,
    ohlcv_dir: Path,
    lake_root: Path,
    lookback_start: date,
    end: date,
    nifty_daily: dict[date, Decimal],
) -> tuple[list[date], dict[date, Decimal], list[date], dict[date, dict[str, Decimal]]]:
    """Load prior-day breadth (% > SMA20) and causal sector relative strength."""
    files = _collect_all_other_files(ohlcv_dir, lookback_start, end)
    if not files:
        return [], {}, [], {}

    con.execute(
        f"CREATE OR REPLACE TEMP VIEW universe_raw AS "
        f"SELECT * FROM read_parquet([{_escape_paths(files)}], union_by_name=true) "
        f"WHERE timestamp::DATE >= DATE '{lookback_start.isoformat()}' "
        f"  AND timestamp::DATE <= DATE '{end.isoformat()}' "
        f"  AND timestamp::TIME >= TIME '09:15:00' "
        f"  AND timestamp::TIME <= TIME '15:30:00'"
    )
    has_kind = _view_has_column(con, "universe_raw", "kind")
    eq_filter = "AND (kind IS NULL OR lower(kind) IN ('equity', 'eq'))" if has_kind else ""

    breadth_rows = con.execute(
        f"""
        WITH daily_eq AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                last(close ORDER BY timestamp) AS day_close
            FROM universe_raw
            WHERE 1=1 {eq_filter}
            GROUP BY symbol, timestamp::DATE
        ),
        with_sma AS (
            SELECT
                symbol,
                dt,
                day_close,
                avg(day_close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS sma20,
                count(day_close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS day_cnt
            FROM daily_eq
        )
        SELECT
            dt,
            sum(CASE WHEN day_cnt >= 2 AND day_close > sma20 THEN 1 ELSE 0 END) AS above_cnt,
            sum(CASE WHEN day_cnt >= 2 THEN 1 ELSE 0 END) AS total_cnt
        FROM with_sma
        GROUP BY dt
        ORDER BY dt
        """
    ).fetchall()

    breadth_days: list[date] = []
    breadth_by_day: dict[date, Decimal] = {}
    for dt_val, above_cnt, total_cnt in breadth_rows:
        if total_cnt and total_cnt > 0:
            pct = (Decimal(int(above_cnt)) * Decimal("100") / Decimal(int(total_cnt))).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            breadth_days.append(dt_val)
            breadth_by_day[dt_val] = pct

    sector_days, sector_rs_by_day = _compute_sector_rs_by_day(
        con, lake_root, has_kind, nifty_daily
    )
    return breadth_days, breadth_by_day, sector_days, sector_rs_by_day


def _compute_trailing_returns(
    daily_closes: dict[str, dict[date, Decimal]],
    lookback_bars: int = 20,
) -> dict[str, dict[date, Decimal]]:
    returns: dict[str, dict[date, Decimal]] = {}
    for sym, series in daily_closes.items():
        dates = sorted(series)
        sym_rets: dict[date, Decimal] = {}
        for idx, dt_val in enumerate(dates):
            if idx == 0:
                continue
            base_idx = max(0, idx - lookback_bars)
            base_px = series[dates[base_idx]]
            cur_px = series[dt_val]
            if base_px > Decimal("0"):
                sym_rets[dt_val] = (cur_px - base_px) / base_px
        returns[sym] = sym_rets
    return returns


def _compute_sector_rs_by_day(
    con: duckdb.DuckDBPyConnection,
    lake_root: Path,
    has_kind: bool,
    nifty_daily: dict[date, Decimal],
) -> tuple[list[date], dict[date, dict[str, Decimal]]]:
    """Compute causal daily sector relative strength vs NIFTY (or universe mean)."""
    if has_kind:
        idx_rows = con.execute(
            """
            SELECT symbol, timestamp::DATE AS dt, last(close ORDER BY timestamp) AS day_close
            FROM universe_raw
            WHERE lower(kind) = 'index'
            GROUP BY symbol, timestamp::DATE
            ORDER BY symbol, dt
            """
        ).fetchall()
        if idx_rows and nifty_daily:
            sector_closes: dict[str, dict[date, Decimal]] = {}
            for sym, dt_val, raw_close in idx_rows:
                if raw_close is None:
                    continue
                sector_closes.setdefault(str(sym), {})[dt_val] = _to_decimal(raw_close)

            sector_rets = _compute_trailing_returns(sector_closes)
            nifty_rets = _compute_trailing_returns({"NIFTY": nifty_daily}).get("NIFTY", {})
            all_days = sorted({dt_val for d_map in sector_rets.values() for dt_val in d_map})
            rs_by_day: dict[date, dict[str, Decimal]] = {}
            for dt_val in all_days:
                bench = nifty_rets.get(dt_val)
                if bench is None:
                    continue
                day_map: dict[str, Decimal] = {}
                for sym, s_rets in sector_rets.items():
                    if dt_val in s_rets:
                        day_map[sym] = ((s_rets[dt_val] - bench) * Decimal("100")).quantize(
                            _Q2, rounding=ROUND_HALF_UP
                        )
                if day_map:
                    rs_by_day[dt_val] = day_map
            return sorted(rs_by_day), rs_by_day

    fund_path = lake_root / "fundamentals" / "fundamentals.parquet"
    if not fund_path.is_file():
        return [], {}

    escaped_fund = str(fund_path).replace("'", "''")
    try:
        con.execute(f"CREATE OR REPLACE TEMP VIEW fund_raw AS SELECT * FROM read_parquet('{escaped_fund}')")
    except duckdb.Error:
        return [], {}

    if not _view_has_column(con, "fund_raw", "sector"):
        return [], {}

    sym_col = "symbol" if _view_has_column(con, "fund_raw", "symbol") else (
        "instrument_id" if _view_has_column(con, "fund_raw", "instrument_id") else None
    )
    if sym_col is None:
        return [], {}

    fund_rows = con.execute(
        f"SELECT {sym_col}, sector FROM fund_raw WHERE sector IS NOT NULL"
    ).fetchall()
    sym_to_sector: dict[str, str] = {}
    for raw_sym, sector in fund_rows:
        sym = str(raw_sym).split(":", 1)[-1].strip()
        if sym and sector:
            sym_to_sector[sym] = str(sector).strip()
    if not sym_to_sector:
        return [], {}

    eq_filter = "AND (kind IS NULL OR lower(kind) IN ('equity', 'eq'))" if has_kind else ""
    eq_rows = con.execute(
        f"""
        SELECT symbol, timestamp::DATE AS dt, last(close ORDER BY timestamp) AS day_close
        FROM universe_raw
        WHERE 1=1 {eq_filter}
        GROUP BY symbol, timestamp::DATE
        ORDER BY symbol, dt
        """
    ).fetchall()
    eq_closes: dict[str, dict[date, Decimal]] = {}
    for sym, dt_val, raw_close in eq_rows:
        if raw_close is not None and str(sym) in sym_to_sector:
            eq_closes.setdefault(str(sym), {})[dt_val] = _to_decimal(raw_close)

    eq_rets = _compute_trailing_returns(eq_closes)
    nifty_rets = _compute_trailing_returns({"NIFTY": nifty_daily}).get("NIFTY", {}) if nifty_daily else {}
    all_days = sorted({dt_val for d_map in eq_rets.values() for dt_val in d_map})
    rs_by_day = {}
    for dt_val in all_days:
        by_sector: dict[str, list[Decimal]] = {}
        all_day_rets: list[Decimal] = []
        for sym, s_rets in eq_rets.items():
            if dt_val in s_rets:
                r = s_rets[dt_val]
                by_sector.setdefault(sym_to_sector[sym], []).append(r)
                all_day_rets.append(r)
        if not all_day_rets:
            continue
        bench = nifty_rets.get(dt_val)
        if bench is None:
            bench = sum(all_day_rets, Decimal("0")) / Decimal(len(all_day_rets))
        day_map = {
            sec: (((sum(vals, Decimal("0")) / Decimal(len(vals))) - bench) * Decimal("100")).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            for sec, vals in by_sector.items()
        }
        if day_map:
            rs_by_day[dt_val] = day_map
    return sorted(rs_by_day), rs_by_day


def _prior_day_lookup(days: list[date], target: date) -> date | None:
    idx = bisect_left(days, target) - 1
    if idx < 0:
        return None
    return days[idx]


def load_regime_series(
    lake_root: Path,
    start: date,
    end: date,
    *,
    timeframe: str = "15m",
    synthetic_proxy: bool = False,
) -> RegimeSeries:
    """Load a strictly causal point-in-time :class:`RegimeSeries` for ``[start, end]``."""
    if end < start:
        return RegimeSeries.from_points([])

    tf_seconds = interval_seconds(timeframe)
    ohlcv_dir = _resolve_ohlcv_dir(lake_root)
    lookback_start = start - timedelta(days=45)

    trend_series: list[tuple[datetime, str]] = []
    nifty_daily: dict[date, Decimal] = {}
    vix_series: list[tuple[datetime, Decimal]] = []
    breadth_days: list[date] = []
    breadth_by_day: dict[date, Decimal] = {}
    sector_days: list[date] = []
    sector_rs_by_day: dict[date, dict[str, Decimal]] = {}

    if ohlcv_dir is not None:
        con = duckdb.connect(":memory:")
        try:
            con.execute("SET enable_progress_bar = false;")
            trend_series, nifty_daily = _load_nifty_trends(
                con, ohlcv_dir, lookback_start, end, tf_seconds
            )
            vix_series = _load_vix_series(con, ohlcv_dir, lookback_start, end)
            breadth_days, breadth_by_day, sector_days, sector_rs_by_day = (
                _load_daily_breadth_and_sector_data(
                    con, ohlcv_dir, lake_root, lookback_start, end, nifty_daily
                )
            )
        finally:
            con.close()

    start_dt = datetime.combine(start, time.min)
    end_dt = datetime.combine(end, time.max)

    trend_stamps = [ts for ts, _ in trend_series]
    vix_stamps = [ts for ts, _ in vix_series]

    event_stamps = sorted(
        {ts for ts in trend_stamps if start_dt <= ts <= end_dt}
        | {ts for ts in vix_stamps if start_dt <= ts <= end_dt}
    )

    points: list[MarketRegimePoint] = []
    if event_stamps:
        for ts in event_stamps:
            t_idx = bisect_right(trend_stamps, ts) - 1
            index_trend = trend_series[t_idx][1] if t_idx >= 0 else None

            v_idx = bisect_right(vix_stamps, ts) - 1
            vix_level = vix_series[v_idx][1] if v_idx >= 0 else None

            prev_b_day = _prior_day_lookup(breadth_days, ts.date())
            breadth_pct = breadth_by_day.get(prev_b_day) if prev_b_day is not None else None

            prev_s_day = _prior_day_lookup(sector_days, ts.date())
            rs_map: Mapping[str, Decimal] = (
                MappingProxyType(sector_rs_by_day[prev_s_day])
                if prev_s_day is not None
                else MappingProxyType({})
            )

            points.append(
                MarketRegimePoint(
                    timestamp=ts,
                    index_trend=index_trend,
                    vix_level=vix_level,
                    vix_bucket=classify_vix(vix_level),
                    breadth_pct=breadth_pct,
                    sector_rs=rs_map,
                    source="indices",
                )
            )
    else:
        source = "synthetic_proxy" if synthetic_proxy else "unavailable"
        cur = start
        while cur <= end:
            ts = datetime.combine(cur, _MARKET_OPEN)
            prev_b_day = _prior_day_lookup(breadth_days, cur)
            breadth_pct = breadth_by_day.get(prev_b_day) if prev_b_day is not None else None
            prev_s_day = _prior_day_lookup(sector_days, cur)
            rs_map = (
                MappingProxyType(sector_rs_by_day[prev_s_day])
                if prev_s_day is not None
                else MappingProxyType({})
            )
            points.append(
                MarketRegimePoint(
                    timestamp=ts,
                    index_trend=None,
                    vix_level=None,
                    vix_bucket=None,
                    breadth_pct=breadth_pct,
                    sector_rs=rs_map,
                    source=source,
                )
            )
            cur += timedelta(days=1)

    return RegimeSeries.from_points(points)


__all__ = [
    "RegimeSeries",
    "load_regime_series",
]
