"""``/api/runs`` — research runs: submit a PlanSpec, read results by run (W4A T5).

POST answers ``202 + run id`` immediately; execution runs on a worker thread
through the W3A drivers (``BacktestEngine`` for backtested plans,
``ScannerEngine`` for screened ones — the same engines the chart routes use)
and the outcome is read back from a process-local run store, mirroring the
Node run store this replaces (``/runs``, ``/runs/:id``, ``/runs/:id/preview``
incl. the ``report_worthy`` gate). The response always states ``mode``
(``screened`` fast path vs ``backtested`` exact path) and the plan's
``fill_model``, so a result never travels without its cost basis.

Registration: created by W4A, included by INT in ``fastapi_app`` at the 4a
merge (``app.include_router(create_research_router(session))``); the
module-level ``router`` (session-less) exists for schema export/tests.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.risk_budget import REQUIRED_RISK_LIMITS, UNBOUNDED

from tradex_interfaces import backtest_support
from tradex_interfaces.contracts import (
    ResearchPlanRequest,
    ResearchRunListItem,
    ResearchRunPreviewResponse,
    ResearchRunResponse,
    ResearchRunSubmitResponse,
)
from tradex_interfaces.routes.chart import _scanner_decision_instant, _window

logger = logging.getLogger(__name__)

_INVALID_SOURCES = {"synthetic", "unavailable", "unknown", "local_sim"}

#: Completed-run records the run store keeps (S10).
_RUNS_CAP = 200

#: Completed runs whose record still carries its full result, curves included
#: (S10 review): the run-detail charts and the Compare overlays read the
#: per-point series off the runs a session is still looking at, so the
#: freshest completions keep serving them. Each completion past the window
#: summarizes the oldest retained record in place — the store still stops
#: growing its curves, while the run list itself stays complete.
_COMPLETED_CURVE_RETENTION = 50

#: The per-point series a completed record stops holding once it ages out of
#: ``_COMPLETED_CURVE_RETENTION`` (S10): one point per candle each, the
#: dominant term in the run store's growth — a lab session accumulates runs
#: for the life of the process, each carrying tens of thousands of curve
#: points. Everything else the payload carries (metrics, trades, round trips,
#: the drawdown and calendar summaries, the driver facts) stays, so the
#: run-detail UI and the report-worthy gate read the same fields as before —
#: minus the series, plus the one number the UI read off the curve
#: (``final_equity``).
_PER_POINT_SERIES_KEYS = ("equity_curve", "benchmark_curve")


def _summarized_result(result: dict[str, Any]) -> dict[str, Any]:
    """The completed run's result without its per-point series (S10)."""
    summary = {
        k: v for k, v in result.items() if k not in _PER_POINT_SERIES_KEYS
    }
    curve = result.get("equity_curve")
    if curve:
        # Retained (recent) records still carry the curve; summarized (older)
        # ones only keep this one number read off it.
        summary["final_equity"] = curve[-1]["value"]
    return summary


def _registered_scanner(name: str) -> Any | None:
    from tradex_strategy.extensions import scanners as scanners_pkg

    return next(
        (
            obj
            for candidate in getattr(scanners_pkg, "__all__", ())
            if candidate == name
            and (obj := getattr(scanners_pkg, candidate, None)) is not None
        ),
        None,
    )


def _parse_instrument_id(raw: str) -> Equity:
    text = raw.strip()
    if ":" in text:
        exchange, symbol = text.split(":", 1)
        return Equity.of(exchange.strip().upper() or "NSE", symbol.strip().upper())
    return Equity.of("NSE", text.upper())


def _screen_mapping(raw: dict[str, Any]) -> dict[str, Any]:
    from tradex_domain.research import ScreenSpec

    return ScreenSpec.from_dict(raw).to_dict()


