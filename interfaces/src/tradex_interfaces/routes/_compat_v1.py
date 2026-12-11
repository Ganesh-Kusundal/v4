"""Slimmed ``/v1/*`` compatibility surface (INT wave-4c merge).

W3B T10 shipped the full gateway-compatible router for the Node desk.
W4F deleted the Node backend and gateway shell; the merged UI still calls
exactly two compat paths — ``/v1/news`` (GlobalMarketNewsSection) and
``/v1/health`` (Runtime page) — plus ``/v1/brokers`` for broker caps. This
module keeps only those three routes (all other ``/v1/*`` handlers were
deleted in 4c; the UI uses core routes for quote/history/depth/options).
``wire_compat_state`` still builds the full service state from runtimes
(health reads hub/runtimes; news reads the news service via ``run``).
Full deletion waits for the UI repoint to core routes (follow-up).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import asdict
from datetime import date, datetime
from functools import partial
from typing import Any

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from tradex_http import keys_match
from tradex_market_data.config import FundamentalsConfig, GatewayConfig
from tradex_market_data.errors import (
    BadRequest,
    FundamentalsUnavailable,
    GatewayError,
    Unauthorized,
)

from tradex_interfaces.contracts import (
    CompatBrokersResponse,
    CompatHealthResponse,
    CompatNewsResponse,
)

log = logging.getLogger(__name__)


class _Metrics:
    """Prometheus-style counters (re-homed from gateway ``app._Metrics``)."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._values: dict[str, float] = {}
        self._lock = threading.Lock()

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + amount

    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._values[name] = value

    def render(self) -> str:
        with self._lock:
            rows = [
                f"{name if name.startswith('tradex_') else 'tradex_gateway_' + name} {value}"
                for name, value in (
                    *sorted(self._counts.items()),
                    *sorted(self._values.items()),
                )
            ]
        return "\n".join(rows) + "\n"


def _check_api_key(provided: str | None, config: GatewayConfig) -> None:
    if config.api_key is None:
        if config.allow_anon:
            return
        raise Unauthorized("gateway API key is not configured")
    if provided is None or not keys_match(provided, config.api_key):
        raise Unauthorized("invalid API key")


async def _run_in_executor(state: Any, executor: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    from tradex_market_data.errors import BrokerUnavailable

    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(executor, partial(fn, *args, **kwargs)),
            state.config.request_timeout,
        )
    except TimeoutError as exc:
        raise BrokerUnavailable("request timed out") from exc


