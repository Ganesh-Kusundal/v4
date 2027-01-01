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

import time as _time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
from tradex_domain.market import Candle
from tradex_domain.selector import (
    DailyWatchlist,
    IntradayCandidate,
    SelectorSpec,
    rank_intraday_candidates,
)
from tradex_domain.timezones import IST_ZONE

from tradex_market_data.live_delta import LiveDeltaStore

_MARKET_OPEN = time(9, 15, 0)
_MARKET_CLOSE = time(15, 30, 0)
# `before_scan` candidates take the day open from a bar in 09:15..09:20, or are dropped.
_LAST_OPEN_BAR = time(9, 20, 0)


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
    before_scan: bool = False,
) -> str:
    """Return canonical DuckDB CTEs (`raw_bars` .. `scan_hist`) for intraday selection.

    Strictly causal: `daily_lag` uses `ROWS BETWEEN ... AND 1 PRECEDING` and
    `scan_agg` filters `tm <= TIME '{scan_time}:00'`, or strictly before it
    with ``before_scan``.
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

    scan_op = "<" if before_scan else "<="
    open_filter = f" FILTER (WHERE tm <= TIME '{_LAST_OPEN_BAR}')" if before_scan else ""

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
                first(open ORDER BY timestamp){open_filter} AS open_px,
                max(high) AS hi_scan,
                min(low) AS lo_scan,
                last(close ORDER BY timestamp) AS scan_px,
                sum(volume) AS vol_scan,
                count(*) AS bars_scan
            FROM raw_bars
            WHERE tm {scan_op} TIME '{scan_time}:00'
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
                s.bars_scan,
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


def _is_live_delta_file(path: str | Path) -> bool:
    return "ohlcv_live" in Path(path).parts


def _collect_partition_files(
    lake_root: Path,
    start: date,
    end: date,
    lookback_days: int,
    symbols: Sequence[str] | None,
) -> list[Path]:
    ohlcv_dir = lake_root / "ohlcv" if (lake_root / "ohlcv").is_dir() else lake_root
    data_root = ohlcv_dir.parent if ohlcv_dir.name == "ohlcv" else lake_root
    history_start = start - timedelta(days=lookback_days * 2)
    files: list[Path] = []
    if ohlcv_dir.is_dir():
        ym_pairs = _month_pairs(history_start, end)
        if symbols is not None:
            symbol_dirs = [ohlcv_dir / f"symbol={sym}" for sym in symbols]
        else:
            symbol_dirs = sorted(p for p in ohlcv_dir.glob("symbol=*") if p.is_dir())

        for sym_dir in symbol_dirs:
            if not sym_dir.is_dir():
                continue
            for year, month in ym_pairs:
                candidate = sym_dir / f"year={year}" / f"month={month:02d}" / "data.parquet"
                if candidate.is_file():
                    files.append(candidate)

    live_files = LiveDeltaStore(data_root).delta_files(history_start, end)
    if live_files:
        files.extend(live_files)
    return sorted(files)


def _open_read_connection(threads: int = 4) -> duckdb.DuckDBPyConnection:
    """Open an in-memory DuckDB connection capped for bounded read queries."""
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            f"SET enable_progress_bar = false; "
            f"SET threads = {max(1, int(threads))}; "
            f"SET autoinstall_known_extensions = false; "
            f"SET autoload_known_extensions = false;"
        )
    except Exception:
        con.close()
        raise
    return con


def _is_transient_parquet_error(exc: BaseException) -> bool:
    """Return True for torn-read or unlinked-file Parquet errors during compaction."""
    if isinstance(exc, duckdb.IOException):
        return True
    if isinstance(exc, duckdb.Error):
        msg = str(exc)
        return "TProtocolException" in msg or "don't know what type" in msg
    return False


def _execute_with_replace_retry[T](
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    delay_s: float = 0.05,
) -> T:
    """Retry transient Parquet torn-read errors with a brief delay between attempts."""
    max_attempts = max(1, int(attempts))
    for _ in range(max_attempts - 1):
        try:
            return fn()
        except BaseException as exc:
            if not _is_transient_parquet_error(exc):
                raise
            _time.sleep(delay_s)
    return fn()


def _view_has_kind_column(con: duckdb.DuckDBPyConnection, table_name: str = "ohlcv_raw") -> bool:
    rows = con.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall()
    return any(str(row[0]).lower() == "kind" for row in rows)


def _quote_sql_list(values: Sequence[str]) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


def _create_ohlcv_raw_view(
    con: duckdb.DuckDBPyConnection,
    file_strs: Sequence[str],
    *,
    symbols: Sequence[str] | None = None,
) -> bool:
    cold_strs = [p for p in file_strs if not _is_live_delta_file(p)]
    live_strs = [p for p in file_strs if _is_live_delta_file(p)]
    symbol_where = f" WHERE symbol IN ({_quote_sql_list(symbols)})" if symbols else ""

    if not live_strs:
        escaped = _quote_sql_list(file_strs)
        con.execute(
            f"CREATE TEMP VIEW ohlcv_raw AS "
            f"SELECT * FROM read_parquet([{escaped}], union_by_name=true, hive_partitioning=false)"
            f"{symbol_where}"
        )
    elif not cold_strs:
        live_escaped = _quote_sql_list(live_strs)
        con.execute(
            "CREATE TEMP VIEW ohlcv_raw AS "
            f"SELECT * FROM read_parquet([{live_escaped}], "
            f"union_by_name=true, hive_partitioning=false){symbol_where}"
        )
    else:
        cold_escaped = _quote_sql_list(cold_strs)
        live_escaped = _quote_sql_list(live_strs)
        con.execute(
            "CREATE TEMP VIEW ohlcv_raw AS "
            "SELECT * EXCLUDE (_src) FROM ("
            f"SELECT *, 0 AS _src FROM read_parquet([{cold_escaped}], "
            "union_by_name=true, hive_partitioning=false) "
            "UNION ALL BY NAME "
            f"SELECT *, 1 AS _src FROM read_parquet([{live_escaped}], "
            "union_by_name=true, hive_partitioning=false)"
            f"){symbol_where} "
            "QUALIFY row_number() OVER ("
            "PARTITION BY symbol, timeframe, timestamp ORDER BY _src DESC"
            ") = 1"
        )
    return _view_has_kind_column(con, "ohlcv_raw")


def load_prior_day_stats(
    lake_root: Path,
    spec: SelectorSpec,
    day: date,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[str, PriorDayStats]:
    """Load prior-day baseline stats for ``day`` with ``scan_agg JOIN daily_lag`` semantics."""
    if symbols is not None and len(symbols) == 0:
        return {}
    lookback = max(spec.vol_lookback_days, spec.above_sma_days or 0)
    prev_day = day - timedelta(days=1)

    def _query() -> list[tuple[object, ...]]:
        files = _collect_partition_files(lake_root, prev_day, prev_day, lookback, symbols)
        if not files:
            return []
        file_strs = [str(f) for f in files]
        with _open_read_connection(threads=4) as con:
            has_kind = _create_ohlcv_raw_view(con, file_strs, symbols=symbols)
            ctes = build_intraday_feature_ctes(
                scan_time=spec.scan_time,
                vol_lookback_days=spec.vol_lookback_days,
                above_sma_days=spec.above_sma_days,
                source_table="ohlcv_raw",
                include_kind_filter=has_kind,
                before_scan=spec.before_scan_only,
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
            return con.execute(sql, [day]).fetchall()

    stats: dict[str, PriorDayStats] = {}
    for sym, prev_close, prev_sma, avg_vol, cnt in _execute_with_replace_retry(_query):
        stats[str(sym)] = PriorDayStats(
            prev_close=_to_decimal(prev_close),
            prev_sma=_to_decimal(prev_sma) if prev_sma is not None else None,
            avg_scan_volume=_to_decimal(avg_vol),
            hist_vol_count=int(cnt),
        )
    return stats


def stored_trading_days(lake_root: Path) -> list[date]:
    """Trading days the lake holds, oldest first.

    shortcut: read from the five symbols with the longest history, so a day none
    of them has is missed; read every symbol if that ever matters (7.6 s).
    """
    symbols = sorted(
        (lake_root / "ohlcv").glob("symbol=*"),
        key=lambda p: (-len(list(p.glob("year=*"))), p.name),
    )[:5]
    files = [str(f) for s in symbols for f in s.glob("year=*/month=*/*.parquet")]
    if not files:
        return []

    def _query() -> list[tuple[object, ...]]:
        with _open_read_connection(threads=4) as con:
            return con.execute(
                "SELECT DISTINCT CAST(timestamp AS DATE) AS day "
                "FROM read_parquet(?, union_by_name=true, hive_partitioning=false) ORDER BY day",
                [files],
            ).fetchall()

    return [row[0] for row in _execute_with_replace_retry(_query)]


def scan_coverage(lake_root: Path, day: date, scan_time: str) -> tuple[int, int]:
    """``(ready, expected)`` stocks for a scan of *day*, for a lake still being written.

    Expected: those with bars on the last stored day before *day*. Ready: those
    of them whose bar of the minute before ``scan_time`` is stored too.
    """
    last_bar = datetime.combine(day, _parse_scan_time(scan_time)) - timedelta(minutes=1)

    def _query() -> tuple[object, ...] | None:
        files = _collect_partition_files(lake_root, day, day, 10, None)
        if not files:
            return None
        file_strs = [str(f) for f in files]
        with _open_read_connection(threads=4) as con:
            return con.execute(
                """
                WITH bars AS (
                    SELECT symbol, timestamp
                    FROM read_parquet(?, union_by_name=true, hive_partitioning=false)
                    WHERE lower(kind) IN ('equity', 'eq')
                ),
                expected AS (
                    SELECT DISTINCT symbol FROM bars WHERE CAST(timestamp AS DATE) = (
                        SELECT max(CAST(timestamp AS DATE)) FROM bars WHERE timestamp < ?
                    )
                )
                SELECT count(*) FILTER (WHERE symbol IN (
                    SELECT symbol FROM bars WHERE timestamp = ?
                )), count(*) FROM expected
                """,
                [file_strs, datetime.combine(day, time.min), last_bar],
            ).fetchone()

    row = _execute_with_replace_retry(_query)
    return (int(row[0]), int(row[1])) if row else (0, 0)


def load_intraday_candidates(
    lake_root: Path,
    spec: SelectorSpec,
    start: date,
    end: date,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[date, list[IntradayCandidate]]:
    """Load unranked candidates for each trading day in `[start, end]`.

    Reads only the monthly parquet partitions needed for `[start - lookback*2, end]`,
    accepts equity rows (`lower(kind) IN ('equity', 'eq')`) and excludes indices.
    """
    if start > end or (symbols is not None and len(symbols) == 0):
        return {}

    lookback_days = max(spec.vol_lookback_days, spec.above_sma_days or 0)

    def _query() -> list[tuple[object, ...]]:
        files = _collect_partition_files(lake_root, start, end, lookback_days, symbols)
        if not files:
            return []
        file_strs = [str(f) for f in files]
        with _open_read_connection(threads=4) as con:
            has_kind = _create_ohlcv_raw_view(con, file_strs, symbols=symbols)

            ctes = build_intraday_feature_ctes(
                scan_time=spec.scan_time,
                vol_lookback_days=spec.vol_lookback_days,
                above_sma_days=spec.above_sma_days,
                source_table="ohlcv_raw",
                include_kind_filter=has_kind,
                before_scan=spec.before_scan_only,
            )
            history_filter = (
                "open_px IS NOT NULL"
                if spec.before_scan_only
                else "prev_day_close IS NOT NULL AND avg_vol_scan IS NOT NULL"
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
                hist_vol_count::INTEGER AS hist_vol_count,
                bars_scan::INTEGER AS scan_bars
            FROM scan_hist
            WHERE dt >= ? AND dt <= ?
              AND {history_filter}
            ORDER BY dt, symbol
            """
            return con.execute(sql, [start, end]).fetchall()

    rows = _execute_with_replace_retry(_query)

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
        scan_bars,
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
                prev_close=_to_decimal(prev_day_close or 0),
                prev_sma=_to_decimal(prev_sma) if prev_sma is not None else None,
                scan_volume=int(scan_volume),
                avg_scan_volume=_to_decimal(avg_vol_scan or 0),
                hist_vol_count=int(hist_vol_count),
                scan_bars=int(scan_bars),
            )
        )

    return dict(sorted(by_day.items()))


