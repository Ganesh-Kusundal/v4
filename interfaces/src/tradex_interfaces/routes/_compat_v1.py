"""W3B T10: ``/v1/*`` compatibility router for the Node desk (deleted in 4c).

Created by W3B, registered by INT into the core app (``fastapi_app.py`` is
INT-owned — see the W3B report for the exact registration list). Handlers
read services from ``app.state`` under the same names the gateway used
(``config``, ``runtimes``, ``directory``, ``router``, ``history``,
``quotes``, ``depth``, ``chains``, ``expired``, ``news``, ``portfolio``,
``fundamentals``, ``hub``, ``metrics``, plus async ``run``/``run_history``
executor helpers). ``wire_compat_state`` populates them from runtimes;
``create_compat_app`` builds a standalone app with the gateway's ``_wire``
and ``_Metrics`` re-homed here (gateway ``app.py`` is deleted by this
workstream once this module carries them).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any

from fastapi import APIRouter, FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from tradex_http import keys_match
from tradex_market_data.config import FundamentalsConfig, GatewayConfig
from tradex_market_data.errors import (
    BadRequest,
    FundamentalsUnavailable,
    GatewayError,
    Unauthorized,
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
    from tradex_market_data.feed.hub import LiveHub
    from tradex_market_data.feed.router import MarketDataRouter
    from tradex_market_data.feed.snapshots import QuoteSnapshots
    from tradex_market_data.history import HistoryService
    from tradex_market_data.quotes import ChainService, DepthService, QuoteService
    from tradex_market_data.news import NewsService
    from tradex_market_data.expired import ExpiredService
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


@router.get("/v1/health")
async def health(request: Request) -> dict[str, Any]:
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
        return summary
    return {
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


@router.get("/v1/brokers")
async def brokers(request: Request) -> dict[str, Any]:
    runtimes_now = request.app.state.runtimes or {}
    cfg = request.app.state.config
    return {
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


@router.get("/v1/instruments/search")
async def instruments_search(
    request: Request, q: str, asset_class: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    return request.app.state.directory.search(
        q, asset_class=asset_class, limit=max(1, min(limit, 200))
    )


@router.get("/v1/instruments/resolve")
async def instruments_resolve(
    request: Request, q: str, asset_class: str | None = None
) -> dict[str, Any]:
    from tradex_market_data.directory import InstrumentDirectory

    resolved = request.app.state.directory.resolve(q, asset_class)
    return {
        **InstrumentDirectory.instrument_meta(
            resolved.instrument, resolved.brokers, resolved.lot_sizes
        ),
        "tick_size": request.app.state.directory.tick_size(resolved.instrument_id),
        "per_broker": {
            name: str(inst.instrument_id) if inst is not None else None
            for name, inst in resolved.per_broker.items()
        },
    }


@router.get("/v1/quote/{instrument_id}")
async def quote(
    request: Request, instrument_id: str, broker: str | None = None, allow_stale: bool = False
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.quotes.quote, instrument_id, broker, allow_stale=allow_stale
    )


class QuotesRequest(BaseModel):
    instruments: list[str] = Field(min_length=1, max_length=500)


@router.post("/v1/quotes")
async def quotes(
    request: Request, payload: QuotesRequest, broker: str | None = None
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.quotes.quotes, payload.instruments, broker
    )


@router.get("/v1/history/{instrument_id}")
async def history(
    request: Request, instrument_id: str, timeframe: str = "1m",
    from_: str | None = Query(default=None, alias="from"), to: str | None = None,
    source: str = "auto", broker: str | None = None, fill_gaps: bool = False,
) -> dict[str, Any]:
    end = _query_moment(to) if to else datetime.now(UTC)
    start = _query_moment(from_) if from_ else end - timedelta(days=5)
    return await request.app.state.run_history(
        request.app.state.history.history_wire,
        instrument_id, timeframe, start, end,
        source=source, broker=broker, fill_gaps=fill_gaps,
    )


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


@router.post("/v1/history/batch")
async def history_batch(
    request: Request, payload: HistoryBatchRequest
) -> list[dict[str, Any]]:
    requests = [item.model_dump() for item in payload.requests]
    return await request.app.state.run_history(
        request.app.state.history.batch, requests, fill_gaps=payload.fill_gaps
    )


@router.get("/v1/depth/{instrument_id}")
async def depth(
    request: Request, instrument_id: str, levels: int = 5, broker: str | None = None
) -> dict[str, Any]:
    if levels < 1 or levels > 30:
        raise BadRequest("levels must be between 1 and 30")
    return await request.app.state.run(
        request.app.state.depth.depth, instrument_id, levels, broker
    )


@router.get("/v1/option-chain/{underlying}")
async def option_chain(
    request: Request, underlying: str, expiry: str | None = None,
    live: bool = False, broker: str | None = None,
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.chains.option_chain, underlying, expiry,
        live=live, broker=broker,
    )


@router.get("/v1/futures/{underlying}")
async def futures(
    request: Request, underlying: str, broker: str | None = None
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.chains.futures, underlying, broker
    )


def _query_date(value: str | None, name: str) -> date:
    if not value:
        raise BadRequest(f"{name} is required (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise BadRequest(f"invalid {name}: {value!r}") from exc


@router.get("/v1/expired/options/{underlying}")
async def expired_options(
    request: Request, underlying: str, expiry: str, broker: str | None = None
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.expired.option_contracts, underlying, expiry, broker
    )


@router.get("/v1/expired/futures/{underlying}")
async def expired_futures(
    request: Request, underlying: str, expiry: str, broker: str | None = None
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.expired.future_contracts, underlying, expiry, broker
    )


@router.get("/v1/expired/candles")
async def expired_candles(
    request: Request, key: str, interval: str = "day",
    from_: str | None = Query(default=None, alias="from"), to: str | None = None,
    broker: str | None = None,
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.expired.candles, key, interval,
        _query_date(from_, "from"), _query_date(to, "to"), broker,
    )


@router.get("/v1/news")
async def news(
    request: Request, instruments: str = "", broker: str | None = None,
    page_size: int | None = Query(default=None, ge=1, le=50),
) -> dict[str, Any]:
    ids = [part.strip() for part in instruments.split(",") if part.strip()]
    return await request.app.state.run(request.app.state.news.news, ids, broker, page_size)


@router.get("/v1/portfolio")
async def portfolio(request: Request, broker: str | None = None) -> dict[str, Any]:
    return await request.app.state.run(request.app.state.portfolio.portfolio, broker)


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


@router.get("/v1/fundamentals/{instrument_id}")
async def fundamentals_single(
    request: Request, instrument_id: str, source: str | None = None,
    fields: str | None = None, refresh: bool = False,
) -> dict[str, Any]:
    svc = _fund_service(request)

    def call() -> dict[str, Any]:
        return svc.fundamentals(
            [instrument_id], fields=_field_subset(fields),
            source=_normalize_source(source), refresh=refresh, derive=svc._derive_ltp,
        )[0]

    return await request.app.state.run(call)


@router.post("/v1/fundamentals/batch")
async def fundamentals_batch(
    request: Request, body: _FundamentalsBatchBody
) -> dict[str, Any]:
    svc = _fund_service(request)
    fields = _field_subset(body.fields)
    source = _normalize_source(body.source)

    def call() -> list[dict[str, Any]]:
        if not body.instruments:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(body.instruments) > svc._config.batch_max:
            raise BadRequest(f"at most {svc._config.batch_max} instruments per request")
        svc.resolve_fields(fields)
        items: list[dict[str, Any]] = []
        for raw in body.instruments:
            try:
                items.append(
                    svc.fundamentals([raw], fields=fields, source=source,
                                     refresh=False, derive=svc._derive_ltp)[0]
                )
            except GatewayError as exc:
                items.append({"instrument": raw, "error": exc.to_envelope()["error"]})
        return items

    return {"items": await request.app.state.run(call)}


@router.get("/metrics")
async def metrics(request: Request) -> PlainTextResponse:
    store = request.app.state.metrics
    for name, runtime in (request.app.state.runtimes or {}).items():
        for bucket, row in (runtime.budget() or {}).items():
            for outcome in ("admitted", "paced", "refused"):
                store.set(f"budget_{name}_{bucket}_{outcome}_total", row[outcome])
    return PlainTextResponse(store.render())


@router.websocket("/v1/stream")
async def stream(ws: WebSocket) -> None:
    from tradex_market_data.feed.hub import _CONTROL_QUEUE_MAX, _TICK_QUEUE_MAX

    provided = ws.query_params.get("api_key") or ws.headers.get("x-api-key")
    try:
        _check_api_key(provided, ws.app.state.config)
    except Unauthorized:
        await ws.close(code=1008)
        return
    hub = ws.app.state.hub
    if hub.client_count() >= ws.app.state.config.max_ws_connections:
        await ws.close(code=1013)
        return
    await ws.accept()
    client_id = uuid.uuid4().hex
    queue: asyncio.Queue = asyncio.Queue(maxsize=_TICK_QUEUE_MAX)
    control: asyncio.Queue = asyncio.Queue(maxsize=_CONTROL_QUEUE_MAX)
    hub.add_client(client_id, asyncio.get_running_loop(), queue, control)
    await queue.put({"op": "status", **hub.status()})

    async def _send(frame: Any) -> None:
        await ws.send_json(frame)

    async def writer() -> None:
        while True:
            if hub.close_requested(client_id):
                await ws.close(code=1013)
                return
            done, pending = await asyncio.wait(
                {
                    asyncio.ensure_future(control.get()),
                    asyncio.ensure_future(queue.get()),
                },
                timeout=0.25, return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                await _send(task.result())

    async def reader() -> None:
        while True:
            raw = await ws.receive_json()
            op = raw.get("op") if isinstance(raw, dict) else None
            if op == "subscribe":
                try:
                    ack = await ws.app.state.run(
                        hub.subscribe, client_id,
                        raw.get("instruments") or [], raw.get("mode", "quote"),
                        raw.get("levels", 5), raw.get("timeframe", "1m"),
                    )
                except GatewayError as exc:
                    ack = {"op": "error", **exc.to_envelope()["error"]}
                await control.put(ack)
            elif op == "unsubscribe":
                try:
                    ack = await ws.app.state.run(
                        hub.unsubscribe, client_id,
                        raw.get("instruments"), raw.get("subscription_id"),
                    )
                except GatewayError as exc:
                    ack = {"op": "error", **exc.to_envelope()["error"]}
                await control.put(ack)
            elif op == "ping":
                await control.put({"op": "pong", "ts": int(datetime.now(UTC).timestamp() * 1000)})
            elif op == "status":
                await control.put({"op": "status", **hub.status()})
            else:
                await control.put(
                    {"op": "error", "code": "invalid_request", "message": "invalid frame"}
                )

    tasks = [asyncio.create_task(writer()), asyncio.create_task(reader())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        try:
            ws.app.state.executor.submit(hub.remove_client, client_id)
        except RuntimeError:
            pass


def _json_error(exc: GatewayError) -> JSONResponse:
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(max(1, int(exc.retry_after + 0.999)))
    return JSONResponse(exc.to_envelope(), status_code=exc.status, headers=headers)


def create_compat_app(
    config: GatewayConfig | None = None,
    runtimes: dict[str, Any] | None = None,
) -> FastAPI:
    """Standalone app carrying the compat router (gateway ``create_app`` re-home)."""
    cfg = (config or GatewayConfig.from_env()).validate()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.executor = ThreadPoolExecutor(
            max_workers=cfg.broker_workers, thread_name_prefix="compat-broker"
        )
        app.state.batch_executor = ThreadPoolExecutor(
            max_workers=cfg.broker_workers, thread_name_prefix="compat-batch"
        )
        app.state.history_executor = ThreadPoolExecutor(
            max_workers=max(2, cfg.broker_workers // 2), thread_name_prefix="compat-history"
        )
        app.state.run = partial(_run, app.state)
        app.state.run_history = partial(_run_history, app.state)
        if app.state.runtimes is None:
            app.state.runtimes = {}
        wire_compat_state(app)
        try:
            yield
        finally:
            app.state.hub.stop()
            for runtime in app.state.runtimes.values():
                runtime.close()
            for name in ("batch_executor", "history_executor", "executor"):
                ex = getattr(app.state, name, None)
                if ex is not None:
                    ex.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="TradeX compat", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = cfg
    app.state.runtimes = runtimes
    app.state.metrics = _Metrics()
    app.state.batch_executor = None
    app.state.history_executor = None
    app.state.executor = None
    app.state.run = partial(_run, app.state)
    app.state.run_history = partial(_run_history, app.state)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path == "/v1/health" or not (path.startswith("/v1/") or path == "/metrics"):
            return await call_next(request)
        try:
            _check_api_key(request.headers.get("x-api-key"), cfg)
        except GatewayError as exc:
            return _json_error(exc)
        app.state.metrics.inc("http_requests_total")
        return await call_next(request)

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, exc: GatewayError):
        return _json_error(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse(
            {"error": {"code": "invalid_request",
                       "message": "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                                            for e in exc.errors()),
                       "broker": None, "retryable": False, "retry_after": None}},
            status_code=400,
        )

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled compat error")
        return JSONResponse(
            {"error": {"code": "internal_error", "message": "internal server error",
                       "broker": None, "retryable": False, "retry_after": None}},
            status_code=500,
        )

    app.include_router(router)
    return app


__all__ = ["router", "create_compat_app", "wire_compat_state", "_Metrics"]
