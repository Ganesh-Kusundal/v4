"""FastAPI application factory: lifespan, guards, error envelopes, wiring."""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from tradex_gateway.auth import SlidingWindow, TokenBucket, check_api_key, identity_for
from tradex_market_data.feed.broker_runtime import BrokerRuntime, build_runtimes
from tradex_market_data.config import FundamentalsConfig, GatewayConfig, load_local_env
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import ConsumerRateLimited, GatewayError
from tradex_market_data.expired import ExpiredService
from tradex_market_data.fundamentals.service import FundamentalsService
from tradex_market_data.history import HistoryService
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.quotes import ChainService, DepthService, QuoteService
from tradex_market_data.news import NewsService
from tradex_runtime.broker_portfolio import PortfolioService
from tradex_market_data.feed.router import MarketDataRouter
from tradex_gateway.routes import (
    chains,
    depth,
    expired,
    fundamentals,
    health,
    history,
    instruments,
    metrics,
    news,
    portfolio,
    quotes,
    stream,
)
from tradex_gateway.routes.deps import _run, _run_history
from tradex_market_data.feed.snapshots import QuoteSnapshots
from tradex_market_data.yahoo import YahooConfig, build_yahoo_runtime

log = logging.getLogger(__name__)


class _Metrics:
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
                f"tradex_gateway_{name} {value}"
                for name, value in (
                    *sorted(self._counts.items()),
                    *sorted(self._values.items()),
                )
            ]
        return "\n".join(rows) + "\n"


