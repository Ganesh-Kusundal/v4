"""``POST /api/lake/query`` — guardrailed lake SQL behind core (spec 0007 P1).

Mirrors the bridge script's ``cmd_query_sql`` response contract exactly
(``ok``/``error``/``columns``/``rows``/``row_count``/``truncated``/
``point_in_time_safe``) so BFF callers switch transport without shape
changes. Execution goes through the same guardrailed ``QueryService`` the
bridge uses; this route only replaces the per-call subprocess spawn.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from tradex_interfaces.contracts import (
    LakeBacktestIntradayScreenerResponse,
    LakeBreadthResponse,
    LakeDateRangeResponse,
    LakeGapSyncResponse,
    LakeGapSyncStatusResponse,
    LakeIntradayScreenerResponse,
    LakeMomentumResponse,
    LakeQueryResponse,
    LakeRunIntradayScreenerResponse,
    LakeSchemaResponse,
    LakeSymbolsResponse,
)
from tradex_interfaces.lake import intraday, intraday_backtest, queries, screeners, store

router = APIRouter(prefix="/api/lake", tags=["lake"])
logger = logging.getLogger(__name__)


class LakeQueryRequest(BaseModel):
    sql: str = ""
    limit: int = 100


class LakeBarsRequest(BaseModel):
    timeframe: str = "1d"
    start: str
    end: str
    symbols: list[str]
    limit: int = 5000


class LakeBreadthRequest(BaseModel):
    dma: int = 50
    days: int = 10


class LakeMomentumRequest(BaseModel):
    lookback_days: int = 63
    direction: str = "strong"
    limit: int = 15
    min_price: float = 20
    only_above_sma50: bool = False


class LakeIntradayScreenerRequest(BaseModel):
    limit: int = 60
    min_price: float = 20
    min_avg_volume: int = 50_000
    # Names become path globs, so no wildcard or separator characters.
    symbols: (
        list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._&-]+$")]] | None
    ) = Field(default=None, min_length=1, max_length=50)
    order_by: Literal["rank", "pace"] = "rank"


class LakeRunIntradayScreenerRequest(BaseModel):
    scan_time: str | None = None
    vol_lookback_days: int = 14
    above_sma_days: int | None = None
    gap_min_pct: float | None = None
    gap_max_pct: float | None = None
    pre_ret_min_pct: float | None = None
    pre_ret_max_pct: float | None = None
    rel_vol_min: float | None = None
    close_pos_min: float | None = None
    min_price: float = 50
    max_price: float | None = None
    direction: str = "long"
    rank_by: str = "rel_vol"
    max_picks: int = 15
    as_of_date: str = ""




class LakeBacktestIntradayScreenerRequest(BaseModel):
    scan_time: str | None = None
    entry_time: str | None = None
    exit_time: str | None = None
    lookback_days: int = 30
    vol_lookback_days: int = 14
    above_sma_days: int | None = None
    gap_min_pct: float | None = None
    gap_max_pct: float | None = None
    pre_ret_min_pct: float | None = None
    pre_ret_max_pct: float | None = None
    rel_vol_min: float | None = None
    close_pos_min: float | None = None
    min_price: float = 50
    max_price: float | None = None
    direction: str = "long"
    rank_by: str = "rel_vol"
    top_k_per_day: int = 5
    stop_loss_pct: float | None = None
    target_pct: float | None = None
    slippage_bps: float = 10


class LakeGapSyncRequest(BaseModel):
    symbols: list[str] | None = None
    lookback_days: int = 45
    budget_seconds: int = 900
    dry_run: bool = False
    wait: bool = True


#: Failure classes the lake runners report as ``{"ok": False, ...}`` and the
#: HTTP status each must ride instead of 200 (W1E T13). The payload shape is
#: preserved verbatim — only the status changes — so existing BFF/parity
#: consumers keep reading the same body. Unmapped failure classes are 500:
#: a failure with no name is a server fault, not a client one.
_FAILURE_STATUS: dict[str, int] = {
    "sql_required": 422,
    "query_not_allowed": 422,
    "invalid_sql": 422,
    "query_failed": 500,
    "invalid_rank_by": 422,
    "look_ahead_bias": 422,
    "invalid_window": 422,
    "unsupported_direction": 400,
    "empty_datalake": 404,
    "empty_scope": 404,
    "no_matching_existing_symbols": 404,
    "broker_unavailable": 503,
    "sync_locked": 409,
    "gap_sync_failed": 500,
}


def _lake_response(payload: Any) -> Any:
    if isinstance(payload, dict) and payload.get("ok") is False:
        status_code = _FAILURE_STATUS.get(str(payload.get("error")), 500)
        return JSONResponse(status_code=status_code, content=payload)
    return payload


def _run_gap_sync(args: dict[str, Any]) -> dict[str, Any]:
    """Bridge ``cmd_gap_sync`` contract behind the core lake door.

    Clamps, broker probe order and report fields are the contract the UI
    reads; they came from the retired bridge script and must not drift.
    """
    from tradex_config.env import load_env_file

    _env_file = Path(__file__).resolve().parents[4] / ".env.local"
    if _env_file.exists():
        load_env_file(_env_file)
    raw_symbols = args.get("symbols")
    symbols_filter = (
        [str(s) for s in raw_symbols if str(s).strip()]
        if isinstance(raw_symbols, list) and raw_symbols
        else None
    )
    lookback_days = max(1, min(90, int(args.get("lookback_days", 45) or 45)))
    budget_seconds = max(10, min(3600, int(args.get("budget_seconds", 900) or 900)))
    dry_run = bool(args.get("dry_run", False))

    instruments = store.discover_existing_instruments(symbols_filter)
    if not instruments:
        return {
            "ok": False,
            "error": "no_matching_existing_symbols",
            "synced_symbols": 0,
        }

    from tradex_domain.market_calendar import NSE_HOLIDAYS
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.sync_service import (
        SyncConfig,
        SyncLocked,
        SyncService,
        sync_lock,
    )

    end = store.now()
    start = end - timedelta(days=lookback_days)
    parquet_store = ParquetStorage(store.data_root())

    if dry_run:
        from tradex_brokers import PaperBroker

        broker = PaperBroker()
        svc = SyncService(
            broker,
            parquet_store,
            SyncConfig(
                timeframe="1m",
                batch_size=20,
                max_workers=4,
                budget_seconds=budget_seconds,
            ),
        )
        scan = svc.scan(instruments, start, end, holidays=NSE_HOLIDAYS)
        return {
            "ok": True,
            "dry_run": True,
            "existing_symbols_checked": len(instruments),
            "gapped_symbols_count": len(scan.gaps),
            "gapped_symbols_sample": [inst.symbol for inst, _ in scan.gaps[:20]],
            "window_start": start.date().isoformat(),
            "window_end": end.date().isoformat(),
        }

    from tradex_market_data.symbol_resolve import resolve_universe_symbols
    from tradex_runtime.live import build_broker_from_env

    broker = None
    broker_name = ""
    errors: list[str] = []
    for candidate in ("dhan", "upstox"):
        try:
            b = build_broker_from_env(candidate)
            b.connect()
            broker = b
            broker_name = candidate
            break
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")

    if broker is None:
        return {
            "ok": False,
            "error": "broker_unavailable",
            "detail": "; ".join(errors),
            "synced_symbols": 0,
        }

    resolved = resolve_universe_symbols(broker, instruments)
    active_instruments = resolved.ok or instruments
    quarantined_count = len(resolved.quarantine)
    renamed_count = len(resolved.renamed)

    svc = SyncService(
        broker,
        parquet_store,
        SyncConfig(
            timeframe="1m",
            batch_size=20,
            max_workers=4,
            budget_seconds=budget_seconds,
        ),
    )

    try:
        with sync_lock(store.data_root()):
            report = svc.converge(
                active_instruments, start, end, holidays=NSE_HOLIDAYS
            )
    except SyncLocked as exc:
        return {
            "ok": False,
            "error": "sync_locked",
            "detail": str(exc),
        }

    if getattr(report, "written", 0) > 0:
        store.invalidate_lake_cache()

    return {
        "ok": True,
        "dry_run": False,
        "broker": broker_name,
        "existing_symbols_checked": len(instruments),
        "resolved_symbols": len(active_instruments),
        "renamed_count": renamed_count,
        "quarantined_count": quarantined_count,
        "requested": report.requested,
        "fetched": report.fetched,
        "written": report.written,
        "converged": report.converged,
        "skipped_count": len(report.skipped),
        "failed_count": len(report.failed),
        "elapsed_s": round(report.elapsed_s, 2),
    }


_gap_sync_lock = threading.Lock()
_gap_sync_job: dict[str, Any] = {
    "status": "idle",
    "started_at": None,
    "finished_at": None,
    "last_report": None,
    "last_error": None,
}


def _gap_sync_status() -> dict[str, Any]:
    with _gap_sync_lock:
        return dict(_gap_sync_job)


def _reset_gap_sync_job_for_tests() -> None:
    with _gap_sync_lock:
        _gap_sync_job.update(
            status="idle", started_at=None, finished_at=None, last_report=None, last_error=None
        )


def _gap_sync_worker(args: dict[str, Any]) -> None:
    try:
        report = _run_gap_sync(args)
    except Exception as exc:  # converge failures settle as a failed job
        report = {"ok": False, "error": "gap_sync_failed", "detail": str(exc)}
    with _gap_sync_lock:
        _gap_sync_job["finished_at"] = store.now().isoformat()
        _gap_sync_job["last_report"] = report
        if report.get("ok") is True:
            _gap_sync_job["status"] = "completed"
            _gap_sync_job["last_error"] = None
        else:
            _gap_sync_job["status"] = "failed"
            _gap_sync_job["last_error"] = str(
                report.get("detail") or report.get("error") or "gap_sync_failed"
            )


@router.get("/schema", response_model=LakeSchemaResponse)
async def lake_schema(view: str = "ohlcv") -> Any:
    """Columns of a lake view: ``ohlcv`` (session bars) or ``ohlcv_raw`` (everything stored)."""
    return _lake_response(
        await asyncio.to_thread(
            store.cached_lake_call,
            ("schema", str(store.ohlcv_base_path()), view),
            lambda: queries.run_schema(view),
        )
    )


@router.get("/symbols", response_model=LakeSymbolsResponse)
async def lake_symbols() -> Any:
    """Every symbol the lake holds."""
    return _lake_response(await asyncio.to_thread(queries.run_symbols))


@router.get("/date-range/{symbol}", response_model=LakeDateRangeResponse)
async def lake_date_range(symbol: str) -> Any:
    """First and last stored bar for one symbol."""
    return _lake_response(await asyncio.to_thread(queries.run_date_range, symbol.strip().upper()))


@router.post("/bars", response_model=LakeQueryResponse)
async def lake_bars(body: LakeBarsRequest) -> Any:
    """OHLCV bars for up to 50 symbols, rolled up from 1-minute bars to ``timeframe``."""
    return _lake_response(await asyncio.to_thread(queries.run_bars, body))


@router.post(
    "/query",
    response_model=LakeQueryResponse,
)
async def lake_query(body: LakeQueryRequest) -> Any:
    sql = (body.sql or "").strip()
    if not sql:
        return _lake_response(
            {"ok": False, "error": "sql_required", "detail": "sql parameter is required"}
        )
    limit = max(1, min(500, int(body.limit or 100)))
    return _lake_response(await asyncio.to_thread(queries.run_query, sql, limit))


@router.post(
    "/breadth",
    response_model=LakeBreadthResponse,
)
async def lake_breadth(body: LakeBreadthRequest) -> Any:
    dma = max(5, min(200, int(body.dma or 50)))
    days = max(1, min(60, int(body.days or 10)))
    return _lake_response(
        await asyncio.to_thread(
            store.cached_lake_call,
            ("breadth", str(store.ohlcv_base_path()), dma, days),
            lambda: screeners.run_breadth(dma, days),
        )
    )


@router.post(
    "/momentum",
    response_model=LakeMomentumResponse,
)
async def lake_momentum(body: LakeMomentumRequest) -> Any:
    lookback = max(10, min(252, int(body.lookback_days or 63)))
    direction = str(body.direction or "strong").lower()
    if direction not in ("strong", "weak"):
        direction = "strong"
    limit = max(1, min(50, int(body.limit or 15)))
    min_price = max(0.0, float(body.min_price or 20))
    only_above_sma50 = bool(body.only_above_sma50)
    return _lake_response(
        await asyncio.to_thread(
            screeners.run_momentum, lookback, direction, limit, min_price, only_above_sma50
        )
    )


@router.post(
    "/intraday-screener",
    response_model=LakeIntradayScreenerResponse,
)
async def lake_intraday_screener(
    body: LakeIntradayScreenerRequest, request: Request
) -> Any:
    limit = max(5, min(500, int(body.limit or 60)))
    min_price = max(5.0, float(body.min_price or 20))
    min_avg_volume = max(1_000, int(body.min_avg_volume or 50_000))
    symbols = sorted({s.upper() for s in body.symbols}) if body.symbols else None

    result = await asyncio.to_thread(
        store.cached_lake_call,
        (
            "intraday_screener",
            str(store.ohlcv_base_path()),
            limit,
            min_price,
            min_avg_volume,
            tuple(symbols or ()),
            body.order_by,
        ),
        lambda: intraday.run_intraday_screener(
            limit,
            min_price,
            min_avg_volume,
            symbols=symbols,
            order_by=body.order_by,
        ),
    )
    # Outside the cache: quotes move while the lake result is held.
    if rows := result.get("rows"):
        try:
            result["rows"] = await asyncio.wait_for(
                asyncio.to_thread(
                    intraday.apply_official_change,
                    rows,
                    getattr(request.app.state, "quotes", None),
                ),
                intraday.OFFICIAL_CHANGE_TIMEOUT_S,
            )
        except TimeoutError:
            # The thread runs on, so its quotes are ready for the next request.
            logger.warning("official close is slow; answering from the stored bars")
            result["rows"] = intraday.with_official_change(rows, {}, store.now().date())
    return _lake_response(result)


@router.post(
    "/intraday-screener/run",
    response_model=LakeRunIntradayScreenerResponse,
)
async def lake_run_intraday_screener(
    body: LakeRunIntradayScreenerRequest,
) -> Any:
    return _lake_response(
        await asyncio.to_thread(
            intraday.run_intraday_screener_run, body.model_dump(exclude_none=True)
        )
    )


@router.post(
    "/intraday-screener/backtest",
    response_model=LakeBacktestIntradayScreenerResponse,
)
async def lake_backtest_intraday_screener(
    body: LakeBacktestIntradayScreenerRequest,
) -> Any:
    return _lake_response(
        await asyncio.to_thread(
            intraday_backtest.run_intraday_screener_backtest, body.model_dump(exclude_none=True)
        )
    )




@router.post(
    "/gap-sync",
    response_model=LakeGapSyncResponse,
    response_model_exclude_none=True,
)
async def lake_gap_sync(body: LakeGapSyncRequest) -> Any:
    args: dict[str, Any] = {
        "symbols": body.symbols,
        "lookback_days": body.lookback_days,
        "budget_seconds": body.budget_seconds,
        "dry_run": body.dry_run,
    }
    # Dry runs and waits run inline so the caller gets the exact bridge
    # report synchronously. A bare start schedules the converge on a
    # daemon thread and answers immediately; the BFF polls status.
    if body.dry_run or body.wait:
        report = await asyncio.to_thread(_run_gap_sync, args)
        with _gap_sync_lock:
            _gap_sync_job["last_report"] = report
            if report.get("ok") is True:
                _gap_sync_job["status"] = "completed"
                _gap_sync_job["last_error"] = None
            else:
                _gap_sync_job["status"] = "failed"
                _gap_sync_job["last_error"] = str(
                    report.get("detail") or report.get("error") or "gap_sync_failed"
                )
        return _lake_response(report)
    with _gap_sync_lock:
        if _gap_sync_job["status"] == "running":
            return {
                "started": False,
                "already_running": True,
                "gap_sync_status": dict(_gap_sync_job),
            }
        _gap_sync_job.update(
            status="running",
            started_at=store.now().isoformat(),
            finished_at=None,
            last_error=None,
        )
        status = dict(_gap_sync_job)
    threading.Thread(target=_gap_sync_worker, args=(args,), daemon=True).start()
    return {"started": True, "already_running": False, "gap_sync_status": status}


@router.get(
    "/gap-sync/status",
    response_model=LakeGapSyncStatusResponse,
)
async def lake_gap_sync_status() -> LakeGapSyncStatusResponse:
    return LakeGapSyncStatusResponse(gap_sync_status=_gap_sync_status())
