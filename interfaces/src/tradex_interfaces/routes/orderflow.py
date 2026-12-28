"""Order flow: book heatmap, inferred trades and volume profile of a few instruments."""

from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from tradex_domain.errors import CapabilityNotSupportedError
from tradex_domain.instruments import instrument_from_id
from tradex_domain.value_objects import InstrumentId

from tradex_interfaces.contracts import (
    OrderFlowSnapshot,
    OrderFlowUnwatchRequest,
    OrderFlowWatchRequest,
    OrderFlowWatchResponse,
)
from tradex_interfaces.routes.deps import live_feed_registry

router = APIRouter(prefix="/api/orderflow", tags=["orderflow"])

_LOCK = threading.Lock()


@router.post("/watch", response_model=OrderFlowWatchResponse)
def orderflow_watch(body: OrderFlowWatchRequest, request: Request) -> Any:
    """Start watching on the live feed, or on a made-up market with ``demo``."""
    from tradex_runtime.orderflow import WatchLimitError

    instrument = _instrument_id(body.instrument)
    if not body.demo:
        live_feed_registry(request)
    directory = getattr(request.app.state, "directory", None)
    tick_size = directory.tick_size(instrument) if directory is not None else None
    service = _service(request)
    try:
        service.watch(instrument, demo=body.demo, tick_size=tick_size)
    except WatchLimitError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (CapabilityNotSupportedError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"watching": service.watching()}


@router.post("/unwatch", response_model=OrderFlowWatchResponse)
def orderflow_unwatch(body: OrderFlowUnwatchRequest, request: Request) -> Any:
    """Stop watching; fine when it was not watched."""
    service = _service(request)
    service.unwatch(_instrument_id(body.instrument))
    return {"watching": service.watching()}


@router.get("/{instrument}", response_model=OrderFlowSnapshot)
def orderflow_snapshot(
    instrument: str, request: Request, since_t: float = 0, since_trade: int = 0
) -> Any:
    """The whole window, or with the cursors only what is new."""
    snapshot = _service(request).snapshot(_instrument_id(instrument), since_t, since_trade)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=f"{instrument} is not being watched")
    return snapshot


def _instrument_id(raw: str) -> str:
    try:
        return str(instrument_from_id(InstrumentId.parse(raw)).instrument_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"bad instrument {raw!r}: {exc}") from exc


def _service(request: Request) -> Any:
    from tradex_runtime.orderflow import OrderFlowService

    state = request.app.state
    with _LOCK:
        if getattr(state, "orderflow", None) is None:
            state.orderflow = OrderFlowService(
                getattr(state.session, "bus", None), getattr(state, "feed_registry", None)
            )
        return state.orderflow
