"""TradeX v4 HTTP API — FastAPI with CORS, OpenAPI, and WebSocket support."""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.responses import Response

#: One origin policy for the whole app: the CORS allow-list below and the CSRF
#: guard in ``auth.deps`` both read this, so they cannot drift apart.
from tradex_interfaces.auth.origin import (  # noqa: E402  (cycle-free leaf)
    UI_ORIGIN_ENV_VAR,
    allowed_ui_origins,
    resolve_ui_origin,
)

# Pydantic response models and WebSocket queue helpers live in sibling
# modules. They are re-exported from here so existing callers and tests that
# import them off ``fastapi_app`` keep working; new code should import
# directly from the sibling modules.
from tradex_interfaces.models import (  # noqa: F401  (re-exported)
    AccountResponse,
    ErrorDetail,
    ErrorResponse,
    HealthResponse,
    OrderResponse,
    PositionResponse,
)
from tradex_interfaces.queueing import (  # noqa: F401  (re-exported)
    BARRIER_QUEUE_MAX,
    CONTROL_QUEUE_MAX,
    OUTBOUND_QUEUE_MAX,
    _enqueue_barrier,
    _enqueue_control,
    _enqueue_drop_oldest,
)

log = logging.getLogger(__name__)
access_log = logging.getLogger("tradex.access")

#: Hard cap on HTTP request-body size, enforced before any body parse.
#: Sized from the legitimate payloads (Task 13 measurements): the largest
#: chart test post is the 300-bar transforms/profiles fixture (~33 KB);
#: a full 5,000-bar visible window posted to transforms/profiles is
#: ~0.5 MB of JSON and the maximum 20,000-bar history window ~2.0 MB.
#: 4 MiB covers the largest legitimate bars post with headroom, is >100x
#: the largest test payload, and still bounds a body the old stack
#: accepted without limit. Backtest/scanner/order/workspace payloads are
#: all far below it (workspace blobs are separately capped at 1 MiB).
MAX_REQUEST_BODY_BYTES = 4 * 1024 * 1024


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

class _StateResolvedCORSMiddleware(CORSMiddleware):
    """``CORSMiddleware`` whose allow-list comes from the shared origin policy.

    Starlette instantiates middleware when the stack is first built (on the
    first request) and hands the constructor the *inner* app — the router, not
    the FastAPI instance — so the FastAPI object is passed separately as
    ``origin_source`` for ``app.state.ui_origin`` to be readable at that
    moment. Resolving here (not at ``add_middleware`` time) is what lets a
    caller who sets ``app.state.ui_origin`` programmatically get the same
    origin in CORS and in the CSRF guard.

    Everything else about the policy is unchanged: one explicit origin, never
    ``"*"``, all methods and headers.
    """

    def __init__(self, app: Any, origin_source: Any) -> None:
        super().__init__(
            app,
            allow_origins=allowed_ui_origins(
                getattr(origin_source, "state", None)
            ),
            allow_methods=["*"],
            allow_headers=["*"],
        )