def select_intraday_watchlists(
    lake_root: Path,
    spec: SelectorSpec,
    start: date,
    end: date,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[date, DailyWatchlist]:
    """Rank :func:`load_intraday_candidates` for each trading day in `[start, end]`.

    All filtering/ranking/tie-breaking is :func:`rank_intraday_candidates`.
    """
    by_day = load_intraday_candidates(lake_root, spec, start, end, symbols=symbols)
    return {
        dt: rank_intraday_candidates(candidates, spec, day=dt)
        for dt, candidates in by_day.items()
    }


def build_candidates_from_bars(
    bars: Sequence[Candle],
    *,
    baseline: Mapping[str, PriorDayStats],
    day: date,
    scan_time: str,
    before_scan: bool = False,
) -> list[IntradayCandidate]:
    """Build :class:`IntradayCandidate` snapshots from incremental 1m bars up to ``scan_time``.

    ``before_scan`` (pass ``spec.before_scan_only``) stops strictly before
    ``scan_time`` and does not need a baseline entry per symbol.
    """
    scan_t = _parse_scan_time(scan_time)
    grouped: dict[str, list[tuple[datetime, Candle]]] = defaultdict(list)

    for bar in bars:
        if not bar.closed:
            continue
        symbol = bar.instrument.symbol
        if symbol not in baseline and not before_scan:
            continue
        ts_ist = _to_ist_naive(bar.timestamp)
        bar_day = bar.session_date if bar.session_date is not None else ts_ist.date()
        if bar_day != day:
            continue
        bar_time = ts_ist.time()
        if not (_MARKET_OPEN <= bar_time <= scan_t and bar_time <= _MARKET_CLOSE):
            continue
        if before_scan and bar_time >= scan_t:
            continue
        grouped[symbol].append((ts_ist, bar))

    candidates: list[IntradayCandidate] = []
    for symbol in sorted(grouped):
        timed = sorted(grouped[symbol], key=lambda item: item[0])
        if before_scan and timed[0][0].time() > _LAST_OPEN_BAR:
            continue
        ordered = [b for _, b in timed]
        stats = baseline.get(symbol) or PriorDayStats(Decimal(0), None, Decimal(0), 0)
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
                scan_bars=len(ordered),
            )
        )
    return candidates


__all__ = [
    "PriorDayStats",
    "build_candidates_from_bars",
    "build_intraday_feature_ctes",
    "load_intraday_candidates",
    "load_prior_day_stats",
    "scan_coverage",
    "select_intraday_watchlists",
    "stored_trading_days",
]
