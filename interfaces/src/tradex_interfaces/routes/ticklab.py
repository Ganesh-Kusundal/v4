"""Tick lab: same-day picks traded by the native strategy, on a stored day or live on paper."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from tradex_interfaces.contracts import (
    TickLabDaysResponse,
    TickLabPaperStartRequest,
    TickLabPaperState,
    TickLabRunRequest,
    TickLabRunResponse,
)
from tradex_interfaces.routes.chart import _ist_to_utc_seconds
from tradex_interfaces.routes.deps import data_broker

router = APIRouter(prefix="/api/ticklab", tags=["ticklab"])

_PAPER_LOCK = threading.Lock()
_NO_FEED = "this server has no live market feed; serve with --data dhan or --data upstox"


@router.get("/days", response_model=TickLabDaysResponse)
async def ticklab_days() -> Any:
    from tradex_runtime.ticklab_day import list_days

    return {"days": await asyncio.to_thread(list_days)}


@router.post("/run", response_model=TickLabRunResponse)
async def ticklab_run(body: TickLabRunRequest) -> Any:
    from tradex_runtime.ticklab_day import DayRunRefusedError, run_day

    try:
        result = await asyncio.to_thread(run_day, **body.model_dump())
    except DayRunRefusedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_chart_times(result)


@router.get("/paper", response_model=TickLabPaperState)
def ticklab_paper(request: Request) -> Any:
    """The paper session's state; ``idle`` until one is started."""
    session = getattr(request.app.state, "ticklab_paper", None)
    if session is None:
        return {
            "status": "idle",
            "message": "No paper session since the server started.",
            "started_at": None,
            "params": None,
            "run": None,
        }
    return _paper_state(session)


@router.post("/paper/start", response_model=TickLabPaperState)
def ticklab_paper_start(body: TickLabPaperStartRequest, request: Request) -> Any:
    """Trade today's picks on live quotes and simulated fills; no order leaves the server."""
    from tradex_brokers import PaperBroker
    from tradex_runtime.ticklab_day import DayRunRefusedError
    from tradex_runtime.ticklab_paper import PaperRefusedError, TickLabPaperSession

    state = request.app.state
    registry = getattr(state, "feed_registry", None)
    # A paper server without --data has a feed too, but no quotes ever arrive on it.
    if registry is None or isinstance(data_broker(state.session), PaperBroker):
        raise HTTPException(status_code=409, detail=_NO_FEED)
    with _PAPER_LOCK:
        session = getattr(state, "ticklab_paper", None)
        if session is None:
            session = state.ticklab_paper = TickLabPaperSession(state.session.bus, registry)
    try:
        session.start(**body.model_dump())
    except PaperRefusedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except DayRunRefusedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _paper_state(session)


@router.post("/paper/stop", response_model=TickLabPaperState)
def ticklab_paper_stop(request: Request) -> Any:
    """Stop the paper session, if any; its last state stays readable."""
    session = getattr(request.app.state, "ticklab_paper", None)
    if session is not None:
        session.stop()
    return ticklab_paper(request)


def _paper_state(session: Any) -> dict[str, Any]:
    state = session.state()
    if state["started_at"] is not None:
        state["started_at"] = _ist_to_utc_seconds(state["started_at"])
    if state["run"] is not None:
        _to_chart_times(state["run"])
    return state


def _to_chart_times(run: dict[str, Any]) -> dict[str, Any]:
    records = list(run["timeline"])
    for pick in run["picks"]:
        records += pick["fills"] + pick["rejected"] + pick["timeline"]
    for record in records:
        record["time"] = _ist_to_utc_seconds(record["time"])
    return run