_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class _OriginGuardMiddleware:
    """Reject cross-origin mutating HTTP requests (CSRF guard for no-cors POSTs).

    CORS only governs reads a page is allowed to *see*; a hostile page can
    still fire ``fetch(url, {method: 'POST', mode: 'no-cors'})`` at the
    loopback API and the request lands — the browser always attaches an
    ``Origin`` header to a cross-origin mutation. This middleware refuses
    any mutating request whose Origin is present and not the UI origin,
    mirroring the WebSocket check. A missing Origin means a non-browser
    client (curl, tests, server-side callers), which is not the threat —
    the app has no login, so Origin is the only browser gate.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return
        origin = next(
            (
                v.decode("latin-1")
                for k, v in scope.get("headers", [])
                if k.decode("latin-1").lower() == "origin"
            ),
            None,
        )
        state = getattr(scope.get("app"), "state", None)
        if origin is not None and origin not in allowed_ui_origins(state):
            body = json.dumps(
                {"error": {"code": "origin_not_allowed", "message": "origin not allowed"}}
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


class _BodySizeLimitMiddleware:
    """Reject oversized HTTP bodies with 413 before the app parses them.

    Two paths: a declared ``Content-Length`` over the cap is refused
    without calling the app at all; a body with no (or a lying) length is
    counted as it streams through ``receive`` and refused the moment the
    running total overruns, also before downstream parse completes.
    WebSocket scopes pass through untouched (their messages are bounded
    by the WS contract caps instead).
    """

    def __init__(self, app: Any, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = int(max_bytes)

    async def _reject(self, send: Any) -> None:
        body = json.dumps(
            {
                "error": {
                    "code": "payload_too_large",
                    "message": f"request body exceeds {self.max_bytes} bytes",
                }
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        declared = headers.get("content-length")
        if declared is not None:
            try:
                declared_len = int(declared)
            except ValueError:
                declared_len = None
            if declared_len is not None and declared_len > self.max_bytes:
                await self._reject(send)
                return

        seen = 0

        async def counting_receive() -> Any:
            nonlocal seen
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    # HTTPException, not a private error: FastAPI's body
                    # parse catches generic exceptions and re-raises
                    # HTTPException as-is, so this surfaces through the
                    # app's typed-error envelope as a 413 instead of a 400
                    # "error parsing the body".
                    raise HTTPException(
                        status_code=413,
                        detail=f"request body exceeds {self.max_bytes} bytes",
                    )
            return message

        await self.app(scope, counting_receive, send)


class _RequestTimingMiddleware:
    """Log one line per HTTP request, so slow endpoints show up in the log.

    Pure ASGI, so a streaming response is not buffered (its duration covers the
    whole stream). Never the query string: it can carry tokens.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        status = 500  # what the client gets if no response ever starts

        async def capturing_send(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started = time.perf_counter()
        try:
            await self.app(scope, receive, capturing_send)
        finally:
            # quote(): a decoded %0A in an unmatched path must not forge a line.
            path = getattr(scope.get("route"), "path", None) or quote(scope["path"])
            access_log.info(
                "%s %s %d %.1fms",
                scope["method"], path, status, (time.perf_counter() - started) * 1000,
            )


def _stop_bound_session(session: Any | None) -> None:
    """Stop *session* if it exposes a stop, swallowing teardown errors.

    A failure to tear down must not turn a clean shutdown into a crash, but it
    must be visible: a leaked feed socket or an unclosed SQLite handle is
    exactly what this path exists to prevent.
    """
    if session is None:
        return
    stop = getattr(session, "stop", None)
    if not callable(stop):
        return
    try:
        stop()
    except Exception:  # noqa: BLE001 — teardown must not raise
        log.error("session teardown failed", exc_info=True)


@asynccontextmanager
async def _lifespan(app: FastAPI):  # noqa: ANN201 - Starlette lifespan signature
    """Own session teardown inside the app, not in the caller's ``finally``.

    ``uvicorn.run`` wraps its work in ``capture_signals``, which restores the
    default handlers and re-raises the captured signal *inside* the ``with``
    block -- so ``run()`` never returns and a caller-side ``finally`` is never
    reached. For SIGTERM the restored disposition is ``SIG_DFL``, so the kernel
    ends the process there. SIGTERM is what ``docker stop``, Kubernetes, systemd
    and a plain ``kill`` send, so teardown placed in the caller was skipped on
    exactly the signals that matter.

    ASGI lifespan shutdown completes inside uvicorn's ``_serve()``, before the
    signal is re-raised, so this runs for every signal. Owning it here also
    covers the ``workers>1`` and ``reload`` child sessions, which
    ``serve_app`` builds and nothing stopped.
    """
    syncer = getattr(app.state, "live_syncer", None)
    if syncer is not None:
        syncer.start()
    try:
        yield
    finally:
        if syncer is not None:
            syncer.stop(timeout_s=3.0)
        # Compat-router teardown (W3B T10): shut its executors; the broker
        # session itself is stopped by _stop_bound_session below.
        for _name in ("depth_subscription", "quote_book_subscription"):
            _depth_sub = getattr(app.state, _name, None)
            if _depth_sub is not None and callable(getattr(_depth_sub, "dispose", None)):
                try:
                    _depth_sub.dispose()
                except Exception:  # noqa: BLE001 - teardown must not mask shutdown
                    pass
        for _name in ("batch_executor", "history_executor", "executor"):
            _ex = getattr(app.state, _name, None)
            if _ex is not None:
                _ex.shutdown(wait=False, cancel_futures=True)
        # Yahoo runtime built by wire_compat_state is not owned by the
        # session teardown below — close it here (INT wave-4c fix).
        _runtimes = getattr(app.state, "runtimes", None) or {}
        _yahoo = _runtimes.get("yahoo") if isinstance(_runtimes, dict) else None
        if _yahoo is not None:
            try:
                _yahoo.close()
            except Exception:  # noqa: BLE001 - teardown must not mask shutdown
                pass
        _stop_bound_session(getattr(app.state, "session", None))
        # Last: it can wait for its thread, and the live session must not wait on that.
        ticklab_paper = getattr(app.state, "ticklab_paper", None)
        if ticklab_paper is not None:
            try:
                ticklab_paper.stop(timeout_s=3.0)
            except Exception:  # noqa: BLE001 - teardown must not mask shutdown
                log.error("tick lab paper teardown failed", exc_info=True)
        orderflow = getattr(app.state, "orderflow", None)
        if orderflow is not None:
            orderflow.stop()
        from tradex_interfaces.lake import store
        from tradex_interfaces.lake.worker import InProcessLakeAdapter

        store.shutdown_lake_pool()
        lake_port = store.get_lake_port()
        try:
            lake_port.close()
        except Exception:  # noqa: BLE001 - teardown must not mask shutdown
            log.error("lake worker teardown failed", exc_info=True)
        store.set_lake_port(InProcessLakeAdapter())


def _request_correlation_id(request: Request) -> str:
    """Correlation id for the typed-error envelope (W4A T4 shape).

    Client-supplied ``X-Correlation-Id`` wins; otherwise mint one per
    request and stash it on request state so both error handlers (and the
    response header) agree.
    """
    import uuid

    cid = request.headers.get("x-correlation-id") or getattr(
        request.state, "correlation_id", None
    )
    if not cid:
        cid = uuid.uuid4().hex
        request.state.correlation_id = cid
    return cid


def _wire_live_syncer(app: FastAPI, session: Any) -> None:
    """Attach :class:`LiveMarketSyncer` when a live market data broker is wired."""
    import logging
    import os

    if os.getenv("TRADEX_LIVE_SYNC_ENABLED", "1").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return
    quotes = getattr(app.state, "quotes", None)
    if quotes is None:
        return
    try:
        from tradex_domain.universe import load_universe
        from tradex_market_data.live_sync import LiveMarketSyncer
        from tradex_market_data.parquet_storage import ParquetStorage
        from tradex_market_data.paths import BENCHMARK_SYMBOLS

        from tradex_interfaces.lake import store
        from tradex_interfaces.routes.deps import data_broker
        from tradex_interfaces.routes.market_overview import mark_overview_cache_stale

        broker = None
        broker_name = ""
        runtimes = getattr(app.state, "runtimes", None) or {}
        if isinstance(runtimes, dict):
            for candidate in ("upstox", "dhan"):
                rt = runtimes.get(candidate)
                if (
                    rt is not None
                    and getattr(rt, "available", False)
                    and getattr(rt, "broker", None) is not None
                ):
                    broker = rt.broker
                    broker_name = candidate
                    break
        if broker is None:
            broker = data_broker(session)
            raw_name = str(
                getattr(broker, "broker_id", None)
                or getattr(broker, "name", None)
                or type(broker).__name__
            ).lower()
            broker_name = (
                "upstox" if "upstox" in raw_name else "dhan" if "dhan" in raw_name else ""
            )
        if not broker_name or not getattr(broker, "is_connected", True):
            return

        benchmark_broker = broker
        benchmark_broker_name = broker_name
        if isinstance(runtimes, dict):
            dhan_rt = runtimes.get("dhan")
            if (
                dhan_rt is not None
                and getattr(dhan_rt, "available", False)
                and getattr(dhan_rt, "broker", None) is not None
            ):
                benchmark_broker = dhan_rt.broker
                benchmark_broker_name = "dhan"

        ohlcv_dir = store.ohlcv_base_path()
        existing_syms = {
            p.name.split("=", 1)[1].upper()
            for p in ohlcv_dir.glob("symbol=*")
            if p.is_dir() and "=" in p.name
        }
        universe_by_sym = {
            inst.symbol.upper(): inst for inst in load_universe("nifty500")
        }
        instruments = [
            universe_by_sym[sym]
            for sym in sorted(existing_syms)
            if sym in universe_by_sym
        ]
        if not instruments:
            return

        def _mark_caches_stale() -> None:
            store.mark_lake_cache_stale()
            mark_overview_cache_stale()

        app.state.live_syncer = LiveMarketSyncer(
            broker=broker,
            broker_name=broker_name,
            quote_service=quotes,
            store=ParquetStorage(store.data_root()),
            instruments=instruments,
            benchmark_broker=benchmark_broker,
            benchmark_broker_name=benchmark_broker_name,
            benchmark_symbols=BENCHMARK_SYMBOLS,
            on_bars_written=_mark_caches_stale,
        )
    except Exception:  # noqa: BLE001 - optional background sync must not block boot
        logging.getLogger(__name__).warning(
            "live market syncer wiring failed", exc_info=True
        )


def _wire_compat(app: FastAPI, session: Any) -> None:
    """Wire gateway-compat state from the core's already-booted broker (W3B T10/T4).

    One broker session only: the compat hub reuses ``session.broker`` via
    ``BrokerRuntime`` — never a second session/token mint. Failure here must
    not take down the core app: log and leave compat routes unwired.
    """
    import logging
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial

    try:
        from tradex_market_data.config import GatewayConfig
        from tradex_market_data.feed.broker_runtime import BrokerRuntime

        from tradex_interfaces.routes._compat_v1 import (
            _run,
            _run_history,
            wire_compat_state,
        )
        from tradex_interfaces.routes.deps import data_broker, session_own

        # A booted session carries the one market-data graph (router,
        # directory, history) that feed recovery already uses: reuse it, so
        # the API and recovery share broker health state and caches.
        graph = session_own(session, "market_graph")
        if graph is not None:
            cfg = graph.config
            app.state.config = cfg
            app.state.runtimes = graph.runtimes
            if data_broker(session) is not session.broker:
                app.state.book_runtimes = {
                    "paper": BrokerRuntime("paper", session.broker)
                }
        else:
            # A hand-built session (tests): build a private graph here.
            cfg = GatewayConfig.from_env()
            # No app-level auth: the core app is loopback-bound, compat routes run anon.
            from dataclasses import replace as _dc_replace

            cfg = _dc_replace(cfg, api_key=None, allow_anon=True)
            cfg = cfg.validate()
            broker_id = getattr(session, "broker_id", "paper")
            name = str(getattr(broker_id, "value", broker_id)).lower()
            app.state.config = cfg
            app.state.runtimes = {
                name: BrokerRuntime(name, session.broker, session=session)
            }
        # Compat counters live on their own _Metrics (router callbacks use an
        # inc signature the core MetricsRegistry does not expose).
        # wire_compat_state reads app.state.metrics — hide the core
        # registry during wiring, then restore it so core /metrics keeps
        # rendering the observability registry.
        _core_metrics = getattr(app.state, "metrics", None)
        app.state.metrics = None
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
        live_depth = None
        bus = session_own(session, "bus") or getattr(session, "bus", None)
        if bus is not None and callable(getattr(bus, "of_type", None)):
            from datetime import UTC, datetime, timedelta

            from tradex_domain.market import Depth, Quote
            from tradex_market_data.quotes import CachedDepth

            depth_cache: dict[str, CachedDepth] = {}
            feed_obj = session_own(session, "market_feed") or getattr(session, "market_feed", None)
            raw_source = getattr(feed_obj, "source", None) or getattr(
                session, "broker_id", "paper"
            )
            depth_broker = str(getattr(raw_source, "value", raw_source)).lower()

            def _record_depth(depth: Any) -> None:
                depth_cache[str(depth.instrument.instrument_id)] = CachedDepth(
                    depth=depth,
                    broker=depth_broker,
                    received_at=datetime.now(UTC),
                )

            def _record_quote_book(quote: Any) -> None:
                book = quote.depth
                if book is None:
                    return
                iid = str(quote.instrument.instrument_id)
                now = datetime.now(UTC)
                held = depth_cache.get(iid)
                # A fresh 20-level book outranks the tick's five levels.
                if (
                    held is not None
                    and len(held.depth.bids) + len(held.depth.asks)
                    > len(book.bids) + len(book.asks)
                    and now - held.received_at < timedelta(seconds=5)
                ):
                    return
                depth_cache[iid] = CachedDepth(
                    depth=book, broker=quote.provider or depth_broker, received_at=now
                )

            app.state.depth_subscription = bus.of_type(Depth).subscribe(_record_depth)
            app.state.quote_book_subscription = bus.of_type(Quote).subscribe(_record_quote_book)
            live_depth = depth_cache.get
        wire_compat_state(app, graph, live_depth=live_depth)
        # One Yahoo client: the overview loader uses the graph's, so its
        # history cache is shared with /v1/news and YH: quotes.
        from tradex_interfaces.routes.market_overview import bind_yahoo

        bind_yahoo(getattr(app.state.runtimes.get("yahoo"), "broker", None))
        app.state.compat_metrics = app.state.metrics
        if _core_metrics is not None:
            app.state.metrics = _core_metrics
    except Exception:  # noqa: BLE001 - compat is additive; core must still boot
        logging.getLogger(__name__).warning(
            "gateway compat wiring failed; /v1/* routes unavailable", exc_info=True
        )


def create_app(
    session: Any | None = None,
    outbound_max: int = OUTBOUND_QUEUE_MAX,
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> FastAPI:
    """Create a FastAPI application backed by an optional TradingSession.

    ``outbound_max`` bounds each /ws/stream connection's outbound queue
    (drop-oldest on overflow) — small in tests to exercise backpressure.
    ``max_body_bytes`` bounds HTTP request bodies (413 before parse).
    """
    app = FastAPI(
        title="TradeX v4 API",
        version="0.1.0",
        lifespan=_lifespan,
    )
    app.state.session = session
    app.state.live_orders_enabled = (
        getattr(session, "_live_orders_enabled", getattr(session, "live_orders_enabled", True))
        if session is not None
        else True
    )

    # -- G13 typed-error contract -----------------------------------------------
    _STATUS_CODE_MAP: dict[int, str] = {
        400: "validation_error",
        401: "auth_invalid",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        413: "payload_too_large",
        422: "validation_error",
        429: "rate_limited",
        500: "internal",
        502: "internal",
        503: "no_session",
    }

    @app.exception_handler(HTTPException)
    async def _http_exception_handler(
        request: Request, exc: HTTPException
    ) -> JSONResponse:
        detail = exc.detail
        if exc.status_code == 409 and isinstance(detail, dict):
            if detail.get("message") == "stale revision":
                code = "stale_revision"
            else:
                code = "conflict"
        elif exc.status_code == 503 and str(detail) == "live_orders_disabled":
            code = "live_orders_disabled"
        else:
            code = _STATUS_CODE_MAP.get(exc.status_code, "error")

        if code == "stale_revision":
            message = "stale workspace revision"
        else:
            message = str(detail)
        # Forward exception-level headers (e.g. Retry-After from 429) so
        # they reach the client. ``exc.headers`` is a read-only
        # ``Mapping[str, str]``, but JSONResponse's headers parameter is
        # declared ``dict[str, str] | None``; the runtime only ever calls
        # ``.items()`` on it, so a plain dict copy is behaviour-identical and
        # satisfies the declared contract.
        extra_headers: dict[str, str] = dict(exc.headers) if exc.headers else {}
        _cid = _request_correlation_id(request)
        extra_headers.setdefault("X-Correlation-Id", _cid)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": code, "message": message, "correlation_id": _cid}
            },
            headers=extra_headers,
        )

    # Gateway-compat errors (news/health/brokers surface) map onto the
    # same typed envelope + correlation id (INT wave-4c merge).
    from tradex_market_data.errors import GatewayError as _GatewayError

    @app.exception_handler(_GatewayError)
    async def _gateway_exception_handler(
        request: Request, exc: _GatewayError
    ) -> JSONResponse:
        _cid = _request_correlation_id(request)
        _headers = {"X-Correlation-Id": _cid}
        if exc.retry_after is not None:
            _headers["Retry-After"] = str(max(1, int(exc.retry_after + 0.999)))
        return JSONResponse(
            status_code=exc.status,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "correlation_id": _cid,
                }
            },
            headers=_headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        # Same envelope as every other error, so the UI can parse it and the
        # id on screen finds this log line. The message stays generic: the
        # exception text belongs in the log, not in a response.
        _cid = _request_correlation_id(request)
        log.error(
            "unhandled error %s %s correlation_id=%s",
            request.method, request.url.path, _cid, exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal",
                    "message": "internal server error",
                    "correlation_id": _cid,
                }
            },
            headers={"X-Correlation-Id": _cid},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        _cid = _request_correlation_id(request)
        log.warning(
            "request validation failed %s %s correlation_id=%s: %s",
            request.method, request.url.path, _cid, exc,
        )
        parts: list[str] = []
        for err in exc.errors():
            loc = ".".join(
                str(part)
                for part in err.get("loc", ())
                if part not in ("body", "query", "path", "header")
            )
            msg = str(err.get("msg", "invalid value"))
            parts.append(f"{loc}: {msg}" if loc else msg)
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "; ".join(parts) or "invalid request",
                    "correlation_id": _cid,
                }
            },
            headers={"X-Correlation-Id": _cid},
        )

    # CORS: lock to the UI origin. The UI is a separate server (dev or built,
    # port 3090) that proxies /api here, so the browser origin is the UI's.
    # Allow only that origin, never "*".
    #
    # Registered first, exactly as before, so this stays the outermost user
    # middleware. The allow-list itself is resolved when Starlette builds the
    # stack on the first request, from the same resolver the CSRF guard uses —
    # see _StateResolvedCORSMiddleware.
    # Body-size limit first (outermost): an oversized body is refused
    # before CORS/router/body-parse work happens at all.
    app.add_middleware(_BodySizeLimitMiddleware, max_bytes=max_body_bytes)
    app.add_middleware(_StateResolvedCORSMiddleware, origin_source=app)
    # Host check (outermost): with no login, a web page that re-points its own
    # domain at 127.0.0.1 (DNS rebinding) would otherwise be same-origin with
    # this API. "testserver" is Starlette's TestClient host, not resolvable.
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )
    # CSRF guard for mutating HTTP: CORS governs reads, this governs writes.
    app.add_middleware(_OriginGuardMiddleware)
    # Added last, so outermost: refusals by the guards above are logged too.
    app.add_middleware(_RequestTimingMiddleware)
    # Chart data plane (closed-bar history, indicator compute, strategy
    # backtests): one router the openalgo-charts frontend is built against.
    # Workspace persistence lives under runtime/ (gitignored state).
    from tradex_interfaces.routes.chart import create_chart_router

    workspace_db = os.environ.get("TRADEX_WORKSPACE_DB")
    if workspace_db is None:
        # One runtime root, cwd-independent. ``default_runtime_dir`` honours
        # TRADEX_RUNTIME_DIR and otherwise anchors to the repo from ``__file__``
        # — the same seam broker token/totp state uses. The old fallback here
        # was a bare ``"runtime"`` (cwd-relative), so launching the API from a
        # different directory silently forked workspace.sqlite.
        from tradex_domain.paths import default_runtime_dir

        workspace_db = str(default_runtime_dir() / "workspace.sqlite")
    app.include_router(create_chart_router(session, workspace_db_path=workspace_db))
    from tradex_interfaces.routes.restrictions import router as restrictions_router

    app.include_router(restrictions_router)
    from tradex_interfaces.routes.lake_query import router as lake_query_router
    from tradex_interfaces.routes.lake_simulator import router as lake_simulator_router
    from tradex_interfaces.routes.orderflow import router as orderflow_router
    from tradex_interfaces.routes.safety import router as safety_router
    from tradex_interfaces.routes.ticklab import router as ticklab_router
    from tradex_interfaces.routes.tradoor import router as tradoor_router

    app.include_router(lake_query_router)
    app.include_router(lake_simulator_router)
    app.include_router(ticklab_router)
    app.include_router(orderflow_router)
    app.include_router(tradoor_router)
    app.include_router(safety_router)

    # -- Wave 4a routes (W4A T5/T7/T8; INT registration at merge) --------------
    from tradex_interfaces.lake.screeners import latest_breadth
    from tradex_interfaces.routes.artifacts import router as artifacts_router
    from tradex_interfaces.routes.market_overview import (
        create_market_overview_router,
    )
    from tradex_interfaces.routes.nse import router as nse_router
    from tradex_interfaces.routes.options import router as options_router
    from tradex_interfaces.routes.research import create_research_router

    app.include_router(create_research_router(session))
    app.include_router(options_router)
    app.include_router(artifacts_router)
    app.include_router(nse_router)

    # Desk: construct from the already-booted session (one journal/engine/
    # broker). Candidate source is not yet wired by runtime (W4B assembly
    # inputs have no session-level supplier) — propose() therefore 404s
    # per-candidate until that wiring lands; state/evaluate routes serve
    # from the workspace state provider when bound. Drift bound 0.5% is the
    # Node confirm bound adopted in W1C (W4B to revise with evidence).
    _desk = None
    if (
        session is not None
        and getattr(session, "broker", None) is not None
        and getattr(session, "event_store", None) is not None
    ):
        try:
            from tradex_application.desk.proposals import Desk
            from tradex_domain.clocks import LiveClock

            _desk = Desk(
                journal=session.event_store,
                clock=LiveClock(),
                engine=session.engine,
                broker=session.broker,
                source=lambda _cid: None,
                max_drift_pct=0.5,
            )
        except Exception:  # noqa: BLE001 - desk routes degrade to 503 (not bound)
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "desk construction failed; /desk routes unavailable", exc_info=True
            )
    from tradex_interfaces.routes.desk import create_desk_router

    # Desk workspace state: durable in its own sqlite file, read by /desk/state
    # and written by the user's saves and the heatmap syncs. Bound only when the
    # operator's risk policy resolves (the sizer needs it) and the stored blob
    # reads; otherwise the routes keep answering 503 and the file is untouched.
    _desk_binding = None
    try:
        from tradex_config.env import from_env as _from_env

        _desk_limits = _from_env().risk.to_limits()
        from json import JSONDecodeError as _JSONDecodeError

        from tradex_application.desk.state_codec import DeskBlobError

        from tradex_interfaces.desk_store import (
            DeskStateStore,
            SelectionLog,
            StoreBinding,
            default_desk_db_path,
        )

        _desk_db = default_desk_db_path()
        _desk_store = DeskStateStore(_desk_db)
        try:
            _desk_state, _desk_rev = _desk_store.load()
            _desk_binding = StoreBinding(_desk_limits, _desk_state, _desk_rev, _desk_store)
            _desk_binding.selection_log = SelectionLog(_desk_db)
        except (DeskBlobError, _JSONDecodeError):
            import logging as _logging

            _logging.getLogger(__name__).error(
                "desk state in %s is unreadable; /desk state routes unavailable "
                "and the file is left untouched",
                _desk_db,
                exc_info=True,
            )
    except Exception:  # noqa: BLE001 - incomplete risk policy: desk state stays unbound
        pass
    _desk_evidence = None
    if _desk_binding is not None:
        from tradex_interfaces.desk_evidence import build_sources

        _desk_evidence = build_sources(app.state, session)
    app.include_router(
        create_desk_router(_desk, binding=_desk_binding, evidence=_desk_evidence)
    )
    app.include_router(create_market_overview_router(
            stock_breadth=latest_breadth,
            state_provider=(lambda: _desk_binding.get()[0]) if _desk_binding else None,
            state_sink=(lambda s: _desk_binding.set(s, bump=False)) if _desk_binding else None,
            state_lock=_desk_binding.lock if _desk_binding else None,
        )
    )
    # The agent's `propose_order` tool reaches the same desk the routes do
    # (W4D T2), so the instance is published rather than only bound to a router.
    app.state.desk = _desk
    app.state.session = session

    from tradex_interfaces.auth.rate_limit import InMemoryRateLimiter

    # The one origin for this app. Assigned before the first request, which is
    # when Starlette builds the middleware stack and resolves the CORS
    # allow-list — so CORS and the WS origin check read the same string.
    app.state.ui_origin = resolve_ui_origin(app.state)
    # C5: rate limiter for money commands; stored on app.state so tests get an
    # isolated instance per app and the dep reads it at request time.
    app.state.rate_limiter = InMemoryRateLimiter()
    # Per-app refcounting registry: shares the session's live MarketFeed
    # across every /ws/stream connection. None for paper/no-feed sessions.
    app.state.feed_registry = None
    if session is not None:
        from tradex_market_data.feed.service import FeedRegistry, MarketFeed

        feed = getattr(session, "market_feed", None)
        if isinstance(feed, MarketFeed):
            app.state.feed_registry = FeedRegistry(feed)
    # Single source of truth for depth-mode normalization (shared with
    # MarketFeed/FeedRegistry) — imported once, not per WebSocket connection.
    # -- HTTP routes (each module owns its slice) ----------------------------
    # Stream route is intentionally NOT included — the WebSocket closure
    # depends on app.state.feed_registry + normalize_depth + outbound_max
    # and stays in this function below.
    # C5: rate_limit_money is method-guarded (no-op on GET) so wiring it here
    # at include_router level applies to all order routes safely.
    from fastapi import Depends as _Depends
    from tradex_market_data.feed.service import normalize_depth

    from tradex_interfaces.auth.rate_limit import rate_limit_money as _rlm
    from tradex_interfaces.routes import (
        agent as _agent_route,
    )
    from tradex_interfaces.routes import (
        health as _health_route,
    )
    from tradex_interfaces.routes import (
        market_data as _market_data_route,
    )
    from tradex_interfaces.routes import (
        mcp as _mcp_route,
    )
    from tradex_interfaces.routes import (
        orders as _orders_route,
    )
    from tradex_interfaces.routes import (
        portfolio as _portfolio_route,
    )

    app.include_router(_orders_route.create_orders_router(),
        dependencies=[_Depends(_rlm)],
    )
    for _r in (
        _health_route.router,
        _portfolio_route.router,
        _market_data_route.router,
        # Agent sessions + SSE turns. Its store is created lazily on
        # app.state, so tests can point it at a tmp database.
        _agent_route.router,
        _mcp_route.router,
    ):
        app.include_router(_r)

    # --- WebSocket (ReactiveBus bridge) ----------------------------------------
    # Delegated to routes.stream.ws_stream — closure state is now explicit.
    #
    # No login: the origin check below is the only gate.

    @app.websocket("/api/stream")
    async def _ws_stream_endpoint(ws: WebSocket) -> None:
        # WS Origin check before accept. Cross-origin browser handshakes are
        # rejected; non-browser clients without an Origin header are allowed
        # only when TRADEX_UI_ORIGIN is unset (dev/paper default).
        _origin = ws.headers.get("origin")
        # This server serves no pages, so its own origin is not a UI origin.
        if _origin is not None and _origin not in allowed_ui_origins(app.state):
            await ws.close(code=1008, reason="origin not allowed")
            return
        if _origin is None and os.environ.get(UI_ORIGIN_ENV_VAR):
            await ws.close(code=1008, reason="origin required")
            return

        from tradex_interfaces.routes.stream import ws_stream

        await ws_stream(
            app,
            ws,
            session=app.state.session,
            registry=app.state.feed_registry,
            outbound_max=outbound_max,
            normalize_depth=normalize_depth,
        )

    # -- Prometheus metrics exposition (G14) -----------------------------------
    from tradex_runtime.metrics import MetricsRegistry

    # Prefer the boot-time registry carried by the session (real runtime
    # counters: bus drops, engine errors); fall back to a fresh one for
    # session-less test apps. isinstance-guarded so MagicMock sessions in
    # tests never leak a fake registry into /metrics.
    _session_metrics = getattr(session, "metrics", None) if session is not None else None
    if not isinstance(_session_metrics, MetricsRegistry):
        _session_metrics = None
    app.state.metrics = _session_metrics or MetricsRegistry()

    # Return a raw Response (annotated with the module-level class so the
    # forward ref resolves): FastAPI skips response-model schema generation
    # for Response subclasses, keeping /openapi.json intact.
    @app.get("/metrics")
    async def _metrics_endpoint(request: Request) -> Response:
        from fastapi import HTTPException

        # Only loopback clients may read metrics — unless the operator opted
        # into a remote bind (container deploys), where the app is already
        # reachable by the same clients and metrics carry no more than the
        # anonymous API does.
        client = request.client
        host = client.host if client else None
        loopback_client = host in {"127.0.0.1", "::1", "localhost", "testclient"}
        if not loopback_client and not _remote_bind_allowed():
            raise HTTPException(status_code=403, detail="metrics restricted to loopback")
        return Response(
            content=app.state.metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4",
        )

    # Gateway compat surface (W3B T10, R6): /v1/* for the Node desk until
    # 4c. Included AFTER core /metrics so the core endpoint wins in the
    # core app (compat counters render via app.state.compat_metrics; the
    # standalone compat app still serves its own /metrics). State wired
    # only with a real broker session (session-less test apps stay cheap).
    from tradex_interfaces.routes._compat_v1 import router as compat_v1_router

    app.include_router(compat_v1_router)
    if session is not None and getattr(session, "broker", None) is not None:
        _wire_compat(app, session)
        _wire_live_syncer(app, session)

    # API only: the UI is its own server (vibe-trading, port 3090) and reaches
    # this one through its /api proxy.
    from tradex_interfaces.routes.surface import router as surface_router

    app.include_router(surface_router)

    return app


