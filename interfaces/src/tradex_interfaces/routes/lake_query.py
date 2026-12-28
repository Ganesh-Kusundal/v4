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
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from tradex_market_data.cache import SingleFlight, TTLCache, cached_call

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


def _load_env_local() -> None:
    """Load ``<repo>/.env.local`` without overwriting exported env vars.

    The bridge loaded this file at process start; the core route does the
    same so broker credentials configured there resolve identically. File
    values are only ever read, never logged.
    """
    env_file = Path(__file__).resolve().parents[4] / ".env.local"
    if not env_file.exists():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = val


def _discover_existing_instruments(symbols_filter: list[str] | None) -> list:
    from tradex_domain.instruments import Equity
    from tradex_domain.universe import load_universe

    ohlcv_dir = _ohlcv_base_path()
    existing_names = sorted(
        p.name.split("=", 1)[1].upper()
        for p in ohlcv_dir.glob("symbol=*")
        if p.is_dir() and "=" in p.name
    )
    if symbols_filter:
        wanted = {s.strip().upper() for s in symbols_filter if s.strip()}
        existing_set = set(existing_names)
        target_names = sorted(wanted & existing_set)
    else:
        target_names = existing_names

    universe_by_sym: dict[str, Any] = {}
    try:
        for inst in load_universe("nifty500"):
            universe_by_sym[inst.symbol.upper()] = inst
    except Exception:
        universe_by_sym = {}

    return [universe_by_sym.get(sym) or Equity.of("NSE", sym) for sym in target_names]