def _scan_mapping(body: ResearchPlanRequest) -> dict[str, Any] | None:
    from tradex_domain.strategy import ScannerDefinition

    if not body.scan:
        return None
    if "conditions" in body.scan:
        return ScannerDefinition.from_dict(body.scan).to_dict()
    scanner_id = body.scan.get("id")
    if not scanner_id:
        return None
    definition = _registered_scanner(str(scanner_id))
    if definition is None:
        return None
    universe = [_parse_instrument_id(u) for u in body.universe]
    return ScannerDefinition(
        universe=universe or list(definition.universe),
        conditions=list(definition.conditions),
        rank_by=definition.rank_by,
        limit=definition.limit,
        timeframe=definition.timeframe,
        mode=definition.mode,
    ).to_dict()


def _effective_spec(body: ResearchPlanRequest) -> Any:
    """Build the one immutable spec a research run hashes and executes."""
    from tradex_application.backtest_runs import build_effective_run_spec

    mode = _mode_of(body)
    # A research run may set any one limit; the ones it leaves out stay unbounded.
    risk = body.risk and {**dict.fromkeys(REQUIRED_RISK_LIMITS, UNBOUNDED), **body.risk}
    try:
        screen = _screen_mapping(body.screen) if body.screen else None
        scan = _scan_mapping(body)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"invalid plan: {exc}") from exc

    if mode == "screened":
        decision = _scanner_decision_instant(body.as_of)
        if not 5 <= body.window_days <= 120:
            raise HTTPException(status_code=422, detail="window_days must be 5..120")
        if body.scan and "conditions" not in body.scan and scan is None:
            raise HTTPException(
                status_code=422,
                detail=f"unknown scanner {body.scan.get('id')!r}",
            )
        try:
            return build_effective_run_spec(
                mode=mode,
                universe=tuple(body.universe),
                strategy_id=body.strategy.id,
                params=dict(body.strategy.params),
                interval=body.interval,
                as_of=decision,
                window_days=body.window_days,
                initial_capital=body.initial_capital,
                sizing=dict(body.sizing),
                risk=risk,
                fill_model=body.fill_model,
                screen=screen,
                scan=scan,
            )
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"invalid plan: {exc}") from exc

    if body.strategy.id not in backtest_support.STRATEGY_FACTORIES:
        raise HTTPException(
            status_code=422,
            detail=(
                f"unknown strategy {body.strategy.id!r}; "
                f"one of {sorted(backtest_support.STRATEGY_FACTORIES)}"
            ),
        )
    from tradex_interfaces.routes.chart import INTERVAL_TIMEFRAME

    if body.interval not in INTERVAL_TIMEFRAME:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported interval {body.interval!r}",
        )
    raw = body.strategy.params.get("square_off_time")
    if raw is not None:
        from tradex_strategy.core.square_off import parse_square_off

        try:
            parse_square_off(str(raw))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if INTERVAL_TIMEFRAME[body.interval] is Timeframe.D1:
            raise HTTPException(
                status_code=422,
                detail="square_off_time needs an intraday interval",
            )
    start, end = _window(body.from_utc, body.to_utc)
    try:
        spec = build_effective_run_spec(
            mode=mode,
            universe=tuple(body.universe),
            strategy_id=body.strategy.id,
            params=dict(body.strategy.params),
            interval=body.interval,
            start=start,
            end=end,
            initial_capital=body.initial_capital,
            sizing=dict(body.sizing),
            risk=risk,
            fill_model=body.fill_model,
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"invalid plan: {exc}") from exc
    if len(spec.universe) > 1:
        raise HTTPException(status_code=422, detail="a backtest runs one symbol at a time")
    return spec


def _mode_of(body: ResearchPlanRequest) -> str:
    return "screened" if (body.screen or body.scan) else "backtested"


def _validate_submit(body: ResearchPlanRequest) -> Any:
    """422 here (synchronously) for plans no driver could ever run."""
    return _effective_spec(body)