# Readiness probe helpers live in :mod:`tradex_trading.interface._helpers`
# (imported here, mid-file, so route modules can import them without a
# cycle); used by ``start_fastapi_server`` below to refuse a raw session.
from tradex_interfaces._helpers import (  # noqa: E402
    can_bind as _can_bind,
)
from tradex_interfaces._helpers import (  # noqa: E402
    readiness as _readiness,
)

#: Serve-spec environment keys — how the importable ASGI factory below learns
#: how to rebuild a session inside a uvicorn-spawned subprocess (workers /
#: reload). Environment variables are inherited across the spawn boundary;
#: an in-memory TradingSession object is not (it holds threads/sockets).
_SERVE_ENV_BROKER = "TRADEX_SERVE_BROKER"
_SERVE_ENV_MODE = "TRADEX_SERVE_MODE"
_SERVE_ENV_HOST = "TRADEX_SERVE_HOST"


def _normalize_session_mode(mode: str | None) -> str:
    normalized = (mode or "paper").strip().lower()
    if normalized not in {"paper", "backtest", "replay", "live"}:
        raise ValueError(f"unknown session mode {mode!r}")
    return normalized


def _normalize_bind_host(host: str) -> str:
    return host.strip().lower()


#: Explicit opt-in for a non-loopback bind (container deployments). The app
#: has no auth, so the default stays loopback-only; an operator running the
#: API in compose — where the container must bind 0.0.0.0 for port publishing
#: and the host-side publish is what keeps it off the LAN — sets this.
REMOTE_BIND_ENV_VAR = "TRADEX_SERVE_ALLOW_REMOTE_BIND"


