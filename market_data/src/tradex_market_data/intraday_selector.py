"""DuckDB batch intraday selector and live incremental candidate builder.

Provides two entry points that share the single domain ranking kernel
(:func:`tradex_domain.selector.rank_intraday_candidates`):

- :func:`select_intraday_watchlists`: DuckDB batch scan over Hive-partitioned
  monthly OHLCV parquet files with strict causality (no bars after
  ``scan_time`` and no same-day close leakage into baselines).
- :func:`build_candidates_from_bars`: incremental/live 1m bar aggregation up to
  ``scan_time`` over :class:`tradex_domain.market.Candle` objects.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Mapping, Sequence

import duckdb
from tradex_domain.market import Candle
from tradex_domain.selector import (
    DailyWatchlist,
    IntradayCandidate,
    SelectorSpec,
    rank_intraday_candidates,
)
from tradex_domain.timezones import IST_ZONE

_MARKET_OPEN = time(9, 15, 0)
_MARKET_CLOSE = time(15, 30, 0)


@dataclass(frozen=True, slots=True)
class PriorDayStats:
    """Historical prior-day baseline for incremental live candidate construction."""

    prev_close: Decimal
    prev_sma: Decimal | None
    avg_scan_volume: Decimal
    hist_vol_count: int


def _parse_scan_time(scan_time: str) -> time:
    hh_str, mm_str = scan_time.split(":", 1)
    return time(int(hh_str), int(mm_str), 0)


def _to_ist_naive(ts: datetime) -> datetime:
    if ts.tzinfo is not None:
        return ts.astimezone(IST_ZONE).replace(tzinfo=None)
    return ts


def _to_decimal(val: object) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(round(float(val), 8)))


def build_intraday_feature_ctes(
    *,
    scan_time: str,
    vol_lookback_days: int,
    above_sma_days: int | None,
    source_table: str = "ohlcv_raw",
    include_kind_filter: bool = True,
) -> str:
    """Return canonical DuckDB CTEs (`raw_bars` .. `scan_hist`) for intraday selection.

    Strictly causal: `daily_lag` uses `ROWS BETWEEN ... AND 1 PRECEDING` and
    `scan_agg` filters `tm <= TIME '{scan_time}:00'`.
    """
    vol_lb = max(3, min(60, int(vol_lookback_days)))
    if above_sma_days is not None:
        sma_len = max(5, min(200, int(above_sma_days)))
        sma_expr = (
            f"avg(day_close) OVER (\n"
            f"                    PARTITION BY symbol ORDER BY dt\n"
            f"                    ROWS BETWEEN {sma_len} PRECEDING AND 1 PRECEDING\n"
            f"                ) AS prev_sma"
        )
    else:
        sma_expr = "NULL::DOUBLE AS prev_sma"

    kind_clause = (
        "\n              AND (kind IS NULL OR lower(kind) IN ('equity', 'eq'))"
        if include_kind_filter
        else ""
    )

    return f"""
        WITH raw_bars AS (
            SELECT
                symbol,
                timestamp,
                timestamp::DATE AS dt,
                timestamp::TIME AS tm,
                open,
                high,
                low,
                close,
                volume
            FROM {source_table}
            WHERE timestamp::TIME >= TIME '09:15:00'
              AND timestamp::TIME <= TIME '15:30:00'{kind_clause}
        ),
        daily_ref AS (
            SELECT
                symbol,
                dt,
                last(close ORDER BY timestamp) AS day_close,
                sum(volume) AS day_vol
            FROM raw_bars
            GROUP BY symbol, dt
        ),
        daily_lag AS (
            SELECT
                symbol,
                dt,
                lag(day_close, 1) OVER (
                    PARTITION BY symbol ORDER BY dt
                ) AS prev_day_close,
                {sma_expr}
            FROM daily_ref
        ),
        scan_agg AS (
            SELECT
                symbol,
                dt,
                first(open ORDER BY timestamp) AS open_px,
                max(high) AS hi_scan,
                min(low) AS lo_scan,
                last(close ORDER BY timestamp) AS scan_px,
                sum(volume) AS vol_scan
            FROM raw_bars
            WHERE tm <= TIME '{scan_time}:00'
            GROUP BY symbol, dt
        ),
        scan_hist AS (
            SELECT
                s.symbol,
                s.dt,
                s.open_px,
                s.hi_scan,
                s.lo_scan,
                s.scan_px,
                s.vol_scan,
                d.prev_day_close,
                d.prev_sma,
                avg(s.vol_scan) OVER (
                    PARTITION BY s.symbol ORDER BY s.dt
                    ROWS BETWEEN {vol_lb} PRECEDING AND 1 PRECEDING
                ) AS avg_vol_scan,
                count(s.vol_scan) OVER (
                    PARTITION BY s.symbol ORDER BY s.dt
                    ROWS BETWEEN {vol_lb} PRECEDING AND 1 PRECEDING
                ) AS hist_vol_count
            FROM scan_agg s
            JOIN daily_lag d USING (symbol, dt)
        )"""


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


def _collect_partition_files(
    lake_root: Path,
    start: date,
    end: date,
    lookback_days: int,
    symbols: Sequence[str] | None,
) -> list[Path]:
    ohlcv_dir = lake_root / "ohlcv" if (lake_root / "ohlcv").is_dir() else lake_root
    if not ohlcv_dir.is_dir():
        return []

    history_start = start - timedelta(days=lookback_days * 2)
    ym_pairs = _month_pairs(history_start, end)

    if symbols is not None:
        symbol_dirs = [ohlcv_dir / f"symbol={sym}" for sym in symbols]
    else:
        symbol_dirs = sorted(p for p in ohlcv_dir.glob("symbol=*") if p.is_dir())

    files: list[Path] = []
    for sym_dir in symbol_dirs:
        if not sym_dir.is_dir():
            continue
        for year, month in ym_pairs:
            candidate = sym_dir / f"year={year}" / f"month={month:02d}" / "data.parquet"
            if candidate.is_file():
                files.append(candidate)
    return sorted(files)


def _view_has_kind_column(con: duckdb.DuckDBPyConnection, table_name: str = "ohlcv_raw") -> bool:
    rows = con.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall()
    return any(str(row[0]).lower() == "kind" for row in rows)


def load_prior_day_stats(
    lake_root: Path,
    spec: SelectorSpec,
    day: date,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[str, PriorDayStats]:
    """Load prior-day baseline stats for ``day`` using canonical ``scan_agg JOIN daily_lag`` semantics."""
    lookback = max(spec.vol_lookback_days, spec.above_sma_days or 0)
    prev_day = day - timedelta(days=1)
    files = _collect_partition_files(lake_root, prev_day, prev_day, lookback, symbols)
    if not files:
        return {}

    file_strs = [str(f) for f in files]
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET enable_progress_bar = false;")
        escaped = ", ".join("'" + p.replace("'", "''") + "'" for p in file_strs)
        con.execute(
            f"CREATE TEMP VIEW ohlcv_raw AS "
            f"SELECT * FROM read_parquet([{escaped}], union_by_name=true)"
        )
        has_kind = _view_has_kind_column(con, "ohlcv_raw")
        ctes = build_intraday_feature_ctes(
            scan_time=spec.scan_time,
            vol_lookback_days=spec.vol_lookback_days,
            above_sma_days=spec.above_sma_days,
            source_table="ohlcv_raw",
            include_kind_filter=has_kind,
        )
        vol_lb = max(3, min(60, int(spec.vol_lookback_days)))
        sma_len = (
            max(5, min(200, int(spec.above_sma_days)))
            if spec.above_sma_days is not None
            else None
        )
        sma_expr = (
            f"avg(day_close) FILTER (WHERE rn_d <= {sma_len})"
            if sma_len is not None
            else "NULL::DOUBLE"
        )
        sql = f"""
        {ctes},
        hist_days AS (
            SELECT
                d.symbol,
                d.dt,
                d.day_close,
                s.vol_scan,
                row_number() OVER (PARTITION BY d.symbol ORDER BY d.dt DESC) AS rn_d
            FROM daily_ref d
            JOIN scan_agg s USING (symbol, dt)
            WHERE d.dt < ?
        )
        SELECT
            symbol,
            max(day_close) FILTER (WHERE rn_d = 1) AS prev_close,
            {sma_expr} AS prev_sma,
            avg(vol_scan) FILTER (WHERE rn_d <= {vol_lb}) AS avg_scan_vol,
            count(vol_scan) FILTER (WHERE rn_d <= {vol_lb})::INTEGER AS hist_vol_count
        FROM hist_days
        GROUP BY symbol
        HAVING max(day_close) FILTER (WHERE rn_d = 1) IS NOT NULL
           AND avg(vol_scan) FILTER (WHERE rn_d <= {vol_lb}) IS NOT NULL
        """
        stats: dict[str, PriorDayStats] = {}
        for sym, prev_close, prev_sma, avg_vol, cnt in con.execute(sql, [day]).fetchall():
            stats[str(sym)] = PriorDayStats(
                prev_close=_to_decimal(prev_close),
                prev_sma=_to_decimal(prev_sma) if prev_sma is not None else None,
                avg_scan_volume=_to_decimal(avg_vol),
                hist_vol_count=int(cnt),
            )
        return stats
    finally:
        con.close()


def select_intraday_watchlists(
    lake_root: Path,
    spec: SelectorSpec,
    start: date,
    end: date,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[date, DailyWatchlist]:
    """Select ranked intraday watchlists for each trading day in `[start, end]`.

    Reads only the monthly parquet partitions needed for `[start - lookback*2, end]`,
    accepts equity rows (`lower(kind) IN ('equity', 'eq')`), excludes indices,
    and delegates all filtering/ranking/tie-breaking to :func:`rank_intraday_candidates`.
    """
    if start > end:
        return {}

    lookback_days = max(spec.vol_lookback_days, spec.above_sma_days or 0)
    files = _collect_partition_files(lake_root, start, end, lookback_days, symbols)
    if not files:
        return {}

    file_strs = [str(f) for f in files]
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET enable_progress_bar = false;")
        escaped = ", ".join("'" + p.replace("'", "''") + "'" for p in file_strs)
        con.execute(
            f"CREATE TEMP VIEW ohlcv_raw AS "
            f"SELECT * FROM read_parquet([{escaped}], union_by_name=true)"
        )
        has_kind = _view_has_kind_column(con, "ohlcv_raw")

        ctes = build_intraday_feature_ctes(
            scan_time=spec.scan_time,
            vol_lookback_days=spec.vol_lookback_days,
            above_sma_days=spec.above_sma_days,
            source_table="ohlcv_raw",
            include_kind_filter=has_kind,
        )
        sql = f"""
        {ctes}
        SELECT
            symbol,
            dt,
            open_px,
            scan_px,
            hi_scan,
            lo_scan,
            prev_day_close,
            prev_sma,
            vol_scan::BIGINT AS scan_volume,
            avg_vol_scan,
            hist_vol_count::INTEGER AS hist_vol_count
        FROM scan_hist
        WHERE dt >= ? AND dt <= ?
          AND prev_day_close IS NOT NULL
          AND avg_vol_scan IS NOT NULL
        ORDER BY dt, symbol
        """
        rows = con.execute(sql, [start, end]).fetchall()
    finally:
        con.close()

    by_day: dict[date, list[IntradayCandidate]] = defaultdict(list)
    for (
        symbol,
        dt,
        open_px,
        scan_px,
        hi_scan,
        lo_scan,
        prev_day_close,
        prev_sma,
        scan_volume,
        avg_vol_scan,
        hist_vol_count,
    ) in rows:
        day_val = dt if isinstance(dt, date) else date.fromisoformat(str(dt))
        by_day[day_val].append(
            IntradayCandidate(
                symbol=str(symbol),
                day=day_val,
                open_px=_to_decimal(open_px),
                scan_px=_to_decimal(scan_px),
                hi_scan=_to_decimal(hi_scan),
                lo_scan=_to_decimal(lo_scan),
                prev_close=_to_decimal(prev_day_close),
                prev_sma=_to_decimal(prev_sma) if prev_sma is not None else None,
                scan_volume=int(scan_volume),
                avg_scan_volume=_to_decimal(avg_vol_scan),
                hist_vol_count=int(hist_vol_count),
            )
        )

    return {
        dt: rank_intraday_candidates(candidates, spec, day=dt)
        for dt, candidates in sorted(by_day.items())
    }


def build_candidates_from_bars(
    bars: Sequence[Candle],
    *,
    baseline: Mapping[str, PriorDayStats],
    day: date,
    scan_time: str,
) -> list[IntradayCandidate]:
    """Build :class:`IntradayCandidate` snapshots from incremental 1m bars up to ``scan_time``."""
    scan_t = _parse_scan_time(scan_time)
    grouped: dict[str, list[tuple[datetime, Candle]]] = defaultdict(list)

    for bar in bars:
        if not bar.closed:
            continue
        symbol = bar.instrument.symbol
        if symbol not in baseline:
            continue
        ts_ist = _to_ist_naive(bar.timestamp)
        bar_day = bar.session_date if bar.session_date is not None else ts_ist.date()
        if bar_day != day:
            continue
        bar_time = ts_ist.time()
        if not (_MARKET_OPEN <= bar_time <= scan_t and bar_time <= _MARKET_CLOSE):
            continue
        grouped[symbol].append((ts_ist, bar))

    candidates: list[IntradayCandidate] = []
    for symbol in sorted(grouped):
        ordered = [b for _, b in sorted(grouped[symbol], key=lambda item: item[0])]
        stats = baseline[symbol]
        candidates.append(
            IntradayCandidate(
                symbol=symbol,
                day=day,
                open_px=ordered[0].ohlc.open.value,
                scan_px=ordered[-1].ohlc.close.value,
                hi_scan=max(b.ohlc.high.value for b in ordered),
                lo_scan=min(b.ohlc.low.value for b in ordered),
                prev_close=stats.prev_close,
                prev_sma=stats.prev_sma,
                scan_volume=sum(int(b.volume.value) for b in ordered),
                avg_scan_volume=stats.avg_scan_volume,
                hist_vol_count=stats.hist_vol_count,
            )
        )
    return candidates


__all__ = [
    "PriorDayStats",
    "build_candidates_from_bars",
    "build_intraday_feature_ctes",
    "load_prior_day_stats",
    "select_intraday_watchlists",
]
