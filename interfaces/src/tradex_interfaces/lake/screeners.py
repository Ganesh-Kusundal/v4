"""Whole-lake breadth and universe momentum screens."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from tradex_interfaces.lake import store

logger = logging.getLogger(__name__)


def run_breadth(dma: int, days: int) -> dict[str, Any]:
    months_needed = max(3, min(14, int(((dma * 1.7) + days * 2) / 28) + 2))
    recent_files, universe_count = store.recent_parquet_files(months_back=months_needed)
    expected_date_str, has_gap = store.gap_metadata(None)
    if not recent_files:
        return {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": universe_count,
            "data_max_date": None,
            "expected_last_closed_date": expected_date_str,
            "has_gap": True,
            "rows": [],
        }

    cat, svc = store.service_for_files(recent_files)
    from duck_analytics.query import QueryTimeoutError

    try:
        sql = f"""
        WITH daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                arg_max(close, timestamp) AS close
            FROM ohlcv_raw
            GROUP BY symbol, dt
        ),
        with_dma AS (
            SELECT
                symbol,
                dt,
                close,
                avg(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN {dma - 1} PRECEDING AND CURRENT ROW
                ) AS dma_val,
                lag(close) OVER (PARTITION BY symbol ORDER BY dt) AS prev_close,
                count(*) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS seen
            FROM daily
        )
        SELECT
            dt::VARCHAR AS date,
            count(*)::INTEGER AS total_symbols,
            sum(CASE WHEN close > dma_val THEN 1 ELSE 0 END)::INTEGER AS above_dma,
            round(
                100.0 * sum(CASE WHEN close > dma_val THEN 1 ELSE 0 END)
                / NULLIF(count(*), 0),
                2
            ) AS pct_above_dma,
            sum(CASE WHEN close > prev_close THEN 1 ELSE 0 END)::INTEGER AS advances,
            sum(CASE WHEN close < prev_close THEN 1 ELSE 0 END)::INTEGER AS declines
        FROM with_dma
        WHERE seen >= {dma}
        GROUP BY dt
        HAVING count(*) >= {max(50, universe_count // 4)}
        ORDER BY dt DESC
        LIMIT {days}
        """
        cur = svc.execute(
            sql,
            limit=store.LAKE_ROW_CAP,
            require_complete=True,
            include_fingerprint=False,
        )
        cols = cur.columns
        rows = [
            {col: store.json_safe(val) for col, val in zip(cols, row)}
            for row in cur.rows
        ]
        latest_full_date = rows[0]["date"] if rows else None
        latest_str = str(latest_full_date) if latest_full_date else None
        expected_date_str, has_gap = store.gap_metadata(latest_str)
        return {
            "ok": True,
            "source": "datalake",
            "dma": dma,
            "universe_count": universe_count,
            "data_max_date": latest_full_date,
            "latest_breadth_date": latest_full_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
            "rows": rows,
        }
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    finally:
        cat.close()


def latest_breadth() -> dict[str, Any] | None:
    """The latest session's breadth row, or ``None`` when there is none to show.

    Same window as the desk's breadth card, so both read one cached scan. A
    failed scan must not take the whole overview page down with it.
    """
    import duckdb

    dma, days = 20, 10
    try:
        rows = store.cached_lake_call(
            ("breadth", str(store.ohlcv_base_path()), dma, days),
            lambda: run_breadth(dma, days),
        ).get("rows") or []
    except (duckdb.Error, OSError, RuntimeError, ValueError):
        logger.warning("breadth scan failed", exc_info=True)
        return None
    return rows[0] if rows else None


def run_momentum(
    lookback: int,
    direction: str,
    limit: int,
    min_price: float,
    only_above_sma50: bool,
) -> dict[str, Any]:
    from duck_analytics.config import months_between
    from duck_analytics.query import QueryTimeoutError

    try:
        max_date_str, universe_count = store.latest_lake_date()
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    expected_date_str, has_gap = store.gap_metadata(max_date_str)
    if not max_date_str:
        return {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": universe_count,
            "data_max_date": None,
            "expected_last_closed_date": expected_date_str,
            "has_gap": True,
            "rows": [],
        }
    end_dt = datetime.fromisoformat(max_date_str)
    # Need ~1.6x calendar days + warmup for 50 SMA + lookback
    cal_days = max(int(lookback * 1.65) + 120, 220)
    start_dt = end_dt - timedelta(days=cal_days)
    cat, svc = store.make_query_service(months=months_between(start_dt.date(), end_dt.date()))
    try:
        min_year = start_dt.year
        start_iso = start_dt.date().isoformat()
        order_dir = "DESC" if direction == "strong" else "ASC"
        sma50_filter = "AND close > sma50" if only_above_sma50 else ""
        # A stock screen: the indices and the gold ETF stored for Market
        # Overview are not candidates (same rule as ``recent_parquet_files``).
        from tradex_market_data.paths import BENCHMARK_SYMBOLS

        benchmarks = ", ".join(f"'{name}'" for name in BENCHMARK_SYMBOLS)

        sql = f"""
        WITH daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                first(open ORDER BY timestamp) AS open,
                max(high) AS high,
                min(low) AS low,
                last(close ORDER BY timestamp) AS close,
                sum(volume) AS volume
            FROM ohlcv
            WHERE year >= {min_year} AND timestamp >= TIMESTAMP '{start_iso} 00:00:00'
              AND symbol NOT IN ({benchmarks})
            GROUP BY symbol, dt
        ),
        ind AS (
            SELECT
                symbol,
                dt,
                close,
                volume,
                avg(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS sma20,
                avg(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 49 PRECEDING AND CURRENT ROW
                ) AS sma50,
                avg(volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
                ) AS vol5,
                avg(volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS vol20,
                lag(close, 21) OVER (PARTITION BY symbol ORDER BY dt) AS close_21d,
                lag(close, {lookback}) OVER (
                    PARTITION BY symbol ORDER BY dt
                ) AS close_win,
                row_number() OVER (PARTITION BY symbol ORDER BY dt DESC) AS rn_desc,
                count(*) OVER (PARTITION BY symbol) AS bar_count
            FROM daily
        ),
        universe_eval AS (
            SELECT
                symbol,
                dt::VARCHAR AS last_date,
                round(close, 2) AS last_close,
                round(((close / NULLIF(close_21d, 0)) - 1.0) * 100.0, 2) AS ret_1m_pct,
                round(((close / NULLIF(close_win, 0)) - 1.0) * 100.0, 2) AS ret_window_pct,
                round(sma20, 2) AS sma20,
                round(sma50, 2) AS sma50,
                round(vol5 / NULLIF(vol20, 0), 2) AS vol_ratio,
                round(((close / NULLIF(sma50, 0)) - 1.0) * 100.0, 2) AS dist_sma50_pct,
                CASE
                    WHEN close > sma20 AND sma20 > sma50 THEN 'Bullish'
                    WHEN close < sma20 AND sma20 < sma50 THEN 'Bearish'
                    ELSE 'Neutral'
                END AS ma_regime,
                round(
                    0.50 * (((close / NULLIF(close_win, 0)) - 1.0) * 100.0)
                    + 0.30 * COALESCE(((close / NULLIF(close_21d, 0)) - 1.0) * 100.0, 0)
                    + 0.20 * COALESCE(((close / NULLIF(sma50, 0)) - 1.0) * 100.0, 0),
                    2
                ) AS momentum_score
            FROM ind
            WHERE rn_desc = 1
              AND bar_count >= {max(lookback + 1, 50)}
              AND close_win IS NOT NULL
        ),
        latest AS (
            SELECT *
            FROM universe_eval
            WHERE last_close >= {min_price}
              {sma50_filter.replace("close", "last_close")}
        ),
        stale_stats AS (
            SELECT
                count(*)::INTEGER AS evaluated_symbols,
                sum(
                    CASE WHEN last_date < '{expected_date_str}' THEN 1 ELSE 0 END
                ) AS stale_symbols_count,
                min(last_date) AS min_symbol_last_date
            FROM universe_eval
        )
        SELECT l.*, s.evaluated_symbols, s.stale_symbols_count, s.min_symbol_last_date
        FROM latest l
        CROSS JOIN stale_stats s
        ORDER BY l.momentum_score {order_dir}, l.symbol ASC
        LIMIT {limit}
        """

        res = svc.execute(sql, limit=limit, include_fingerprint=False)
        evaluated_symbols = 0
        stale_symbols_count = 0
        min_symbol_last_date: str | None = None
        rows: list[dict[str, Any]] = []
        for row in res.rows:
            rec = {col: store.json_safe(val) for col, val in zip(res.columns, row)}
            evaluated_symbols = int(rec.pop("evaluated_symbols", 0) or 0)
            stale_symbols_count = int(rec.pop("stale_symbols_count", 0) or 0)
            min_raw = rec.pop("min_symbol_last_date", None)
            if min_raw is not None:
                min_symbol_last_date = str(min_raw)
            rows.append(rec)

        any_gap = has_gap or stale_symbols_count > 0
        return {
            "ok": True,
            "source": "datalake",
            "direction": direction,
            "lookback_days": lookback,
            "universe_count": universe_count,
            "evaluated_symbols": evaluated_symbols,
            "stale_symbols_count": stale_symbols_count,
            "min_symbol_last_date": min_symbol_last_date,
            "data_max_date": max_date_str,
            "expected_last_closed_date": expected_date_str,
            "has_gap": any_gap,
            "rows": rows,
        }
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    finally:
        cat.close()