def _remote_bind_allowed() -> bool:
    return os.environ.get(REMOTE_BIND_ENV_VAR, "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _require_loopback_bind(
    broker: str | None,
    mode: str | None,
    host: str,
) -> None:
    """Refuse non-loopback binds in EVERY mode (wave-0 INT gate, corrections R8).

    The assert used to hold only for live mode; auth dependencies may be
    stripped in wave 4a and core auth is unconfigured by default (D10), so
    no mode may rely on authentication to justify a remote bind. The single
    escape is ``TRADEX_SERVE_ALLOW_REMOTE_BIND`` — an explicit operator
    decision for container binds, never a default.
    """
    broker_id = (broker or "PAPER").strip().upper()
    normalized_mode = _normalize_session_mode(mode)
    normalized_host = _normalize_bind_host(host)
    if normalized_host not in {"127.0.0.1", "::1", "localhost"}:
        if _remote_bind_allowed():
            log.warning(
                "non-loopback bind %r allowed by %s — the app is unauthenticated; "
                "keep the host-side publish loopback-only",
                host, REMOTE_BIND_ENV_VAR,
            )
            return
        raise ValueError(
            f"{normalized_mode} broker {broker_id!r} cannot bind to "
            f"non-loopback host {host!r}; use a loopback host such as "
            "127.0.0.1, ::1, or localhost"
        )


