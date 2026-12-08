"""``POST /api/lake/query`` — guardrailed lake SQL behind core (spec 0007 P1).

Mirrors the bridge script's ``cmd_query_sql`` response contract exactly
(``ok``/``error``/``columns``/``rows``/``row_count``/``truncated``/
``point_in_time_safe``) so BFF callers switch transport without shape
changes. Execution goes through the same guardrailed ``QueryService`` the
bridge uses; this route only replaces the per-call subprocess spawn.
"""

from __future__ import annotations

import asyncio
import glob
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from tradex_interfaces.auth.deps import require_auth

router = APIRouter(prefix="/api/lake", tags=["lake"])


class LakeQueryRequest(BaseModel):
    sql: str = ""
    limit: int = 100


class LakeBreadthRequest(BaseModel):
    dma: int = 50
    days: int = 10


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _ohlcv_base_path() -> Path:
    override = os.environ.get("TRADEX_DATALAKE_ROOT", "").strip()
    if override:
        return Path(override) / "ohlcv"
    return Path(__file__).resolve().parents[4] / "data" / "ohlcv"


def _make_query_service():
    from duck_analytics import AnalyticsConfig, DuckDBCatalog
    from duck_analytics.query import QueryService

    cfg = AnalyticsConfig(base_path=_ohlcv_base_path())
    cat = DuckDBCatalog(cfg)
    cat.connection.execute("SET enable_progress_bar = false;")
    return cat, QueryService(cat, cfg)


def _recent_parquet_files(months_back: int = 3) -> tuple[list[str], int]:
    ohlcv_dir = _ohlcv_base_path()
    existing_symbols = [
        p.name.split("=", 1)[1]
        for p in ohlcv_dir.glob("symbol=*")
        if p.is_dir() and "=" in p.name
    ]
    now = datetime.now()
    ym_pairs: list[tuple[int, int]] = []
    cur_y, cur_m = now.year, now.month
    for _ in range(max(1, months_back)):
        ym_pairs.append((cur_y, cur_m))
        cur_m -= 1
        if cur_m == 0:
            cur_m = 12
            cur_y -= 1
    files: list[str] = []
    for y, m in ym_pairs:
        pattern = str(ohlcv_dir / "symbol=*" / f"year={y}" / f"month={m:02d}" / "*.parquet")
        files.extend(glob.glob(pattern))
    return sorted(files), len(existing_symbols)


def _gap_metadata(max_date_str: str | None) -> tuple[str, bool]:
    from tradex_domain.market_calendar import NSE_HOLIDAYS_2026
    from tradex_market_data.sync_service import _last_closed

    expected_dt = _last_closed(datetime.now(), NSE_HOLIDAYS_2026)
    expected_date_str = expected_dt.date().isoformat()
    has_gap = max_date_str is None or max_date_str < expected_date_str
    return expected_date_str, has_gap


def _run_breadth(dma: int, days: int) -> dict[str, Any]:
    months_needed = max(3, min(14, int(((dma * 1.7) + days * 2) / 28) + 2))
    recent_files, universe_count = _recent_parquet_files(months_back=months_needed)
    expected_date_str, has_gap = _gap_metadata(None)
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

    con = duckdb.connect()
    try:
        con.execute("SET enable_progress_bar = false;")
        sql = f"""
        WITH daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                last(close ORDER BY timestamp) AS close
            FROM read_parquet(?, hive_partitioning=true)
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
                2,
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
        cur = con.execute(sql, [recent_files])
        cols = [d[0] for d in cur.description]
        rows = [
            {col: _json_safe(val) for col, val in zip(cols, row)}
            for row in cur.fetchall()
        ]
        latest_full_date = rows[0]["date"] if rows else None
        latest_str = str(latest_full_date) if latest_full_date else None
        expected_date_str, has_gap = _gap_metadata(latest_str)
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
    finally:
        con.close()


def _run_query(sql: str, limit: int) -> dict[str, Any]:
    from duck_analytics.query import QueryNotAllowedError

    cat, svc = _make_query_service()
    try:
        res = svc.execute(sql, limit=limit)
        return {
            "ok": True,
            "source": "datalake",
            "columns": list(res.columns),
            "rows": [[_json_safe(v) for v in row] for row in res.rows],
            "row_count": res.row_count,
            "truncated": res.truncated,
            "point_in_time_safe": res.point_in_time_safe,
        }
    except QueryNotAllowedError as exc:
        return {"ok": False, "error": "query_not_allowed", "detail": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "query_failed", "detail": str(exc)}
    finally:
        cat.close()


@router.post("/query", dependencies=[Depends(require_auth)])
async def lake_query(body: LakeQueryRequest) -> dict[str, Any]:
    sql = (body.sql or "").strip()
    if not sql:
        return {"ok": False, "error": "sql_required", "detail": "sql parameter is required"}
    limit = max(1, min(500, int(body.limit or 100)))
    return await asyncio.to_thread(_run_query, sql, limit)


@router.post("/breadth", dependencies=[Depends(require_auth)])
async def lake_breadth(body: LakeBreadthRequest) -> dict[str, Any]:
    dma = max(5, min(200, int(body.dma or 50)))
    days = max(1, min(60, int(body.days or 10)))
    return await asyncio.to_thread(_run_breadth, dma, days)
