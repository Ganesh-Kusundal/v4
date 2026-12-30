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
import re
import threading
from datetime import date, datetime, timedelta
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
from tradex_interfaces.lake import intraday, queries, screeners, store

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


def _run_backtest_intraday_screener(args: dict[str, Any]) -> dict[str, Any]:
    scan_time = intraday.parse_hhmm(args.get("scan_time"), "09:45")
    entry_time = intraday.parse_hhmm(args.get("entry_time"), "09:50")
    exit_time = intraday.parse_hhmm(args.get("exit_time"), "15:15")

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
    if (bad := intraday.invalid_rank_by(rank_by)) is not None:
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
    recent_files, universe_count = store.recent_parquet_files(
        months_back=months_needed
    )
    expected_date_str, _ = store.gap_metadata(None)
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
    ctes = intraday.build_intraday_screener_ctes(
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


    cat, svc = store.service_for_files(recent_files)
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
        cur = svc.execute(sql, limit=store.LAKE_ROW_CAP, require_complete=True)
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
        _, has_gap = store.gap_metadata(period_end or data_max_date)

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


_INTRADAY_BUCKET_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15}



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