def _require_live_bind_loopback(
    broker: str | None,
    mode: str | None,
    host: str,
) -> None:
    """Back-compatible alias: the loopback assert now holds in every mode."""
    _require_loopback_bind(broker, mode, host)


def price_paper_from_lake(session: Any) -> None:
    """Give a served paper broker the datalake's last bar as its market.

    Paper has no feed, so without this every quote is a synthetic 100 and a
    manual order fills at whatever price it names. Only the serve entry points
    call this: a test or replay session keeps its own seeded tape.
    """
    import time
    from datetime import UTC, datetime
    from decimal import Decimal

    from tradex_brokers.paper.adapter import PaperBroker
    from tradex_domain.errors import SDKError
    from tradex_market_data.errors import GatewayError

    broker = getattr(session, "broker", None)
    if not isinstance(broker, PaperBroker):
        return
    # After the check: the storage import is heavy, and a non-paper serve
    # should not pay for it before it binds.
    from tradex_domain.market_calendar import IST
    from tradex_market_data.cache import TTLCache
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import DATALAKE_ROOT

    store = ParquetStorage(DATALAKE_ROOT)
    cache = TTLCache()

    def last_price(instrument: Any) -> tuple[Decimal, Any] | None:
        symbol = str(instrument.symbol)
        now = time.monotonic()
        hit = cache.get(symbol, now)
        if hit is None:
            try:
                bar = store.last_close(symbol)
            except ValueError:  # not a storable symbol name
                bar = None
            hit = (bar,)
            cache.put(symbol, hit, 60.0, now)  # a sync lands within a minute
        if hit[0] is None:
            return None
        stamp, close = hit[0]
        return Decimal(str(close)), stamp.replace(tzinfo=IST)

    from tradex_interfaces.routes.deps import data_broker

    data = data_broker(session)
    if data is broker:
        broker.reference_price = last_price
        return

    live_cache = TTLCache()
    # The live feed's last tick per instrument: a streamed symbol is priced
    # with no venue call at all (a position poll must not cost a REST round
    # trip per holding).
    ticks: dict[str, tuple[Decimal, Any, float]] = {}
    bus = getattr(session, "bus", None)
    if bus is not None:
        from tradex_domain.market import Quote

        def _remember(quote: Any) -> None:
            ticks[str(quote.instrument.instrument_id)] = (
                Decimal(str(quote.ltp.value)), quote.timestamp, time.monotonic(),
            )

        bus.of_type(Quote).subscribe(_remember)

    def live_price(instrument: Any) -> tuple[Decimal, Any] | None:
        """The data broker's last traded price; the lake's close if it fails."""
        key = str(instrument.instrument_id)
        now = time.monotonic()
        tick = ticks.get(key)
        if tick is not None and now - tick[2] < 5.0:
            return tick[0], tick[1]
        hit = live_cache.get(key, now)
        if hit is None:
            try:
                quote = data.get_quote(instrument)
                # The read time, not the last trade: the risk gate asks how old
                # our price is, and a thin stock's last trade is always old.
                hit = (Decimal(str(quote.ltp.value)), datetime.now(UTC))
            except (SDKError, GatewayError, OSError):  # a venue failure must not unprice paper
                return last_price(instrument)
            live_cache.put(key, hit, 5.0, now)  # one venue call per symbol per 5s
        return hit

    broker.reference_price = live_price


