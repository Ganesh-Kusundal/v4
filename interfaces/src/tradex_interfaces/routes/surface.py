"""New ``/api/`` routes that replace several old ones (plan section 3.3).

These are the only routes born on the one wire convention: the instrument key
is ``instrument`` (``EXCHANGE:SYMBOL``), market times are epoch milliseconds
UTC, prices are JSON numbers, errors are ``{"error": {...}}``. Each is an
adapter over a service the session already holds; the old paths they replace
keep their old shapes until Phase 5 removes them.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from tradex_domain.constants import CAPABILITY_NAMES
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import BadRequest, FundamentalsUnavailable

from tradex_interfaces.contracts import CompatBrokerRow
from tradex_interfaces.routes.deps import (
    get_session,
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
    change_pct: float | None = None
    ohlc: dict[str, float | None] | None = None
    ts: int | None = None
    broker: str | None = None


class BatchQuotesRequest(BaseModel):
    """Batch quote request for up to 500 instruments."""

    instruments: list[str] = Field(..., min_length=1, max_length=500)
    broker: str | None = None
    max_age_seconds: float = Field(default=4.0, ge=0.0, le=60.0)


class BatchQuotesResponse(BaseModel):
    """Batch quote response mapping instrument id -> MarketQuote."""

    model_config = ConfigDict(extra="allow")

    quotes: dict[str, MarketQuote]
    errors: dict[str, dict[str, Any]]
    count: int
    ts: int


class LiveSyncStatusResponse(BaseModel):
    """Status of startup catch-up and live 1-minute incremental sync."""

    model_config = ConfigDict(extra="allow")

    enabled: bool
    state: str
    broker: str | None = None
    universe_count: int = 0
    poll_interval_s: float = 5.0
    catchup_started_at: str | None = None
    catchup_finished_at: str | None = None
    catchup_cutoff_ist: str | None = None
    catchup_report: dict[str, Any] | None = None
    catchup_retry_at: str | None = None
    catchup_in_progress: bool = False
    catchup_error: str | None = None
    last_quote_poll_at: str | None = None
    last_quote_count: int = 0
    last_quote_error_count: int = 0
    last_bar_minute: str | None = None
    bars_written_total: int = 0
    bars_skipped_incomplete: int = 0
    bars_pending: int = 0
    bars_rejected: int = 0
    last_error: str | None = None
    write_error: str | None = None
    quote_error: str | None = None


class QuotesRequest(BaseModel):
    instruments: list[str] = Field(min_length=1, max_length=500)


class QuotesResponse(BaseModel):
    quotes: dict[str, MarketQuote]
    errors: dict[str, dict[str, Any]]


class BatchHistoryItemRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    instrument: str | None = None
    instrument_id: str | None = None
    timeframe: str = "1m"
    from_: int | str | None = Field(default=None, alias="from")
    to: int | str | None = None
    source: str = "auto"
    fill_gaps: bool | None = None
    broker: str | None = None

    @model_validator(mode="after")
    def _require_target(self) -> BatchHistoryItemRequest:
        target = (self.instrument or self.instrument_id or "").strip()
        if not target:
            raise ValueError("instrument or instrument_id is required")
        return self


class BatchHistoryRequest(BaseModel):
    requests: list[BatchHistoryItemRequest] = Field(min_length=1, max_length=200)
    fill_gaps: bool = False


class BatchHistoryItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument: str | None = None
    instrument_id: str | None = None
    timeframe: str | None = None
    source: str | None = None
    broker: str | None = None
    bars: list[dict[str, Any]] | None = None
    coverage: dict[str, Any] | None = None
    degraded: bool | None = None
    cached: bool | None = None
    error: dict[str, Any] | None = None


class ResolvedInstrumentResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument_id: str
    symbol: str
    exchange: str
    asset_class: str
    expiry: str | None = None
    strike: str | None = None
    right: str | None = None
    brokers: list[str]
    lot_sizes: dict[str, int | None] | None = None
    tick_size: float | None = None
    per_broker: dict[str, str | None]


class MarketDepthResponse(BaseModel):
    instrument: str
    requested_levels: int
    delivered_levels: int
    bids: list[list[float | None]]
    asks: list[list[float | None]]
    ts: int | None = None
    broker: str | None = None
    source: str
    degraded: bool = False


class ExpiredContractsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    underlying: str
    expiry: str
    kind: str
    contracts: list[dict[str, Any]]
    broker: str


class ExpiredCandlesResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    key: str
    interval: str
    from_: str = Field(alias="from")
    to: str
    candles: list[dict[str, Any]]
    broker: str


class FundamentalsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument: str
    fields: dict[str, Any]
    coverage: dict[str, Any] | None = None
    degraded: bool = False
    cached: bool = False
    derived: dict[str, Any] | None = None


class BatchFundamentalsRequest(BaseModel):
    instruments: list[str]
    source: str | None = None
    fields: str | None = None


class FundamentalsBatchItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument: str
    fields: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class BatchFundamentalsResponse(BaseModel):
    items: list[FundamentalsBatchItem]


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


async def _run_sync(
    request: Request, fn: Any, *args: Any, history: bool = False, **kwargs: Any
) -> Any:
    runner = (
        getattr(request.app.state, "run_history", None)
        if history
        else getattr(request.app.state, "run", None)
    )
    if runner is None and history:
        runner = getattr(request.app.state, "run", None)
    if callable(runner):
        return await runner(fn, *args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)


def _history_service(request: Request, session: Any | None) -> Any:
    svc = getattr(request.app.state, "history", None)
    if svc is not None:
        return svc
    graph = session_own(session, "market_graph") if session is not None else None
    if graph is not None and getattr(graph, "history", None) is not None:
        return graph.history
    raise HTTPException(status_code=503, detail=_SERVICE_NOT_WIRED)


def _moment_to_iso(value: int | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    return str(value)


def _query_date(value: str | None, name: str) -> date:
    if not value:
        raise BadRequest(f"{name} is required (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise BadRequest(f"invalid {name}: {value!r}") from exc


def _fund_service(request: Request) -> Any:
    svc = getattr(request.app.state, "fundamentals", None)
    if svc is None:
        raise FundamentalsUnavailable("fundamentals disabled")
    return svc


def _field_subset(fields: str | None) -> list[str] | None:
    subset = [part.strip() for part in (fields or "").split(",") if part.strip()]
    return subset or None


def _normalize_source(source: str | None) -> str | None:
    return (source or "").strip().lower() or None


@router.get(
    "/market/instruments/resolve",
    response_model=ResolvedInstrumentResponse,
    tags=["market"],
)
async def market_instrument_resolve(
    request: Request, q: str, asset_class: str | None = None
) -> Any:
    """Resolve a symbol or canonical instrument ID across configured brokers."""
    directory = _service(request, "directory")

    def call() -> dict[str, Any]:
        resolved = directory.resolve(q, asset_class)
        return {
            **InstrumentDirectory.instrument_meta(
                resolved.instrument, resolved.brokers, resolved.lot_sizes
            ),
            "tick_size": directory.tick_size(resolved.instrument_id),
            "per_broker": {
                name: str(inst.instrument_id) if inst is not None else None
                for name, inst in resolved.per_broker.items()
            },
        }

    return await _run_sync(request, call)


@router.get("/market/quotes/{instrument}", response_model=MarketQuote, tags=["market"])
async def market_quote(
    instrument: str,
    request: Request,
    broker: str | None = None,
    allow_stale: bool = False,
) -> Any:
    """One quote: 1 s cache, single flight, broker failover."""
    return await _run_sync(
        request,
        _service(request, "quotes").quote,
        instrument,
        broker,
        allow_stale=allow_stale,
    )


@router.post("/market/quotes", response_model=QuotesResponse, tags=["market"])
async def market_quotes(
    request: Request, payload: QuotesRequest, broker: str | None = None
) -> Any:
    """Batch quotes for up to 500 instruments with per-instrument partial errors."""
    return await _run_sync(
        request, _service(request, "quotes").quotes, payload.instruments, broker
    )


@router.post("/market/quotes/batch", response_model=BatchQuotesResponse, tags=["market"])
async def market_quotes_batch(body: BatchQuotesRequest, request: Request) -> Any:
    """Batch quotes for up to 500 instruments, reusing fresh snapshots when available."""
    cleaned = [str(item).strip() for item in body.instruments if str(item).strip()]
    if not cleaned:
        raise HTTPException(status_code=422, detail="instruments must contain at least one symbol")
    if len(cleaned) > 500:
        raise HTTPException(status_code=422, detail="maximum 500 instruments per batch")
    res = await asyncio.to_thread(
        _service(request, "quotes").quotes,
        cleaned,
        body.broker,
        max_age_seconds=body.max_age_seconds,
    )
    quotes = res.get("quotes", {}) if isinstance(res, dict) else {}
    errors = res.get("errors", {}) if isinstance(res, dict) else {}
    return {
        "quotes": quotes,
        "errors": errors,
        "count": len(quotes),
        "ts": int(datetime.now(UTC).timestamp() * 1000),
    }


@router.get("/market/live-sync/status", response_model=LiveSyncStatusResponse, tags=["market"])
async def live_sync_status(request: Request) -> LiveSyncStatusResponse:
    """Status of startup historical catch-up and live 1-minute incremental sync."""
    syncer = getattr(request.app.state, "live_syncer", None)
    if syncer is None:
        return LiveSyncStatusResponse(enabled=False, state="disabled")
    return LiveSyncStatusResponse(**syncer.status())


@router.get("/market/history/{instrument}", response_model=MarketHistory, tags=["market"])
async def market_history(
    instrument: str,
    request: Request,
    timeframe: str = "1d",
    start_ms: int | None = Query(None, alias="from", description="epoch ms; default below"),
    end_ms: int | None = Query(None, alias="to", description="epoch ms; default now"),
    source: str = "auto",
    broker: str | None = None,
    fill_gaps: bool = False,
    session: Any | None = Depends(get_session),
) -> Any:
    """Bars, datalake first then broker. Without ``from`` the window is the
    last 365 days for daily and longer bars, else the last 30 days."""
    history_svc = _history_service(request, session)
    end = datetime.fromtimestamp(end_ms / 1000, UTC) if end_ms else datetime.now(UTC)
    if start_ms:
        start = datetime.fromtimestamp(start_ms / 1000, UTC)
    else:
        start = end - timedelta(days=365 if timeframe[-1:] in {"d", "w", "M"} else 30)
    return await _run_sync(
        request,
        history_svc.history_wire,
        instrument,
        timeframe,
        start,
        end,
        source=source,
        broker=broker,
        fill_gaps=fill_gaps,
        history=True,
    )


@router.post("/market/history/batch", response_model=list[BatchHistoryItem], tags=["market"])
async def market_history_batch(
    request: Request,
    payload: BatchHistoryRequest,
    session: Any | None = Depends(get_session),
) -> Any:
    """Batch historical bars (up to 200 items) with per-item partial failure."""
    history_svc = _history_service(request, session)
    normalized: list[dict[str, Any]] = []
    for item in payload.requests:
        entry: dict[str, Any] = {
            "instrument_id": (item.instrument or item.instrument_id or "").strip(),
            "timeframe": item.timeframe,
            "from_": _moment_to_iso(item.from_),
            "to": _moment_to_iso(item.to),
            "source": item.source,
            "broker": item.broker,
        }
        if item.fill_gaps is not None:
            entry["fill_gaps"] = item.fill_gaps
        normalized.append(entry)
    return await _run_sync(
        request, history_svc.batch, normalized, fill_gaps=payload.fill_gaps, history=True
    )


@router.get("/market/depth/{instrument}", response_model=MarketDepthResponse, tags=["market"])
async def market_depth(
    request: Request,
    instrument: str,
    levels: int = 5,
    broker: str | None = None,
) -> Any:
    """Order book depth (1-30 levels; serves live cache for >5 levels when active)."""
    if levels < 1 or levels > 30:
        raise BadRequest("levels must be between 1 and 30")
    return await _run_sync(
        request, _service(request, "depth").depth, instrument, levels, broker
    )


@router.get(
    "/market/expired/options/{underlying}",
    response_model=ExpiredContractsResponse,
    tags=["market"],
)
async def market_expired_options(
    request: Request,
    underlying: str,
    expiry: str,
    broker: str | None = None,
) -> Any:
    """Expired option contracts for an underlying and expiry date (YYYY-MM-DD)."""
    return await _run_sync(
        request, _service(request, "expired").option_contracts, underlying, expiry, broker
    )


@router.get(
    "/market/expired/futures/{underlying}",
    response_model=ExpiredContractsResponse,
    tags=["market"],
)
async def market_expired_futures(
    request: Request,
    underlying: str,
    expiry: str,
    broker: str | None = None,
) -> Any:
    """Expired future contracts for an underlying and expiry date (YYYY-MM-DD)."""
    return await _run_sync(
        request, _service(request, "expired").future_contracts, underlying, expiry, broker
    )


@router.get(
    "/market/expired/candles",
    response_model=ExpiredCandlesResponse,
    tags=["market"],
)
async def market_expired_candles(
    request: Request,
    key: str,
    interval: str = "day",
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    broker: str | None = None,
) -> Any:
    """Historical candles for an expired contract key."""
    return await _run_sync(
        request,
        _service(request, "expired").candles,
        key,
        interval,
        _query_date(from_, "from"),
        _query_date(to, "to"),
        broker,
    )


@router.get(
    "/market/fundamentals/{instrument}",
    response_model=FundamentalsResponse,
    tags=["market"],
)
async def market_fundamentals_single(
    request: Request,
    instrument: str,
    source: str | None = None,
    fields: str | None = None,
    refresh: bool = False,
) -> Any:
    """Company fundamentals with store-first caching and live LTP derivation."""
    svc = _fund_service(request)

    def call() -> dict[str, Any]:
        return svc.fundamentals(
            [instrument],
            fields=_field_subset(fields),
            source=_normalize_source(source),
            refresh=refresh,
            derive=svc._derive_ltp,
        )[0]

    return await _run_sync(request, call)


@router.post(
    "/market/fundamentals/batch",
    response_model=BatchFundamentalsResponse,
    tags=["market"],
)
async def market_fundamentals_batch(
    request: Request, body: BatchFundamentalsRequest
) -> Any:
    """Batch fundamentals with upfront field/size checks and per-instrument errors."""
    from tradex_market_data.errors import GatewayError

    svc = _fund_service(request)
    fields = _field_subset(body.fields)
    source = _normalize_source(body.source)

    def call() -> dict[str, Any]:
        if not body.instruments:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(body.instruments) > svc._config.batch_max:
            raise BadRequest(f"at most {svc._config.batch_max} instruments per request")
        svc.resolve_fields(fields)
        items: list[dict[str, Any]] = []
        for raw in body.instruments:
            try:
                items.append(
                    svc.fundamentals(
                        [raw],
                        fields=fields,
                        source=source,
                        refresh=False,
                        derive=svc._derive_ltp,
                    )[0]
                )
            except GatewayError as exc:
                items.append({"instrument": raw, "error": exc.to_envelope()["error"]})
        return {"items": items}

    return await _run_sync(request, call)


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