def _execute_backtested(spec: Any) -> dict[str, Any]:
    from tradex_application.backtest_runs import BacktestRunService

    service = BacktestRunService(
        loader=backtest_support.backtest_candles,
        engine_factory=backtest_support.backtest_engine,
        strategy_factory=lambda strategy_id, inst, params: backtest_support.build_strategy(
            strategy_id, inst, params
        ),
    )
    output = service.run(spec)
    payload = backtest_support.backtest_driver_payload(
        output.result,
        output.window_candles,
        report=True,
        initial_capital=spec.initial_capital,
        intraday=Timeframe(spec.interval) is not Timeframe.D1,
        square_off=output.square_off_applied,
        square_off_trigger=output.square_off_trigger,
    )
    payload.update(
        source=output.source,
        bars_used=output.bars_used,
        fill_model=spec.fill_model,
        square_off_applied=output.square_off_applied,
    )
    return payload


def _execute_screened(spec: Any) -> dict[str, Any]:
    from tradex_market_data.market_provider import BulkPrefetchMarketProvider
    from tradex_strategy.core.scanner import ScannerEngine

    plan = spec.to_plan()
    decision = spec.as_of
    if decision is None:
        raise ValueError("as_of is required for a screened run")
    if spec.window_days is None:
        raise ValueError("window_days is required for a screened run")
    instruments = [_parse_instrument_id(u) for u in spec.universe]
    if plan.scan is not None:
        instruments = list(plan.scan.universe) or instruments
    symbols = sorted({inst.symbol for inst in instruments})
    market = BulkPrefetchMarketProvider(
        symbols, decision - timedelta(days=spec.window_days), decision
    )
    engine = ScannerEngine(
        market,
        window_days=spec.window_days,
        as_of=decision,
        require_decision_clock=True,
    )
    if plan.scan is not None:
        results = engine.run(plan.scan)
    else:
        results = engine.screen(plan.screen, instruments)
    rows = [
        {
            "symbol": r.instrument.symbol,
            "exchange": str(r.instrument.exchange.value),
            "score": r.score,
            "matched": r.matched_conditions,
            "values": r.indicator_values,
            "rank": r.rank,
        }
        for r in results
    ]
    return {
        "source": "datalake",
        "coverage": getattr(engine, "scan_coverage", {}),
        "results": rows,
    }


def _is_report_worthy(record: dict[str, Any]) -> bool:
    """Node ``isReportWorthy`` ported: completed on real (non-synthetic,
    non-unavailable) data only."""
    if record["status"] != "completed":
        return False
    result = record.get("result") or {}
    if result.get("data_status") == "unavailable" or result.get("status") == "unavailable":
        return False
    sources = set()
    by_symbol = result.get("source_by_symbol")
    if isinstance(by_symbol, dict):
        sources.update(str(v) for v in by_symbol.values())
    if isinstance(result.get("source"), str):
        sources.add(result["source"])
    if not sources:
        return result.get("report_worthy") is True
    return not (sources & _INVALID_SOURCES)