def serve_app() -> FastAPI:
    """Build the spawned worker/reload app from the controlled serve spec.

    The supported entrypoint is :func:`start_fastapi_server` (and therefore
    ``tradex serve``). A direct ``uvicorn tradex_interfaces.fastapi_app:serve_app``
    command cannot expose its actual bind host to this factory, so direct
    factory invocation is outside enforcement of the loopback policy.
    """
    import os

    from tradex_config.env import from_env, serve_config
    from tradex_domain import BrokerId, Mode
    from tradex_runtime.startup import boot

    broker = os.environ.get(_SERVE_ENV_BROKER, "PAPER").strip().upper()
    mode = _normalize_session_mode(os.environ.get(_SERVE_ENV_MODE, "live"))
    host = _normalize_bind_host(os.environ.get(_SERVE_ENV_HOST, "127.0.0.1"))
    _require_loopback_bind(broker, mode, host)

    # Every mode builds its config from ``from_env`` rather than a literal
    # AppConfig or a bare session factory. AC-10 refuses to boot a session whose
    # risk policy is incomplete, and ``from_env`` is the only route carrying a
    # complete one, so the previous two constructions made `tradex serve`
    # unusable. ``broker``/``mode`` are explicit here because this function
    # already resolved them from its own SERVE_* variables.
    #
    # boot() builds the reconciliation daemon itself (T19b), so every boot
    # below — including the uvicorn-spawn path for workers>1 and --reload —
    # carries a running monitor with no factory plumbing here.
    config = serve_config(from_env(), broker_id=BrokerId(broker), mode=mode)
    wire = mode == "live" and bool(config.execution.strategy_ids)
    if mode == Mode.PAPER:
        session = boot(
            config, wire_strategies=wire,
        )
    elif mode == "live":
        session = boot(
            config, wire_strategies=wire,
        )
    else:
        session = boot(
            config, wire_strategies=False,
        )
    price_paper_from_lake(session)
    return create_app(session)


