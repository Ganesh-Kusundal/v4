"""``POST /api/lake/query`` — guardrailed lake SQL behind core (spec 0007 P1).

Mirrors the bridge script's ``cmd_query_sql`` response contract exactly
(``ok``/``error``/``columns``/``rows``/``row_count``/``truncated``/
``point_in_time_safe``) so BFF callers switch transport without shape
changes. Execution goes through the same guardrailed ``QueryService`` the
bridge uses; this route only replaces the per-call subprocess spawn.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from tradex_interfaces.auth.deps import require_auth

router = APIRouter(prefix="/api/lake", tags=["lake"])


class LakeQueryRequest(BaseModel):
    sql: str = ""
    limit: int = 100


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
