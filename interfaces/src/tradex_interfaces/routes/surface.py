"""New ``/api/`` routes that replace several old ones (plan section 3.3).

These are the only routes born on the one wire convention: the instrument key
is ``instrument`` (``EXCHANGE:SYMBOL``), market times are epoch milliseconds
UTC, prices are JSON numbers, errors are ``{"error": {...}}``. Each is an
adapter over a service the session already holds; the old paths they replace
keep their old shapes until Phase 5 removes them.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from tradex_domain.constants import CAPABILITY_NAMES

from tradex_interfaces.contracts import CompatBrokerRow
from tradex_interfaces.routes.deps import (
    get_session,
    require_session,
    runtime_caps,
    session_own,
)

router = APIRouter(prefix="/api")

_SERVICE_NOT_WIRED = "market data is not wired for this session"


class MarketQuote(BaseModel):
    """``QuoteService`` payload, returned whole (``greeks``/``iv`` when present)."""

    model_config = ConfigDict(extra="allow")

    instrument: str
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: float | None = None
    oi: float | None = None
    prev_close: float | None = None
    ohlc: dict[str, float | None] | None = None
    ts: int | None = None
    broker: str | None = None


class MarketHistory(BaseModel):
    """``HistoryService`` wire dict. Each bar is ``{t, o, h, l, c, v}`` with
    ``t`` in epoch milliseconds."""

    model_config = ConfigDict(extra="allow")

    instrument: str
    timeframe: str
    source: str
    broker: str | None = None
    bars: list[dict[str, Any]]
    coverage: dict[str, Any]
    degraded: bool = False
    cached: bool = False


class SystemStatus(BaseModel):
    """Readiness, the data brokers with their health, who is asked first per
    capability, the order venue's capability flags, and the live feed."""

    status: str
    ready: bool
    brokers: list[CompatBrokerRow]
    primaries: dict[str, str]
    capabilities: dict[str, bool]
    feed: dict[str, Any]


def _service(request: Request, name: str) -> Any:
    service = getattr(request.app.state, name, None)
    if service is None:
        raise HTTPException(status_code=503, detail=_SERVICE_NOT_WIRED)
    return service


@router.get("/market/quotes/{instrument}", response_model=MarketQuote, tags=["market"])
async def market_quote(instrument: str, request: Request) -> Any:
    """One quote: 1 s cache, single flight, broker failover."""
    return await asyncio.to_thread(_service(request, "quotes").quote, instrument)


@router.get("/market/history/{instrument}", response_model=MarketHistory, tags=["market"])
async def market_history(
    instrument: str,
    timeframe: str = "1d",
    start_ms: int | None = Query(None, alias="from", description="epoch ms; default below"),
    end_ms: int | None = Query(None, alias="to", description="epoch ms; default now"),
    source: str = "auto",
    session: Any = Depends(require_session(404)),
) -> Any:
    """Bars, datalake first then broker. Without ``from`` the window is the
    last 365 days for daily and longer bars, else the last 30 days."""
    graph = session_own(session, "market_graph")
    if graph is None:
        raise HTTPException(status_code=503, detail=_SERVICE_NOT_WIRED)
    end = datetime.fromtimestamp(end_ms / 1000, UTC) if end_ms else datetime.now(UTC)
    if start_ms:
        start = datetime.fromtimestamp(start_ms / 1000, UTC)
    else:
        start = end - timedelta(days=365 if timeframe[-1:] in {"d", "w", "M"} else 30)
    return await asyncio.to_thread(
        graph.history.history_wire, instrument, timeframe, start, end, source=source
    )


@router.get("/system/status", response_model=SystemStatus, tags=["system"])
async def system_status(
    request: Request, session: Any | None = Depends(get_session)
) -> SystemStatus:
    state = request.app.state
    runtimes = getattr(state, "runtimes", None) or {}
    cfg = getattr(state, "config", None)
    ready = any(r.available for r in runtimes.values() if not r.exclusive)
    caps = getattr(getattr(session, "broker", None), "capabilities", None)
    feed = getattr(getattr(state, "feed_registry", None), "feed", None)
    supervisor = getattr(feed, "supervisor", None)
    return SystemStatus(
        status="ok" if ready else "degraded",
        ready=ready,
        brokers=[
            CompatBrokerRow(
                name=name, available=r.available, error=r.error, capabilities=runtime_caps(r),
                health=r.health.snapshot(), budget=r.budget(),
            )
            for name, r in runtimes.items()
        ],
        primaries={
            key: getattr(cfg, f"primary_{key}")
            for key in ("live", "quotes", "history", "depth", "chain")
            if cfg is not None
        },
        capabilities={name: bool(getattr(caps, name, False)) for name in CAPABILITY_NAMES},
        feed={
            "state": getattr(getattr(supervisor, "state", None), "value", None),
            "source": getattr(feed, "source", None),
        },
    )