def start_fastapi_server(
    session: Any = None,
    host: str = "127.0.0.1",
    port: int = 8080,
    workers: int = 1,
    reload: bool = False,
) -> None:
    """Start a uvicorn server with the FastAPI app.

    Runs a pre-bind probe (:func:`can_bind`) and refuses to bind when the
    session is present but not READY or its order gate is closed. A silent data
    feed does not block the bind, though /health/ready answers 503. ``workers``
    and ``reload`` are forwarded to uvicorn; either one switches to the
    importable :func:`serve_app` factory because uvicorn spawns subprocesses
    for them (an in-memory session cannot be pickled into the child).
    """
    import os

    import uvicorn

    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")

    broker_id = str(
        getattr(session, "broker_id", "PAPER") if session is not None else "PAPER"
    ).strip().upper()
    raw_mode = getattr(session, "mode", None) if session is not None else "paper"
    mode = _normalize_session_mode(raw_mode if isinstance(raw_mode, str) else "live")
    normalized_host = _normalize_bind_host(host)
    _require_loopback_bind(broker_id, mode, normalized_host)
    if (workers > 1 or reload) and mode == "live":
        # Every spawned worker/reload process rebuilds its own session via
        # serve_app(), which for a live broker means a fresh token/auth flow
        # per process (interactive TOTP, cooldowns, concurrent logins).
        raise ValueError(
            f"--workers/--reload require a non-live session "
            f"(got mode={mode}, broker={broker_id}); live brokers re-authenticate "
            "per worker process, so scale with separate `tradex serve` instances "
            "on different ports instead"
        )

    # Pre-bind probe: a raw (NEW) session must not start accepting traffic.
    # Unlike /health/ready it ignores a silent data feed.
    ready = _readiness(session)
    if not _can_bind(session):
        raise ValueError(
            f"session not ready (state={ready.session_state}); "
            "call session.start() before serve"
        )

    if workers > 1 or reload:
        # uvicorn 0.51 spawns workers/reload subprocesses and pickles the
        # Config — carry the spec in the env (inherited by spawn children)
        # and let each process build its own session via serve_app().
        os.environ[_SERVE_ENV_BROKER] = broker_id
        os.environ[_SERVE_ENV_MODE] = mode
        os.environ[_SERVE_ENV_HOST] = normalized_host
        uvicorn.run(
            "tradex_interfaces.fastapi_app:serve_app",
            factory=True,
            host=normalized_host,
            port=port,
            workers=workers,
            reload=reload,
            access_log=False,  # tradex.access logs each request, without the query string
            ws_per_message_deflate=False,
        )
        return

    # Single-process path: no serve spec needed — leave the environment clean
    # so a later factory-mode serve in this process cannot read a stale spec.
    os.environ.pop(_SERVE_ENV_BROKER, None)
    os.environ.pop(_SERVE_ENV_MODE, None)
    os.environ.pop(_SERVE_ENV_HOST, None)
    if os.environ.get("TRADEX_LAKE_IN_PROCESS", "").strip().lower() not in {"1", "true", "yes"}:
        from tradex_interfaces.lake import store
        from tradex_interfaces.lake.worker import SubprocessLakeAdapter

        store.set_lake_port(SubprocessLakeAdapter())
    price_paper_from_lake(session)
    app = create_app(session)
    uvicorn.run(
        app,
        host=normalized_host,
        port=port,
        access_log=False,
        ws_per_message_deflate=False,
    )