async def _run(state: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await _run_in_executor(state, state.executor, fn, *args, **kwargs)


async def _run_history(state: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    executor = getattr(state, "history_executor", None) or state.executor
    return await _run_in_executor(state, executor, fn, *args, **kwargs)


def _query_moment(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise BadRequest(f"invalid timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise BadRequest("timestamp must include a UTC offset")
    return parsed


def wire_compat_state(app: FastAPI) -> None:
    """Populate ``app.state`` services from ``app.state.runtimes``/``config``."""
    from tradex_market_data.directory import InstrumentDirectory
    from tradex_market_data.expired import ExpiredService
    from tradex_market_data.feed.hub import LiveHub
    from tradex_market_data.feed.router import MarketDataRouter
    from tradex_market_data.feed.snapshots import QuoteSnapshots
    from tradex_market_data.history import HistoryService
    from tradex_market_data.news import NewsService
    from tradex_market_data.quotes import ChainService, DepthService, QuoteService
    from tradex_runtime.broker_portfolio import PortfolioService

    runtimes: dict[str, Any] = app.state.runtimes or {}
    cfg: GatewayConfig = app.state.config
    # No session boot here (T4): INT supplies the core's already-booted
    # runtimes; building sessions is runtime's data_only half (W3A diff).
    app.state.runtimes = runtimes
    if "yahoo" not in runtimes:
        from tradex_market_data.yahoo import YahooConfig, build_yahoo_runtime

        yahoo = build_yahoo_runtime(
            getattr(app.state, "yahoo_config", None) or YahooConfig.from_env(),
            transport=getattr(app.state, "yahoo_transport", None),
        )
        if yahoo is not None:
            runtimes["yahoo"] = yahoo
    directory = InstrumentDirectory(runtimes)
    metrics = getattr(app.state, "metrics", None) or _Metrics()
    app.state.metrics = metrics
    router = MarketDataRouter(cfg, runtimes, on_event=metrics.inc)
    snapshots = QuoteSnapshots(ttl=cfg.quote_ttl_seconds, max_stale=cfg.stale_if_error_seconds)
    quotes = QuoteService(directory, router, cfg.quote_fallback_cap, snapshots=snapshots)

    def record_stream_quote(payload: dict[str, Any]) -> None:
        snapshots.put(payload, source="stream")

    hub = LiveHub(
        cfg, router, directory, runtimes,
        on_event=metrics.inc, on_gauge=metrics.set, quote_sink=record_stream_quote,
    )
    app.state.directory = directory
    app.state.router = router
    app.state.hub = hub
    app.state.history = HistoryService(
        directory, router,
        executor=getattr(app.state, "batch_executor", None),
        timeout=cfg.request_timeout * 0.9,
    )
    app.state.quotes = quotes
    app.state.depth = DepthService(directory, router, live_depth=hub.latest_depth)
    app.state.chains = ChainService(directory, router, quotes)
    app.state.expired = ExpiredService(directory, router)
    app.state.news = NewsService(directory, router)
    app.state.portfolio = PortfolioService(cfg, runtimes, quotes)
    fund_cfg = getattr(app.state, "fund_config", None) or FundamentalsConfig.from_env()
    if fund_cfg.enabled:
        from tradex_market_data.fundamentals.providers import build_providers
        from tradex_market_data.fundamentals.service import FundamentalsService
        from tradex_market_data.fundamentals.store import FundamentalsStore

        yflag, nflag = fund_cfg.provider_flags()
        app.state.fundamentals = FundamentalsService(
            directory, FundamentalsStore(fund_cfg.store_dir),
            build_providers(yahoo_enabled=yflag, nse_enabled=nflag), fund_cfg, quotes=quotes,
        )
    else:
        app.state.fundamentals = None


router = APIRouter()


def _caps(runtime: Any) -> Any:
    capabilities = runtime.capabilities
    if capabilities is None:
        return None
    if isinstance(capabilities, (list, tuple)):
        return list(capabilities)
    try:
        data = asdict(capabilities)
    except TypeError:
        return {
            key: getattr(capabilities, key)
            for key in dir(capabilities) if not key.startswith("_")
            and not callable(getattr(capabilities, key, None))
        }
    return {k: list(v) if isinstance(v, tuple) else v for k, v in data.items()}


@router.get(
    "/v1/health",
    response_model=CompatHealthResponse,
    response_model_exclude_none=True,
)
async def compat_health(request: Request) -> CompatHealthResponse:
    runtimes_now = request.app.state.runtimes or {}
    ready = any(r.available for r in runtimes_now.values() if not r.exclusive)
    hub = getattr(request.app.state, "hub", None)
    if hub is not None:
        feed_status = hub.status()
        if feed_status["state"] == "halted" and feed_status["instruments"] > 0:
            ready = False
    summary = {"status": "ok" if ready else "degraded", "ready": ready}
    try:
        _check_api_key(request.headers.get("x-api-key"), request.app.state.config)
    except GatewayError:
        return CompatHealthResponse.model_validate(summary)
    return CompatHealthResponse.model_validate(
        {
            **summary,
            "brokers": [
                {
                    "name": name, "available": r.available, "error": r.error,
                    "health": r.health.snapshot(), "budget": r.budget(),
                }
                for name, r in runtimes_now.items()
            ],
            "feed": hub.status() if hub is not None else {},
        }
    )


@router.get("/v1/brokers", response_model=CompatBrokersResponse)
async def brokers(request: Request) -> CompatBrokersResponse:
    runtimes_now = request.app.state.runtimes or {}
    cfg = request.app.state.config
    return CompatBrokersResponse.model_validate(
        {
            "brokers": [
                {
                    "name": name, "available": r.available, "error": r.error,
                    "capabilities": _caps(r), "health": r.health.snapshot(), "budget": r.budget(),
                }
                for name, r in runtimes_now.items()
            ],
            "primaries": {
                "live": cfg.primary_live, "quotes": cfg.primary_quotes,
                "history": cfg.primary_history, "depth": cfg.primary_depth,
                "chain": cfg.primary_chain,
            },
        }
    )








class QuotesRequest(BaseModel):
    instruments: list[str] = Field(min_length=1, max_length=500)






class HistoryRequest(BaseModel):
    model_config = {"populate_by_name": True}

    instrument_id: str
    timeframe: str = "1m"
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    fill_gaps: bool | None = None
    broker: str | None = None


class HistoryBatchRequest(BaseModel):
    requests: list[HistoryRequest] = Field(min_length=1, max_length=200)
    fill_gaps: bool = False










def _query_date(value: str | None, name: str) -> date:
    if not value:
        raise BadRequest(f"{name} is required (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise BadRequest(f"invalid {name}: {value!r}") from exc








@router.get("/v1/news", response_model=CompatNewsResponse)
async def news(
    request: Request, instruments: str = "", broker: str | None = None,
    page_size: int | None = Query(default=None, ge=1, le=50),
) -> CompatNewsResponse:
    ids = [part.strip() for part in instruments.split(",") if part.strip()]
    payload = await request.app.state.run(request.app.state.news.news, ids, broker, page_size)
    return CompatNewsResponse.model_validate(payload)




class _FundamentalsBatchBody(BaseModel):
    instruments: list[str]
    source: str | None = None
    fields: str | None = None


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










def _json_error(exc: GatewayError) -> JSONResponse:
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(max(1, int(exc.retry_after + 0.999)))
    return JSONResponse(exc.to_envelope(), status_code=exc.status, headers=headers)




__all__ = ["router", "wire_compat_state", "_Metrics"]