def _data_root() -> Path:
    override = os.environ.get("TRADEX_DATALAKE_ROOT", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[4] / "data"


def _run_gap_sync(args: dict[str, Any]) -> dict[str, Any]:
    """Bridge ``cmd_gap_sync`` contract behind the core lake door.

    Clamps, broker probe order and report fields are the contract the UI
    reads; they came from the retired bridge script and must not drift.
    """
    _load_env_local()
    raw_symbols = args.get("symbols")
    symbols_filter = (
        [str(s) for s in raw_symbols if str(s).strip()]
        if isinstance(raw_symbols, list) and raw_symbols
        else None
    )
    lookback_days = max(1, min(90, int(args.get("lookback_days", 45) or 45)))
    budget_seconds = max(10, min(3600, int(args.get("budget_seconds", 900) or 900)))
    dry_run = bool(args.get("dry_run", False))

    instruments = _discover_existing_instruments(symbols_filter)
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

    end = datetime.now()
    start = end - timedelta(days=lookback_days)
    store = ParquetStorage(_data_root())

    if dry_run:
        from tradex_brokers import PaperBroker

        broker = PaperBroker()
        svc = SyncService(
            broker,
            store,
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
        store,
        SyncConfig(
            timeframe="1m",
            batch_size=20,
            max_workers=4,
            budget_seconds=budget_seconds,
        ),
    )

    try:
        with sync_lock(_data_root()):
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
        _invalidate_lake_cache()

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
        _gap_sync_job["finished_at"] = datetime.now().isoformat()
        _gap_sync_job["last_report"] = report
        if report.get("ok") is True:
            _gap_sync_job["status"] = "completed"
            _gap_sync_job["last_error"] = None
        else:
            _gap_sync_job["status"] = "failed"
            _gap_sync_job["last_error"] = str(
                report.get("detail") or report.get("error") or "gap_sync_failed"
            )


_LAKE_CACHE_TTL_S = 300.0
_LAKE_CACHE_MAXSIZE = 256

_lake_result_cache = TTLCache(maxsize=_LAKE_CACHE_MAXSIZE)
_lake_flights = SingleFlight()


def _invalidate_lake_cache() -> None:
    _lake_result_cache.clear()


def _mark_lake_cache_stale() -> None:
    """After a live-sync write: serve what is cached while it is recomputed."""
    _lake_result_cache.mark_stale(time.monotonic())


def _cached_lake_call(
    key: tuple[Any, ...],
    fn: Callable[[], dict[str, Any]],
    ttl_seconds: float = _LAKE_CACHE_TTL_S,
) -> dict[str, Any]:
    result = cached_call(
        _lake_result_cache,
        _lake_flights,
        key,
        fn,
        ttl_seconds,
        keep=lambda value: isinstance(value, dict) and value.get("ok") is True,
    )
    return dict(result) if isinstance(result, dict) else result


def _make_query_service(
    symbols: tuple[str, ...] = (), months: tuple[tuple[int, int], ...] = ()
):
    """A query service over the lake, or over only ``symbols``/``months`` of it.

    Scope it whenever the caller knows what it reads: the unscoped views list
    every file in the lake before a filter can prune them (seconds per query),
    while a scoped one names the partitions and answers in a fraction of that.
    Raises ``FileNotFoundError`` when the scope holds no partition at all.
    """
    from duck_analytics import AnalyticsConfig, DuckDBCatalog
    from duck_analytics.query import QueryService

    cfg = AnalyticsConfig(base_path=_ohlcv_base_path(), symbols=symbols, months=months)
    cat = DuckDBCatalog(cfg)
    cat.connection.execute("SET enable_progress_bar = false;")
    cat.connection.execute("SET threads TO 4;")
    return cat, QueryService(cat, cfg)


def _lake_universe_symbols() -> list[str]:
    """Every stock ``symbol=*`` partition on disk, sorted (benchmarks left out).

    One definition serves both the denominator the coverage floor divides by and
    the member set the ``coverage`` statement enumerates, so the two cannot drift
    into describing different universes. It is a directory listing, not a dated
    membership source — which is exactly why the coverage policy shipped beside
    it says ``exploratory_named_subset``.
    """
    from tradex_market_data.paths import BENCHMARK_SYMBOLS

    ohlcv_dir = _ohlcv_base_path()
    return sorted(
        name
        for p in ohlcv_dir.glob("symbol=*")
        if p.is_dir() and "=" in p.name
        and (name := p.name.split("=", 1)[1]) not in BENCHMARK_SYMBOLS
    )


def _recent_parquet_files(
    months_back: int = 3, symbols: list[str] | None = None
) -> tuple[list[str], int]:
    ohlcv_dir = _ohlcv_base_path()
    existing_symbols = _lake_universe_symbols()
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
    sym_globs = [f"symbol={s}" for s in symbols] if symbols else ["symbol=*"]
    for sym_glob in sym_globs:
        for y, m in ym_pairs:
            pattern = str(
                # data.parquet only: the one file the query service reads.
                ohlcv_dir / sym_glob / f"year={y}" / f"month={m:02d}" / "data.parquet"
            )
            files.extend(glob.glob(pattern))
    if not symbols:
        # A whole-lake scan is a scan of the stock universe: indices and the
        # gold ETF stored for Market Overview would count as advancers,
        # movers and screener rows. A caller that names symbols gets them.
        from tradex_market_data.paths import BENCHMARK_SYMBOLS

        skip = tuple(f"{os.sep}symbol={b}{os.sep}" for b in BENCHMARK_SYMBOLS)
        files = [f for f in files if not any(part in f for part in skip)]
    return sorted(files), len(existing_symbols)


#: The service's hard row cap. Every lake_query statement asks for it together
#: with ``require_complete``, so a result that would not fit raises instead of
#: silently dropping rows and changing a ranking.
_LAKE_ROW_CAP = 50_000
_PARTITION = re.compile(r"symbol=([^/\\]+)[/\\]year=(\d+)[/\\]month=(\d+)")


def _service_for_files(files: list[str]):
    """A query service over the partitions ``_recent_parquet_files`` chose."""
    scope = [m.groups() for f in files if (m := _PARTITION.search(f))]
    return _make_query_service(
        symbols=tuple(sorted({s for s, _, _ in scope})),
        months=tuple(sorted({(int(y), int(mo)) for _, y, mo in scope})),
    )


def _gap_metadata(max_date_str: str | None) -> tuple[str, bool]:
    from tradex_domain.market_calendar import NSE_HOLIDAYS
    from tradex_market_data.sync_service import last_closed

    expected_dt = last_closed(datetime.now(), NSE_HOLIDAYS)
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

    cat, svc = _service_for_files(recent_files)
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
        cur = svc.execute(sql, limit=_LAKE_ROW_CAP, require_complete=True)
        cols = cur.columns
        rows = [
            {col: _json_safe(val) for col, val in zip(cols, row)}
            for row in cur.rows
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
        cat.close()


def _parse_hhmm(raw: Any, default: str) -> str:
    text = str(raw if raw is not None else default).strip()
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?", text)
    if not m:
        raise ValueError(f"Invalid IST time '{text}'; expected HH:MM (09:15..15:30)")
    hh, mm = int(m.group(1)), int(m.group(2))
    mins = hh * 60 + mm
    if mins < 9 * 60 + 15 or mins > 15 * 60 + 30:
        raise ValueError(f"Time '{text}' outside NSE session 09:15..15:30")
    return f"{hh:02d}:{mm:02d}"


_RANK_COLUMNS = {"rel_vol": "rel_vol", "pre_ret": "pre_ret_pct", "gap_pct": "gap_pct"}


def _invalid_rank_by(rank_by: str) -> dict[str, Any] | None:
    if rank_by in _RANK_COLUMNS:
        return None
    return {
        "ok": False,
        "error": "invalid_rank_by",
        "detail": f"rank_by {rank_by!r} must be one of {sorted(_RANK_COLUMNS)}.",
    }


def _build_intraday_screener_ctes(
    *,
    scan_time: str,
    vol_lookback_days: int,
    above_sma_days: int | None,
    gap_min_pct: float | None,
    gap_max_pct: float | None,
    pre_ret_min_pct: float | None,
    pre_ret_max_pct: float | None,
    rel_vol_min: float | None,
    close_pos_min: float | None,
    min_price: float,
    max_price: float | None,
    direction: str,
    rank_by: str,
) -> str:
    sma_len = max(5, min(200, int(above_sma_days))) if above_sma_days else 20
    vol_lb = max(3, min(60, int(vol_lookback_days)))
    filters = [
        "prev_close > 0",
        "open_px > 0",
        f"scan_px >= {float(min_price)}",
    ]
    if max_price is not None:
        filters.append(f"scan_px <= {float(max_price)}")
    if gap_min_pct is not None:
        filters.append(f"gap_pct >= {float(gap_min_pct)}")
    if gap_max_pct is not None:
        filters.append(f"gap_pct <= {float(gap_max_pct)}")
    if pre_ret_min_pct is not None:
        filters.append(f"pre_ret_pct >= {float(pre_ret_min_pct)}")
    if pre_ret_max_pct is not None:
        filters.append(f"pre_ret_pct <= {float(pre_ret_max_pct)}")
    if rel_vol_min is not None:
        filters.append(f"rel_vol >= {float(rel_vol_min)}")
    if close_pos_min is not None:
        filters.append(f"close_pos >= {float(close_pos_min)}")
    if above_sma_days:
        if direction == "short":
            filters.append("prev_sma IS NOT NULL AND scan_px < prev_sma")
        else:
            filters.append("prev_sma IS NOT NULL AND scan_px > prev_sma")

    rank_col = _RANK_COLUMNS[rank_by]
    if rank_col in ("pre_ret_pct", "gap_pct") and direction == "short":
        order_expr = f"{rank_col} ASC, rel_vol DESC, symbol ASC"
    else:
        ret_dir = "ASC" if direction == "short" else "DESC"
        order_expr = f"{rank_col} DESC, pre_ret_pct {ret_dir}, symbol ASC"

    from tradex_market_data.intraday_selector import build_intraday_feature_ctes

    feature_ctes = build_intraday_feature_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lb,
        above_sma_days=sma_len,
        source_table="ohlcv_raw",
        include_kind_filter=False,
    )

    return f"""{feature_ctes},
        features AS (
            SELECT
                symbol,
                dt,
                round(open_px, 2) AS open_px,
                round(scan_px, 2) AS scan_px,
                round(prev_day_close, 2) AS prev_close,
                round(prev_sma, 2) AS prev_sma,
                vol_scan::BIGINT AS scan_volume,
                round(avg_vol_scan)::BIGINT AS avg_scan_volume,
                round(
                    ((open_px / NULLIF(prev_day_close, 0)) - 1.0) * 100.0,
                    2
                ) AS gap_pct,
                round(
                    ((scan_px / NULLIF(open_px, 0)) - 1.0) * 100.0,
                    2
                ) AS pre_ret_pct,
                round(vol_scan / NULLIF(avg_vol_scan, 0), 2) AS rel_vol,
                round(
                    (scan_px - lo_scan) / NULLIF(hi_scan - lo_scan, 0),
                    3
                ) AS close_pos
            FROM scan_hist
            WHERE avg_vol_scan IS NOT NULL
              AND avg_vol_scan > 0
              AND hist_vol_count >= {max(3, min(vol_lb, 5))}
        ),
        filtered AS (
            SELECT
                *,
                row_number() OVER (PARTITION BY dt ORDER BY {order_expr}) AS day_rank
            FROM features
            WHERE {" AND ".join(filters)}
        )
    """


def _run_intraday_screener(
    limit: int,
    min_price: float,
    min_avg_volume: int,
    *,
    symbols: list[str] | None = None,
    order_by: str = "rank",
) -> dict[str, Any]:
    """With ``symbols``, facts for just those stocks: no limit and no list filters."""
    recent_files, universe_count = _recent_parquet_files(months_back=3, symbols=symbols)
    expected_date_str, _ = _gap_metadata(None)
    if not recent_files:
        return {
            "ok": False,
            "error": "no_matching_existing_symbols" if symbols else "empty_datalake",
            "universe_count": universe_count,
            "data_max_date": None,
            "expected_last_closed_date": expected_date_str,
            "has_gap": True,
            "rows": [],
        }

    list_filters = "" if symbols else f"""
              AND bar_count >= 16
              AND close >= {min_price}
              AND avg_daily_volume >= {min_avg_volume}"""
    # Pace from an older day is not comparable with the newest day's.
    order = (
        "(l.last_date = m.data_max_date) DESC, l.pace_ratio DESC NULLS LAST"
        if order_by == "pace"
        else "l.rank_score DESC"
    )
    cap = "" if symbols else f"LIMIT {limit}"

    cat, svc = _service_for_files(recent_files)
    try:
        sql = f"""
        WITH cutoff AS (
            -- each stock's own last stored minute, on its latest day
            SELECT symbol, max(timestamp)::TIME AS at_time
            FROM ohlcv_raw
            GROUP BY symbol
        ),
        daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                -- NULL, so left out of the average, when nothing is stored by then
                sum(volume) FILTER (WHERE timestamp::TIME <= at_time) AS pace_volume,
                arg_min(open, timestamp) AS open,
                max(high) AS high,
                min(low) AS low,
                arg_max(close, timestamp) AS close,
                sum(volume) AS volume
            FROM ohlcv_raw
            JOIN cutoff USING (symbol)
            GROUP BY symbol, dt
        ),
        with_prev AS (
            SELECT
                symbol,
                dt,
                open,
                high,
                low,
                close,
                volume,
                pace_volume,
                avg(pace_volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
                ) AS avg_pace_volume,
                lag(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                ) AS prev_close,
                avg(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS sma20,
                avg(volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
                ) AS avg_daily_volume,
                row_number() OVER (
                    PARTITION BY symbol ORDER BY dt DESC
                ) AS rn_desc,
                count(*) OVER (PARTITION BY symbol) AS bar_count
            FROM daily
        ),
        with_tr AS (
            SELECT
                *,
                greatest(
                    high - low,
                    abs(high - COALESCE(prev_close, close)),
                    abs(low - COALESCE(prev_close, close))
                ) AS tr
            FROM with_prev
        ),
        with_atr AS (
            SELECT
                *,
                avg(tr) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 13 PRECEDING AND CURRENT ROW
                ) AS atr14
            FROM with_tr
        ),
        latest AS (
            SELECT
                symbol,
                dt::VARCHAR AS last_date,
                round(open, 2) AS last_open,
                round(close, 2) AS last_close,
                round(prev_close, 2) AS prev_close,
                round(
                    ((close - prev_close) / NULLIF(prev_close, 0)) * 100.0,
                    2
                ) AS day_change_pct,
                round(
                    ((open - prev_close) / NULLIF(prev_close, 0)) * 100.0,
                    2
                ) AS gap_pct,
                round(avg_daily_volume)::BIGINT AS avg_daily_volume,
                round(volume)::BIGINT AS latest_volume,
                round(volume / NULLIF(avg_daily_volume, 0), 2) AS volume_ratio,
                CASE WHEN bar_count >= 16 THEN round(atr14, 2) END AS atr14,
                CASE WHEN bar_count >= 16
                    THEN round((atr14 / NULLIF(close, 0)) * 100.0, 2)
                END AS atr_pct,
                round(pace_volume / NULLIF(avg_pace_volume, 0), 2) AS pace_ratio,
                CASE WHEN avg_pace_volume > 0 THEN 'same-minutes-avg' END AS pace_method,
                (close > sma20) AS above_sma20,
                greatest(
                    abs(
                        ((close - prev_close) / NULLIF(prev_close, 0)) * 100.0
                    ),
                    COALESCE(volume / NULLIF(avg_daily_volume, 0), 0) * 2.5,
                    abs(
                        ((open - prev_close) / NULLIF(prev_close, 0)) * 100.0
                    ) * 1.5
                ) AS rank_score
            FROM with_atr
            WHERE rn_desc = 1
              AND prev_close > 0{list_filters}
        ),
        max_day AS (
            SELECT max(last_date) AS data_max_date FROM latest
        ),
        stats AS (
            SELECT
                count(*)::INTEGER AS evaluated_symbols,
                sum(
                    CASE WHEN day_change_pct > 0 THEN 1 ELSE 0 END
                )::INTEGER AS advances,
                sum(
                    CASE WHEN day_change_pct < 0 THEN 1 ELSE 0 END
                )::INTEGER AS declines,
                sum(
                    CASE WHEN above_sma20 THEN 1 ELSE 0 END
                )::INTEGER AS above_sma20_count,
                sum(
                    CASE WHEN last_date < (SELECT data_max_date FROM max_day)
                    THEN 1 ELSE 0 END
                )::INTEGER AS lagging_symbols_count
            FROM latest
        )
        SELECT
            l.*,
            m.data_max_date,
            s.evaluated_symbols,
            s.advances,
            s.declines,
            s.above_sma20_count,
            s.lagging_symbols_count
        FROM latest l
        CROSS JOIN max_day m
        CROSS JOIN stats s
        ORDER BY {order}, l.symbol ASC
        {cap}
        """

        cur = svc.execute(sql, limit=_LAKE_ROW_CAP, require_complete=True)
        cols = cur.columns
        raw_rows = cur.rows

        data_max_date: str | None = None
        evaluated_symbols = 0
        advances = 0
        declines = 0
        above_sma20_count = 0
        lagging_symbols_count = 0
        rows: list[dict[str, Any]] = []
        for row in raw_rows:
            rec = {col: _json_safe(val) for col, val in zip(cols, row)}
            data_max_date = rec.pop("data_max_date", None)
            evaluated_symbols = int(rec.pop("evaluated_symbols", 0) or 0)
            advances = int(rec.pop("advances", 0) or 0)
            declines = int(rec.pop("declines", 0) or 0)
            above_sma20_count = int(rec.pop("above_sma20_count", 0) or 0)
            lagging_symbols_count = int(rec.pop("lagging_symbols_count", 0) or 0)
            rec.pop("rank_score", None)
            rec.pop("above_sma20", None)
            rows.append(rec)

        shortlisted_syms = [str(r["symbol"]) for r in rows if r.get("symbol")]
        # An empty list would read the whole lake.
        yr_files = (
            _recent_parquet_files(months_back=13, symbols=shortlisted_syms)[0]
            if shortlisted_syms
            else []
        )
        hl_map: dict[str, tuple[float, float]] = {}
        if yr_files:
            hl_cat, hl_svc = _service_for_files(yr_files)
            with hl_cat:
                hl_rows = hl_svc.execute(
                    """
                    SELECT symbol, round(max(high), 2) AS high_52w,
                           round(min(low), 2) AS low_52w
                    FROM ohlcv_raw
                    WHERE timestamp >= CAST(? AS DATE) - INTERVAL 1 YEAR
                    GROUP BY symbol
                    """,
                    [data_max_date],
                    limit=_LAKE_ROW_CAP, require_complete=True,
                ).rows
            for sym, hi, lo in hl_rows:
                if sym and hi is not None and lo is not None:
                    hl_map[str(sym)] = (float(hi), float(lo))

        for rec in rows:
            sym = str(rec.get("symbol", ""))
            px = float(rec.get("last_close", 0) or 0)
            hi, lo = hl_map.get(sym, (px, px))
            rec["high_52w"] = hi
            rec["low_52w"] = lo
            rec["near_52w_extreme"] = bool(
                (hi > 0 and ((hi - px) / hi) <= 0.03)
                or (lo > 0 and ((px - lo) / lo) <= 0.03)
            )

        expected_date_str, has_gap = _gap_metadata(data_max_date)
        return {
            "ok": True,
            "source": "datalake",
            "universe_count": universe_count,
            "evaluated_symbols": evaluated_symbols,
            "advances": advances,
            "declines": declines,
            "above_sma20_count": above_sma20_count,
            "pct_above_sma20": round(
                (above_sma20_count / evaluated_symbols) * 100.0, 2
            )
            if evaluated_symbols > 0
            else 0.0,
            "lagging_symbols_count": lagging_symbols_count,
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
            "rows": rows,
        }
    finally:
        cat.close()


#: How long a screener answer may wait for the brokers' official closes.
_OFFICIAL_CHANGE_TIMEOUT_S = 3.0


def _with_official_change(
    rows: list[dict[str, Any]], quotes: dict[str, dict[str, Any]], today: date
) -> list[dict[str, Any]]:
    """Copies of ``rows``, today's measured from the exchange's previous close.

    The last stored bar of the day before is not the official close, which is
    what quotes use. ``rows`` is cached, so it is never edited.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        quote = quotes.get(f"NSE:{row['symbol']}") or {}
        prev = quote.get("prev_close")
        if row.get("last_date") != today.isoformat() or not prev or prev <= 0:
            out.append({**row, "change_basis": "last_bar"})
            continue
        out.append({
            **row,
            "prev_close": round(prev, 2),
            "day_change_pct": round((row["last_close"] - prev) / prev * 100.0, 2),
            "gap_pct": round((row["last_open"] - prev) / prev * 100.0, 2),
            "change_basis": "official",
        })
    return out


def _apply_official_change(
    rows: list[dict[str, Any]], service: Any
) -> list[dict[str, Any]]:
    from tradex_domain.market_calendar import IST

    today = datetime.now(IST).date()
    # Only today's rows can change, so a closed market costs no broker call.
    ids = [f"NSE:{r['symbol']}" for r in rows if r.get("last_date") == today.isoformat()]
    quotes: dict[str, dict[str, Any]] = {}
    if ids:
        try:
            # The snapshot's age clock stops while the machine sleeps, so
            # check the quote's own day: yesterday's has the wrong prev_close.
            quotes = {
                key: quote
                for key, quote in service.quotes(ids, max_age_seconds=900)["quotes"].items()
                if quote.get("ts") is not None
                and datetime.fromtimestamp(quote["ts"] / 1000, IST).date() == today
            }
        except Exception:  # an absent service lands here too
            logger.warning("official close unavailable", exc_info=True)
    return _with_official_change(rows, quotes, today)


#: What the intraday day floor is under C02 (blueprint:295). A day is admitted by
#: ``max(25, universe_count // 4)``, so the screened list is a separately named
#: unqualified subset rather than the counted universe. Removing the floor and
#: deriving ``as_of_date`` from a dated membership source is the deferred half of
#: this finding; until then the label ships with the numbers.
_LAKE_COVERAGE_POLICY = "exploratory_named_subset"


def _lake_day_coverage(
    svc: Any,
    members: list[str],
    selected_date: str | None,
    scan_time: str,
    date_source: str,
) -> dict[str, Any]:
    """Say what ``selected_date`` actually holds over the counted partitions.

    The presence test mirrors the gate's own aggregation (``raw_bars`` at
    ``:604`` plus ``scan_agg`` at ``:639``): a member holds the day when it has a
    recorded bar at or after 09:15 IST and at or before the scan minute. Nothing
    is imputed — a member with no bar that day is named in ``without_data``.

    ``CoverageReport`` (``research.py:628-666``) carries the counts so the same
    T06 contract guards them: one disposition per member, ``evaluated_members``
    never above ``expected_members``, ``UNQUALIFIED`` for a subset. Its interval
    and exclusion fields stay empty because this route measures a day's presence,
    not session intervals, and knows no documented suspension.
    ``calendar_version`` names the holiday set this same response's
    ``expected_last_closed_date`` is computed against (``_gap_metadata``); the
    count itself consults no calendar.
    """
    from tradex_domain.market_calendar import IST, MARKET_OPEN_STR
    from tradex_domain.research import CoverageReport, QualificationLevel

    day: date | None = None
    if selected_date:
        try:
            day = date.fromisoformat(selected_date)
        except ValueError:
            day = None  # a date string the contract cannot speak about

    holding: set[str] = set()
    if day is not None:
        cur = svc.execute(
            """
            SELECT DISTINCT symbol
            FROM ohlcv_raw
            WHERE timestamp::DATE = CAST(? AS DATE)
              AND timestamp::TIME >= CAST(? AS TIME)
              AND timestamp::TIME <= CAST(? AS TIME)
            """,
            [day.isoformat(), MARKET_OPEN_STR, f"{scan_time}:00"],
            limit=_LAKE_ROW_CAP, require_complete=True,
        )
        holding = {str(r[0]) for r in cur.rows} & set(members)

    without_data = [s for s in members if s not in holding]
    if day is None:
        # No dateable day: disclose the empty holding rather than invent a window
        # for ``CoverageReport`` to certify.
        return {
            "instruments": len(members),
            "with_data": 0,
            "without_data": without_data,
            "selected_date": selected_date,
            "date_source": date_source,
            "policy": _LAKE_COVERAGE_POLICY,
        }

    report = CoverageReport(
        universe_snapshot_id=f"lake:ohlcv:{len(members)}",
        required_window=(
            datetime.strptime(
                f"{day.isoformat()} {MARKET_OPEN_STR}", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=IST),
            datetime.strptime(
                f"{day.isoformat()} {scan_time}:00", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=IST),
        ),
        calendar_version="nse_holidays_2026_2027",
        expected_members=len(members),
        evaluated_members=len(members) - len(without_data),
        per_member_status={
            s: "with_data" if s in holding else "without_data" for s in members
        },
        missing_intervals=(),
        excluded_members_with_reason={},
        qualification=QualificationLevel.UNQUALIFIED,
    )
    return {
        "instruments": report.expected_members,
        "with_data": report.evaluated_members,
        "without_data": without_data,
        "selected_date": day.isoformat(),
        "date_source": date_source,
        "policy": _LAKE_COVERAGE_POLICY,
    }


def _run_run_intraday_screener(args: dict[str, Any]) -> dict[str, Any]:
    scan_time = _parse_hhmm(args.get("scan_time"), "09:45")
    vol_lookback = max(3, min(60, int(args.get("vol_lookback_days", 14) or 14)))
    above_sma_days = (
        int(args["above_sma_days"])
        if args.get("above_sma_days") is not None
        else None
    )
    direction = (
        "short" if str(args.get("direction", "long")).lower() == "short" else "long"
    )
    rank_by = str(args.get("rank_by", "rel_vol")).lower()
    if (bad := _invalid_rank_by(rank_by)) is not None:
        return bad
    max_picks = max(1, min(50, int(args.get("max_picks", 15) or 15)))
    min_price = max(1.0, float(args.get("min_price", 50) or 50))
    max_price = (
        float(args["max_price"]) if args.get("max_price") is not None else None
    )
    as_of_date = str(args.get("as_of_date", "") or "").strip() or None

    months_needed = max(
        2, min(8, int(((above_sma_days or 20) + vol_lookback) * 1.7 / 28) + 2)
    )
    recent_files, universe_count = _recent_parquet_files(
        months_back=months_needed
    )
    # The same listing ``universe_count`` was counted from, kept as names so the
    # coverage statement can enumerate who is missing, not only how many.
    universe_members = _lake_universe_symbols()
    expected_date_str, _ = _gap_metadata(None)
    if not recent_files:
        return {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": universe_count,
            "rows": [],
        }

    ctes = _build_intraday_screener_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lookback,
        above_sma_days=above_sma_days,
        gap_min_pct=(
            float(args["gap_min_pct"])
            if args.get("gap_min_pct") is not None
            else None
        ),
        gap_max_pct=(
            float(args["gap_max_pct"])
            if args.get("gap_max_pct") is not None
            else None
        ),
        pre_ret_min_pct=(
            float(args["pre_ret_min_pct"])
            if args.get("pre_ret_min_pct") is not None
            else None
        ),
        pre_ret_max_pct=(
            float(args["pre_ret_max_pct"])
            if args.get("pre_ret_max_pct") is not None
            else None
        ),
        rel_vol_min=(
            float(args["rel_vol_min"])
            if args.get("rel_vol_min") is not None
            else None
        ),
        close_pos_min=(
            float(args["close_pos_min"])
            if args.get("close_pos_min") is not None
            else None
        ),
        min_price=min_price,
        max_price=max_price,
        direction=direction,
        rank_by=rank_by,
    )

    cat, svc = _service_for_files(recent_files)
    try:
        if not (as_of_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of_date)):
            day_filter = (
                "dt = (SELECT dt FROM (SELECT dt, count(*) AS cnt FROM scan_agg "
                "GROUP BY dt "
                f"HAVING cnt >= {max(25, universe_count // 4)} "
                "ORDER BY dt DESC LIMIT 1))"
            )
        else:
            day_filter = f"dt = DATE '{as_of_date}'"

        sql = f"""
        {ctes},
        target_day AS (
            SELECT
                (SELECT max(dt)::VARCHAR FROM scan_agg) AS data_max_date,
                (
                    SELECT dt::VARCHAR FROM scan_agg GROUP BY dt
                    HAVING count(*) >= {max(25, universe_count // 4)}
                    ORDER BY dt DESC LIMIT 1
                ) AS full_coverage_date
        )
        SELECT
            f.symbol,
            f.dt::VARCHAR AS date,
            f.open_px,
            f.scan_px,
            f.prev_close,
            f.prev_sma,
            f.gap_pct,
            f.pre_ret_pct,
            f.rel_vol,
            f.close_pos,
            f.scan_volume,
            f.avg_scan_volume,
            f.day_rank,
            t.data_max_date,
            t.full_coverage_date
        FROM filtered f
        CROSS JOIN target_day t
        WHERE f.{day_filter}
        ORDER BY f.day_rank ASC
        LIMIT {max_picks}
        """
        cur = svc.execute(sql, limit=_LAKE_ROW_CAP, require_complete=True)
        cols = cur.columns
        raw_rows = cur.rows
        data_max_date = None
        full_cov_date = None
        rows: list[dict[str, Any]] = []
        for r in raw_rows:
            rec = {c: _json_safe(v) for c, v in zip(cols, r)}
            data_max_date = rec.pop("data_max_date", None)
            full_cov_date = rec.pop("full_coverage_date", None)
            rows.append(rec)

        if data_max_date is None:
            meta = svc.execute("SELECT max(timestamp)::DATE::VARCHAR FROM ohlcv_raw").rows
            row0 = meta[0] if meta else None
            if row0 and row0[0]:
                data_max_date = str(row0[0])

        _, has_gap = _gap_metadata(full_cov_date or data_max_date)
        # ``as_of_date`` semantics are unchanged; ``coverage`` only states what
        # that same date holds. Which of the three sources named it is disclosed
        # so the desk can tell a requested day from one the floor admitted.
        reported_as_of_date = as_of_date or full_cov_date or data_max_date
        date_source = (
            "requested"
            if as_of_date
            else "gate_selected"
            if full_cov_date
            else "lake_latest"
        )
        coverage = _lake_day_coverage(
            svc,
            universe_members,
            reported_as_of_date,
            scan_time,
            date_source,
        )
        return {
            "ok": True,
            "source": "datalake",
            "as_of_date": reported_as_of_date,
            "scan_time": scan_time,
            "direction": direction,
            "universe_count": universe_count,
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
            "coverage": coverage,
            "rows": rows,
        }
    finally:
        cat.close()


def _run_backtest_intraday_screener(args: dict[str, Any]) -> dict[str, Any]:
    scan_time = _parse_hhmm(args.get("scan_time"), "09:45")
    entry_time = _parse_hhmm(args.get("entry_time"), "09:50")
    exit_time = _parse_hhmm(args.get("exit_time"), "15:15")

    # Strict: the scan reads bars through scan_time inclusive, so an entry on that
    # bar would trade a price the scan had already seen.
    if entry_time <= scan_time:
        return {
            "ok": False,
            "error": "look_ahead_bias",
            "detail": (
                f"entry_time ({entry_time}) must be > scan_time ({scan_time}): the scan "
                "reads bars through scan_time, so entry on that bar is look-ahead."
            ),
        }
    if exit_time <= entry_time:
        return {
            "ok": False,
            "error": "invalid_window",
            "detail": (
                f"exit_time ({exit_time}) must be > entry_time ({entry_time})."
            ),
        }

    lookback_days = max(5, min(180, int(args.get("lookback_days", 30) or 30)))
    vol_lookback = max(3, min(60, int(args.get("vol_lookback_days", 14) or 14)))
    above_sma_days = (
        int(args["above_sma_days"])
        if args.get("above_sma_days") is not None
        else None
    )
    direction = (
        "short" if str(args.get("direction", "long")).lower() == "short" else "long"
    )
    if direction == "short":
        # The driver strategies behind this route are long-only; a short
        # backtest must be refused explicitly, never silently inverted into
        # long trades under a "short" label (W4A T6 fix round).
        return {
            "ok": False,
            "error": "unsupported_direction",
            "detail": (
                "direction='short' is not supported by the driver-backed "
                "backtest (driver strategies are long-only); "
                "use direction='long'"
            ),
        }
    rank_by = str(args.get("rank_by", "rel_vol")).lower()
    if (bad := _invalid_rank_by(rank_by)) is not None:
        return bad
    top_k = max(1, min(20, int(args.get("top_k_per_day", 5) or 5)))
    min_price = max(1.0, float(args.get("min_price", 50) or 50))
    max_price = (
        float(args["max_price"]) if args.get("max_price") is not None else None
    )
    stop_loss_pct = (
        float(args["stop_loss_pct"])
        if args.get("stop_loss_pct") is not None
        else None
    )
    target_pct = (
        float(args["target_pct"]) if args.get("target_pct") is not None else None
    )

    total_hist_days = (
        int(lookback_days * 1.65)
        + max(vol_lookback, above_sma_days or 20) * 2
        + 20
    )
    months_needed = max(2, min(12, int(total_hist_days / 28) + 2))
    recent_files, universe_count = _recent_parquet_files(
        months_back=months_needed
    )
    expected_date_str, _ = _gap_metadata(None)
    if not recent_files:
        return {"ok": False, "error": "empty_datalake", "universe_count": universe_count}

    # --- Driver path (W4A T6): candidate picks still come from the shared
    # screener CTEs (same builder the run-screener route uses), but the old
    # backtest CTEs (trade_window/trade_entry/trade_triggers with inline
    # stop/target CASE expressions) are gone. Each picked symbol is replayed
    # through the W3A BacktestEngine (bracket_breakout via the chart
    # factories); fills become the sample trades the metrics block below
    # aggregates. ``direction="short"`` was refused above: the driver
    # strategies are long-only and must not invert silently.
    ctes = _build_intraday_screener_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lookback,
        above_sma_days=above_sma_days,
        gap_min_pct=(
            float(args["gap_min_pct"])
            if args.get("gap_min_pct") is not None
            else None
        ),
        gap_max_pct=(
            float(args["gap_max_pct"])
            if args.get("gap_max_pct") is not None
            else None
        ),
        pre_ret_min_pct=(
            float(args["pre_ret_min_pct"])
            if args.get("pre_ret_min_pct") is not None
            else None
        ),
        pre_ret_max_pct=(
            float(args["pre_ret_max_pct"])
            if args.get("pre_ret_max_pct") is not None
            else None
        ),
        rel_vol_min=(
            float(args["rel_vol_min"])
            if args.get("rel_vol_min") is not None
            else None
        ),
        close_pos_min=(
            float(args["close_pos_min"])
            if args.get("close_pos_min") is not None
            else None
        ),
        min_price=min_price,
        max_price=max_price,
        direction=direction,
        rank_by=rank_by,
    )


    cat, svc = _service_for_files(recent_files)
    try:
        sql = f"""
        {ctes},
        eval_days AS (
            SELECT dt
            FROM scan_agg
            GROUP BY dt
            HAVING count(*) >= {max(25, universe_count // 4)}
            ORDER BY dt DESC
            LIMIT {lookback_days}
        ),
        picks AS (
            SELECT f.*
            FROM filtered f
            JOIN eval_days ed ON f.dt = ed.dt
            WHERE f.day_rank <= {top_k}
        )
        SELECT
            symbol,
            dt::VARCHAR AS date,
            day_rank,
            gap_pct,
            pre_ret_pct,
            rel_vol
        FROM picks
        ORDER BY dt ASC, day_rank ASC
        """
        cur = svc.execute(sql, limit=_LAKE_ROW_CAP, require_complete=True)
        cols = cur.columns
        pick_rows = [dict(zip(cols, r)) for r in cur.rows]

        meta = svc.execute(
            """
            SELECT
                max(timestamp)::DATE::VARCHAR AS data_max_date,
                min(dt)::VARCHAR AS start_date,
                max(dt)::VARCHAR AS end_date,
                count(*)::INTEGER AS eval_day_count
            FROM (
                SELECT timestamp::DATE AS dt, max(timestamp) AS timestamp
                FROM ohlcv_raw
                GROUP BY dt
                HAVING count(DISTINCT symbol) >= ?
                ORDER BY dt DESC
                LIMIT ?
            )
            """,
            [max(25, universe_count // 4), lookback_days],
        ).rows
        meta_row = meta[0] if meta else None
        data_max_date = str(meta_row[0]) if meta_row and meta_row[0] else None
        period_start = str(meta_row[1]) if meta_row and meta_row[1] else None
        period_end = str(meta_row[2]) if meta_row and meta_row[2] else None
        eval_day_count = (
            int(meta_row[3]) if meta_row and meta_row[3] else lookback_days
        )
        _, has_gap = _gap_metadata(period_end or data_max_date)

        # Replay each pick on its own day's minute bars: buy at entry_time,
        # leave at the stop, the target or exit_time. One engine run per pick,
        # so every pick is sized against the same capital.
        from datetime import datetime as _dt
        from datetime import time as _time

        from tradex_domain.enums import Timeframe as _Timeframe
        from tradex_domain.instruments import Equity as _Equity
        from tradex_strategy.extensions.strategies.timed_bracket import (
            TimedBracketStrategy,
        )

        from tradex_interfaces.routes.chart import (
            _BACKTEST_SLIPPAGE_BPS,
            _backtest_candles,
            _backtest_engine,
        )

        enriched_trades: list[dict[str, Any]] = []
        all_rets: list[float] = []
        by_day: dict[str, list[float]] = {}
        unprotected = 0
        for pick in pick_rows:
            symbol, day = str(pick["symbol"]), str(pick["date"])
            instrument = _Equity.of("NSE", symbol)
            day_start = _dt.fromisoformat(day)
            strategy = TimedBracketStrategy(
                "intraday_screener",
                instrument,
                _time.fromisoformat(entry_time),
                _time.fromisoformat(exit_time),
                stop_loss_pct=stop_loss_pct,
                target_pct=target_pct,
            )
            try:
                candles = _backtest_candles(
                    instrument, _Timeframe.M1, day_start, day_start + timedelta(days=1)
                )
                if not candles:
                    continue
                # Twice the engine's 100,000 order cap: an order sized at the
                # cap must not fail the cash check on its fee. Returns are per
                # trade, so the spare cash changes no number.
                result = _backtest_engine(200_000).run(strategy, candles)
            except Exception:
                # One pick the driver cannot price fails its own leg, not the
                # whole backtest; it is counted under picks_not_traded.
                continue
            fills = [f for f in result.fills if not f.get("rejected")]
            if not fills:
                continue  # e.g. one share costs more than the order cap
            entry_px, qty = float(fills[0]["price"]), float(fills[0]["qty"])
            if entry_px <= 0 or qty <= 0:
                continue
            timed_out = any(s.reason == "time_exit" for s in strategy.signals)
            # The engine drops levels the fill price already sits outside of
            # (an open that jumped past the target); such a trade ran bare.
            if (stop_loss_pct or target_pct) and fills[0].get("stop") is None:
                unprotected += 1
            if len(fills) > 1:
                exit_px = float(fills[1]["price"])
                stop = fills[1].get("stop")
                exit_reason = (
                    "TIME"
                    if timed_out
                    else "SL"
                    if stop is not None and exit_px <= float(stop)
                    else "TP"
                )
            else:
                # The session's bars ended before the exit could fill (a day
                # recorded only to 15:14): mark out at the last recorded close.
                exit_px = float(candles[-1].ohlc.close.value)
                exit_reason = "TIME"
            net_ret = (
                (exit_px - entry_px) * qty - float(result.total_fees)
            ) / (entry_px * qty)
            all_rets.append(net_ret)
            by_day.setdefault(day, []).append(net_ret)
            enriched_trades.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "side": "BUY",
                    "entry_px": round(entry_px, 2),
                    "exit_px": round(exit_px, 2),
                    "exit_reason": exit_reason,
                    "ret_pct": round(net_ret * 100.0, 2),
                    "gap_pct": float(pick.get("gap_pct") or 0.0),
                    "pre_ret_pct": float(pick.get("pre_ret_pct") or 0.0),
                    "rel_vol": float(pick.get("rel_vol") or 0.0),
                }
            )
        enriched_trades.sort(key=lambda t: (t["date"], t["symbol"]))

        initial_capital = 100_000.0
        equity = initial_capital
        peak = initial_capital
        max_dd = 0.0
        equity_curve: list[dict[str, Any]] = []
        daily_rets: list[float] = []

        for d_str in sorted(by_day.keys()):
            rets = by_day[d_str]
            day_ret = sum(rets) / len(rets)
            equity *= 1.0 + day_ret
            if equity > peak:
                peak = equity
            dd = (equity - peak) / peak
            if dd < max_dd:
                max_dd = dd
            daily_rets.append(day_ret)
            equity_curve.append(
                {
                    "time": d_str,
                    "equity": round(equity, 2),
                    "drawdown": round(dd, 5),
                }
            )

        total_trades = len(all_rets)
        wins = sum(1 for r in all_rets if r > 0)
        gross_win = sum(r for r in all_rets if r > 0)
        gross_loss = abs(sum(r for r in all_rets if r < 0))
        profit_factor = (
            round(gross_win / gross_loss, 2)
            if gross_loss > 1e-9
            else (99.0 if gross_win > 0 else 0.0)
        )
        total_return = (equity - initial_capital) / initial_capital
        n_days = max(1, len(daily_rets))
        years = max(1 / 252, eval_day_count / 252.0)
        ann_ret = (
            (1.0 + total_return) ** (1.0 / years) - 1.0
            if total_return > -0.99
            else -0.99
        )
        mean_d = sum(daily_rets) / n_days if daily_rets else 0.0
        var_d = (
            sum((r - mean_d) ** 2 for r in daily_rets) / max(1, n_days - 1)
            if len(daily_rets) > 1
            else 0.0
        )
        ann_vol = (var_d * 252.0) ** 0.5
        sharpe = (ann_ret - 0.04) / ann_vol if ann_vol > 1e-6 else 0.0
        sorted_rets = sorted(all_rets)
        median_ret = sorted_rets[total_trades // 2] if total_trades else 0.0
        best_trade = max(
            enriched_trades, key=lambda x: x["ret_pct"], default=None
        )
        worst_trade = min(
            enriched_trades, key=lambda x: x["ret_pct"], default=None
        )

        return {
            "ok": True,
            "source": "datalake",
            "universe_count": universe_count,
            "period": {
                "start_date": period_start,
                "end_date": period_end,
                "trading_days_evaluated": eval_day_count,
                "days_with_signals": len(by_day),
                "picks": len(pick_rows),
                "picks_not_traded": len(pick_rows) - len(all_rets),
                "trades_without_levels": unprotected,
            },
            "rules": {
                "scan_time": scan_time,
                "entry_time": entry_time,
                "exit_time": exit_time,
                "direction": direction,
                "top_k_per_day": top_k,
                "vol_lookback_days": vol_lookback,
                "stop_loss_pct": stop_loss_pct,
                "target_pct": target_pct,
                "driver_strategy": "timed_bracket",
                "entry_exit_times_applied": True,
                # Fills carry the engine's slippage and returns are net of its
                # fees; the requested slippage_bps is not added on top.
                "slippage_bps_per_side": float(_BACKTEST_SLIPPAGE_BPS),
                "fees_included": True,
            },
            "metrics": {
                "final_value": round(equity, 2),
                "total_return": round(total_return, 4),
                "annual_return": round(ann_ret, 4),
                "max_drawdown": round(max_dd, 4),
                "sharpe": round(sharpe, 3),
                "volatility": round(ann_vol, 4),
                "win_rate": round(wins / total_trades, 4) if total_trades else 0.0,
                "profit_factor": profit_factor,
                "trade_count": total_trades,
                "avg_trade_ret_pct": round(
                    (sum(all_rets) / total_trades) * 100.0, 2
                )
                if total_trades
                else 0.0,
                "median_trade_ret_pct": round(median_ret * 100.0, 2),
            },
            "best_trade": best_trade,
            "worst_trade": worst_trade,
            "equity_curve": equity_curve,
            "sample_trades": enriched_trades[-25:],
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
        }
    finally:
        cat.close()


def _normalize_lake_symbol(raw: str) -> str:
    sym = raw.strip().upper()
    for prefix in ("NSE:", "BSE:", "IDX:"):
        if sym.startswith(prefix):
            sym = sym[len(prefix) :]
            break
    for suffix in (".NS", ".BO"):
        if sym.endswith(suffix):
            sym = sym[: -len(suffix)]
            break
    return sym


_INTRADAY_BUCKET_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15}




def _newest_month() -> tuple[int, int] | None:
    """The newest (year, month) partition any symbol holds, from directory names."""
    base = _ohlcv_base_path()
    years = {int(p.name[5:]) for p in base.glob("symbol=*/year=*") if p.name[5:].isdigit()}
    if not years:
        return None
    year = max(years)
    months = {
        int(p.name[6:])
        for p in base.glob(f"symbol=*/year={year}/month=*")
        if p.name[6:].isdigit()
    }
    return (year, max(months)) if months else None


def _latest_lake_date(svc=None) -> tuple[str | None, int]:
    """The last stored session day and the stock count (benchmarks left out),
    read from the newest month partition only (the whole-lake scan this
    replaces took 10s+)."""
    existing_symbols = _lake_universe_symbols()
    sql = "SELECT max(timestamp)::DATE::VARCHAR AS max_date FROM ohlcv"
    max_date: str | None = None
    newest = _newest_month()
    if newest is not None:
        cat, scoped = _make_query_service(months=(newest,))
        try:
            res = scoped.execute(sql, limit=1)
        finally:
            cat.close()
        if res.rows and res.rows[0] and res.rows[0][0] is not None:
            max_date = str(res.rows[0][0])
    if max_date is None and svc is not None:
        # The newest month held no session bar (only phantom post-market ones):
        # fall back to the wide read rather than report an empty lake.
        res = svc.execute(f"{sql} WHERE year >= {datetime.now().year - 1}", limit=1)
        if res.rows and res.rows[0] and res.rows[0][0] is not None:
            max_date = str(res.rows[0][0])
    return max_date, len(existing_symbols)


def _run_momentum(
    lookback: int,
    direction: str,
    limit: int,
    min_price: float,
    only_above_sma50: bool,
) -> dict[str, Any]:
    from duck_analytics.config import months_between

    max_date_str, universe_count = _latest_lake_date()
    expected_date_str, has_gap = _gap_metadata(max_date_str)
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
    cat, svc = _make_query_service(months=months_between(start_dt.date(), end_dt.date()))
    try:
        min_year = start_dt.year
        start_iso = start_dt.date().isoformat()
        order_dir = "DESC" if direction == "strong" else "ASC"
        sma50_filter = "AND close > sma50" if only_above_sma50 else ""
        # A stock screen: the indices and the gold ETF stored for Market
        # Overview are not candidates (same rule as ``_recent_parquet_files``).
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

        res = svc.execute(sql, limit=limit)
        evaluated_symbols = 0
        stale_symbols_count = 0
        min_symbol_last_date: str | None = None
        rows: list[dict[str, Any]] = []
        for row in res.rows:
            rec = {col: _json_safe(val) for col, val in zip(res.columns, row)}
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
    finally:
        cat.close()


def _run_query(
    sql: str,
    limit: int,
    symbols: tuple[str, ...] = (),
    months: tuple[tuple[int, int], ...] = (),
) -> dict[str, Any]:
    import duckdb
    from duck_analytics.query import QueryNotAllowedError

    try:
        # Unscoped calls pass no arguments, as they always have.
        cat, svc = (
            _make_query_service(symbols=symbols, months=months)
            if symbols or months
            else _make_query_service()
        )
    except (FileNotFoundError, ValueError) as exc:
        return {"ok": False, "error": "empty_scope", "detail": str(exc)}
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
    except (duckdb.ProgrammingError, duckdb.DataError) as exc:
        # The caller's SQL is wrong (unknown column, bad cast, syntax): theirs
        # to fix, so not a 500 that reads as "the server broke" and gets retried.
        return {"ok": False, "error": "invalid_sql", "detail": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "query_failed", "detail": str(exc)}
    finally:
        cat.close()


# ── Plain data access: what the lake holds, and its bars at any timeframe ──


def _run_schema(view: str) -> dict[str, Any]:
    cat, _svc = _make_query_service()
    try:
        columns = cat.schema_of(view)
    except ValueError as exc:
        return {"ok": False, "error": "invalid_window", "detail": str(exc)}
    finally:
        cat.close()
    return {
        "ok": True,
        "source": "datalake",
        "view": view,
        "columns": [{"name": name, "type": dtype} for name, dtype in columns],
    }


def _run_symbols() -> dict[str, Any]:
    # Partition directory names, not a DISTINCT over 27,000 files.
    names = sorted(
        p.name.removeprefix("symbol=") for p in _ohlcv_base_path().glob("symbol=*") if p.is_dir()
    )
    return {"ok": True, "source": "datalake", "symbols": names, "count": len(names)}


def _run_date_range(symbol: str) -> dict[str, Any]:
    missing = {
        "ok": False,
        "error": "no_matching_existing_symbols",
        "detail": f"the lake holds no bars for {symbol!r}",
    }
    try:
        cat, _svc = _make_query_service(symbols=(symbol,))
    except (FileNotFoundError, ValueError):
        return missing
    try:
        found = cat.date_range(symbol)
    finally:
        cat.close()
    if found is None:
        return missing
    start, end = found
    return {
        "ok": True,
        "source": "datalake",
        "symbol": symbol,
        "start": _json_safe(start),
        "end": _json_safe(end),
    }


def _run_bars(body: LakeBarsRequest) -> dict[str, Any]:
    from duck_analytics.config import months_between
    from duck_analytics.resample import canonical_timestamp, resample_sql

    symbols = tuple(dict.fromkeys(s.strip().upper() for s in body.symbols if s.strip()))
    if not 1 <= len(symbols) <= 50:
        return {"ok": False, "error": "invalid_window", "detail": "name 1 to 50 symbols"}
    # A date-only end means the whole of that day, not its midnight.
    end_text = body.end if ":" in body.end else f"{body.end.strip()} 23:59:59"
    try:
        start = datetime.fromisoformat(canonical_timestamp(body.start))
        end = datetime.fromisoformat(canonical_timestamp(end_text))
        if end < start:
            raise ValueError("end is before start")
        sql = resample_sql(body.timeframe, body.start, end_text, list(symbols))
    except ValueError as exc:
        return {"ok": False, "error": "invalid_window", "detail": str(exc)}
    # Scoped to the named symbols and months: the unscoped views list the whole
    # lake before any filter can prune it.
    return _run_query(
        sql,
        max(1, min(50_000, int(body.limit or 5000))),
        symbols=symbols,
        months=months_between(start.date(), end.date()),
    )


@router.get("/schema", response_model=LakeSchemaResponse)
async def lake_schema(view: str = "ohlcv") -> Any:
    """Columns of a lake view: ``ohlcv`` (session bars) or ``ohlcv_raw`` (everything stored)."""
    return _lake_response(
        await asyncio.to_thread(
            _cached_lake_call,
            ("schema", str(_ohlcv_base_path()), view),
            lambda: _run_schema(view),
        )
    )


@router.get("/symbols", response_model=LakeSymbolsResponse)
async def lake_symbols() -> Any:
    """Every symbol the lake holds."""
    return _lake_response(await asyncio.to_thread(_run_symbols))


@router.get("/date-range/{symbol}", response_model=LakeDateRangeResponse)
async def lake_date_range(symbol: str) -> Any:
    """First and last stored bar for one symbol."""
    return _lake_response(await asyncio.to_thread(_run_date_range, symbol.strip().upper()))


@router.post("/bars", response_model=LakeQueryResponse)
async def lake_bars(body: LakeBarsRequest) -> Any:
    """OHLCV bars for up to 50 symbols, rolled up from 1-minute bars to ``timeframe``."""
    return _lake_response(await asyncio.to_thread(_run_bars, body))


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
    return _lake_response(await asyncio.to_thread(_run_query, sql, limit))


def latest_breadth() -> dict[str, Any] | None:
    """The latest session's breadth row, or ``None`` when there is none to show.

    Same window as the desk's breadth card, so both read one cached scan. A
    failed scan must not take the whole overview page down with it.
    """
    import duckdb

    dma, days = 20, 10
    try:
        rows = _cached_lake_call(
            ("breadth", str(_ohlcv_base_path()), dma, days),
            lambda: _run_breadth(dma, days),
        )["rows"]
    except (duckdb.Error, OSError, RuntimeError, ValueError):
        logger.warning("breadth scan failed", exc_info=True)
        return None
    return rows[0] if rows else None


@router.post(
    "/breadth",
    response_model=LakeBreadthResponse,
)
async def lake_breadth(body: LakeBreadthRequest) -> Any:
    dma = max(5, min(200, int(body.dma or 50)))
    days = max(1, min(60, int(body.days or 10)))
    return _lake_response(
        await asyncio.to_thread(
            _cached_lake_call,
            ("breadth", str(_ohlcv_base_path()), dma, days),
            lambda: _run_breadth(dma, days),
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
            _run_momentum, lookback, direction, limit, min_price, only_above_sma50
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
        _cached_lake_call,
        (
            "intraday_screener",
            str(_ohlcv_base_path()),
            limit,
            min_price,
            min_avg_volume,
            tuple(symbols or ()),
            body.order_by,
        ),
        lambda: _run_intraday_screener(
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
                    _apply_official_change,
                    rows,
                    getattr(request.app.state, "quotes", None),
                ),
                _OFFICIAL_CHANGE_TIMEOUT_S,
            )
        except TimeoutError:
            # The thread runs on, so its quotes are ready for the next request.
            logger.warning("official close is slow; answering from the stored bars")
            result["rows"] = _with_official_change(rows, {}, date.today())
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
            _run_run_intraday_screener, body.model_dump(exclude_none=True)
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
            _run_backtest_intraday_screener, body.model_dump(exclude_none=True)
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
            started_at=datetime.now().isoformat(),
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