def create_app(
    config: GatewayConfig | None = None,
    runtimes: dict[str, BrokerRuntime] | None = None,
) -> FastAPI:
    cfg = (config or GatewayConfig.from_env()).validate()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.executor = ThreadPoolExecutor(
            max_workers=cfg.broker_workers, thread_name_prefix="gateway-broker"
        )
        # History batches fan out here, never into app.state.executor: the
        # batch route occupies a request-pool worker while it waits for its
        # children, so children queued into that pool can never start once
        # every request worker is a waiting parent (pool exhaustion, no
        # timeout). This pool is long-lived and bounded like the request pool.
        app.state.batch_executor = ThreadPoolExecutor(
            max_workers=cfg.broker_workers, thread_name_prefix="gateway-batch"
        )
        # History gets its own small pool, decoupled from live rotation:
        # switch storms must not be able to starve /v1/history.
        app.state.history_executor = ThreadPoolExecutor(
            max_workers=max(2, cfg.broker_workers // 2),
            thread_name_prefix="gateway-history",
        )
        if app.state.runtimes is None:
            load_local_env()
            app.state.runtimes = await asyncio.get_running_loop().run_in_executor(
                app.state.executor, partial(build_runtimes, cfg)
            )  # boot is deliberately not bounded by request_timeout
        _wire(app)
        try:
            yield
        finally:
            app.state.hub.stop()
            for runtime in app.state.runtimes.values():
                runtime.close()
            batch_executor = getattr(app.state, "batch_executor", None)
            if batch_executor is not None:
                batch_executor.shutdown(wait=False, cancel_futures=True)
            history_executor = getattr(app.state, "history_executor", None)
            if history_executor is not None:
                history_executor.shutdown(wait=False, cancel_futures=True)
            app.state.executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="TradeX Broker Gateway",
        version="0.1.0",
        lifespan=lifespan,
        # Data-only API, not a browser client: don't serve unauthenticated docs.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = cfg
    # No ``app.state.fund_config`` here: at ``create_app`` time the lifespan has not
    # run ``load_local_env()`` yet, so an env read now would silently ignore every
    # ``FUND_*`` key in ``.env.local``. ``_wire`` builds the config after env load
    # (getattr first, so tests can pin one).
    app.state.runtimes = runtimes
    app.state.batch_executor = None
    app.state.history_executor = None
    app.state.metrics = _Metrics()
    app.state.limiter = TokenBucket(cfg.rest_rate_per_second, cfg.rest_burst)
    if cfg.rest_per_minute > 0:
        app.state.minute_limiter = SlidingWindow(cfg.rest_per_minute)
    else:
        app.state.minute_limiter = None
    app.state.run = partial(_run, app.state)
    app.state.run_history = partial(_run_history, app.state)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path == "/v1/health" or not (path.startswith("/v1/") or path == "/metrics"):
            return await call_next(request)
        provided = request.headers.get("x-api-key")
        try:
            check_api_key(provided, cfg)
        except GatewayError as exc:
            return _json(exc)
        if path == "/metrics":
            # Scrapes are authenticated but never consume consumer quota.
            return await call_next(request)
        identity = identity_for(
            provided,
            request.client.host if request.client is not None else None,
            request.headers.get("x-client-id"),
        )
        allowed, retry_after = app.state.limiter.consume(identity)
        if not allowed:
            return _json(
                ConsumerRateLimited(
                    "consumer rate limit exceeded", retry_after=round(retry_after, 2)
                )
            )
        if app.state.minute_limiter is not None:
            allowed, retry_after = app.state.minute_limiter.consume(identity)
            if not allowed:
                return _json(
                    ConsumerRateLimited(
                        "consumer rate limit exceeded", retry_after=round(retry_after, 2)
                    )
                )
        app.state.metrics.inc("http_requests_total")
        return await call_next(request)

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, exc: GatewayError):
        return _json(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse(
            {
                "error": {
                    "code": "invalid_request",
                    # loc + msg only: str(exc) and each error's 'input' carry raw caller values.
                    "message": "; ".join(
                        f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                        for e in exc.errors()
                    ),
                    "broker": None,
                    "retryable": False,
                    "retry_after": None,
                }
            },
            status_code=400,
        )

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled gateway error")
        return JSONResponse(
            {
                "error": {
                    "code": "internal_error",
                    "message": "internal server error",
                    "broker": None,
                    "retryable": False,
                    "retry_after": None,
                }
            },
            status_code=500,
        )

    app.include_router(health.router)
    app.include_router(instruments.router)
    app.include_router(history.router)
    app.include_router(quotes.router)
    app.include_router(depth.router)
    app.include_router(chains.router)
    app.include_router(metrics.router)
    app.include_router(stream.router)
    app.include_router(expired.router)
    app.include_router(news.router)
    app.include_router(portfolio.router)
    app.include_router(fundamentals.router)

    return app


def _wire(app: FastAPI) -> None:
    runtimes: dict[str, BrokerRuntime] = app.state.runtimes
    cfg: GatewayConfig = app.state.config
    if "yahoo" not in runtimes:
        # An injected Yahoo runtime is kept. Assigning over it handed the caller a
        # runtime built on the module's real ``_urllib_transport`` unless it also set
        # ``app.state.yahoo_transport`` — a supposedly-fake process opening live
        # sockets to the provider. Building one that is then thrown away is not
        # harmless either: ``YahooBroker.__init__`` republishes the process-wide
        # ``yahoo`` rate limiter, so the discarded runtime would steal the injected
        # one's budget.
        yahoo = build_yahoo_runtime(
            getattr(app.state, "yahoo_config", None) or YahooConfig.from_env(),
            transport=getattr(app.state, "yahoo_transport", None),
        )
        if yahoo is not None:
            runtimes["yahoo"] = yahoo
    directory = InstrumentDirectory(runtimes)
    router = MarketDataRouter(cfg, runtimes, on_event=app.state.metrics.inc)
    snapshots = QuoteSnapshots(ttl=cfg.quote_ttl_seconds, max_stale=cfg.stale_if_error_seconds)
    quotes = QuoteService(directory, router, cfg.quote_fallback_cap, snapshots=snapshots)

    def record_stream_quote(payload: dict[str, Any]) -> None:
        # ``LiveHub`` wants a sink that answers nothing: ``snapshots.put`` returns the
        # stored quote, so the stream path calls it through a statement, not a lambda.
        snapshots.put(payload, source="stream")

    hub = LiveHub(
        cfg,
        router,
        directory,
        runtimes,
        on_event=app.state.metrics.inc,
        on_gauge=app.state.metrics.set,
        quote_sink=record_stream_quote,
    )
    app.state.directory = directory
    app.state.router = router
    # The batch path gets the dedicated pool, not app.state.executor: batch()
    # is itself executed on the request pool by the route and blocks there.
    # inner budget must fire before the outer _run deadline, or a slow batch is all-or-nothing
    app.state.history = HistoryService(
        directory, router, executor=app.state.batch_executor, timeout=cfg.request_timeout * 0.9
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
        from tradex_market_data.fundamentals.store import FundamentalsStore

        yflag, nflag = fund_cfg.provider_flags()
        providers = build_providers(yahoo_enabled=yflag, nse_enabled=nflag)
        store = FundamentalsStore(fund_cfg.store_dir)
        app.state.fundamentals = FundamentalsService(
            directory, store, providers, fund_cfg, quotes=quotes
        )
    else:
        app.state.fundamentals = None
    app.state.hub = hub


def _json(exc: GatewayError) -> JSONResponse:
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(max(1, int(exc.retry_after + 0.999)))
    return JSONResponse(exc.to_envelope(), status_code=exc.status, headers=headers)