def create_research_router(session: Any | None = None) -> APIRouter:
    """Build the research-runs router. ``session`` is accepted for symmetry
    with the chart factory; execution reads the datalake directly."""
    _ = session
    router = APIRouter(prefix="/api/research", tags=["research"])
    runs: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()
    # S10 review: completed run ids in completion order, trimmed to the
    # retention window — the records still holding their per-point series.
    curve_retained: deque[str] = deque()

    def _execute(record: dict[str, Any], spec: Any) -> None:
        try:
            if spec.mode == "screened":
                result = _execute_screened(spec)
            else:
                result = _execute_backtested(spec)
            record["result"] = result
        except Exception as exc:  # a failed run is a result, not a 500
            record["error"] = {"code": "run_failed", "message": str(exc)}
            record["status"] = "failed"
        else:
            # S10 review: the newest completions keep their curves; each
            # completion past the window summarizes the oldest retained
            # record in place — the same per-point-series drop, only deferred
            # past the window. Under the store lock, so a reader snapshots a
            # store that is never mid-trim; and before this run reads as
            # completed, so a settled poll never overlaps an elder's
            # summarize. An id evicted by the run cap meanwhile just drops
            # out of the trim.
            if isinstance(result, dict):
                # Final review: a trim/summarize failure must never block this
                # run's finalization — the fire-and-forget task would swallow
                # it and leave the record "running" forever.
                try:
                    with lock:
                        curve_retained.append(record["run_id"])
                        while len(curve_retained) > _COMPLETED_CURVE_RETENTION:
                            stale = runs.get(curve_retained.popleft())
                            if stale is not None and isinstance(stale.get("result"), dict):
                                stale["result"] = _summarized_result(stale["result"])
                except Exception:
                    logger.exception(
                        "curve-retention trim failed for run %s", record["run_id"]
                    )
            record["status"] = "completed"
        record["finished_at"] = datetime.now(UTC).isoformat()
        record["report_worthy"] = _is_report_worthy(record)

    @router.post(
        "/runs",
        status_code=202,
        response_model=ResearchRunSubmitResponse,
    )
    async def submit_run(body: ResearchPlanRequest) -> ResearchRunSubmitResponse:
        spec = _validate_submit(body)
        record: dict[str, Any] = {
            "run_id": uuid.uuid4().hex,
            "status": "running",
            "mode": spec.mode,
            "fill_model": spec.fill_model,
            "spec_hash": spec.spec_hash(),
            "created_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "result": None,
            "error": None,
            "report_worthy": False,
        }
        with lock:
            runs[record["run_id"]] = record
            # S10: the dict is bounded, evicting oldest-created records first —
            # a lab session can submit unbounded runs and each record holds a
            # summarized result.
            if len(runs) > _RUNS_CAP:
                surplus = len(runs) - _RUNS_CAP
                for stale in sorted(runs, key=lambda rid: runs[rid]["created_at"])[:surplus]:
                    del runs[stale]
        asyncio.create_task(asyncio.to_thread(_execute, record, spec))
        return ResearchRunSubmitResponse(
            run_id=record["run_id"],
            status=record["status"],
            mode=record["mode"],
            fill_model=record["fill_model"],
            spec_hash=record["spec_hash"],
        )

    @router.get(
        "/runs",
        response_model=list[ResearchRunListItem],
    )
    async def list_runs(limit: int = 100) -> list[ResearchRunListItem]:
        with lock:
            records = sorted(
                runs.values(), key=lambda r: r["created_at"], reverse=True
            )[: max(1, limit)]
        items: list[ResearchRunListItem] = []
        for record in records:
            metrics = ((record.get("result") or {}).get("metrics") or {})
            items.append(
                ResearchRunListItem(
                    run_id=record["run_id"],
                    status=record["status"],
                    mode=record["mode"],
                    fill_model=record["fill_model"],
                    created_at=record["created_at"],
                    total_return=metrics.get("total_return"),
                    sharpe=metrics.get("sharpe"),
                )
            )
        return items

    @router.get(
        "/runs/{run_id}",
        response_model=ResearchRunResponse,
    )
    async def get_run(run_id: str) -> ResearchRunResponse:
        with lock:
            record = runs.get(run_id)
            snapshot = dict(record) if record else None
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} not found")
        return ResearchRunResponse(**snapshot)

    @router.get(
        "/runs/{run_id}/preview",
        response_model=ResearchRunPreviewResponse,
    )
    async def get_run_preview(run_id: str) -> ResearchRunPreviewResponse:
        with lock:
            record = runs.get(run_id)
            snapshot = dict(record) if record else None
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} not found")
        result = snapshot.get("result") or {}
        return ResearchRunPreviewResponse(
            run_id=snapshot["run_id"],
            mode=snapshot["mode"],
            fill_model=snapshot["fill_model"],
            metrics=result.get("metrics"),
            equity_curve=result.get("equity_curve") or [],
            report_worthy=snapshot["report_worthy"],
        )

    return router


router = create_research_router()
