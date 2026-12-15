"""The ``/api/`` namespace (one-API-surface plan, Phase 3).

Every route gets its section 3.3 path. The old path stays as an alias to the
SAME handler, marked deprecated in the schema and counted in
``api_alias_hits_total{path=...}``; Phase 5 deletes an alias once its count
reads zero over a full UI pass.

One table, applied as each router is included: a route module keeps declaring
its path where it always did, and this is the only place that knows both
names.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

ALIAS_METRIC = "api_alias_hits_total"

#: Old path -> new path. ``None``: deprecated with no twin, because a new
#: route with its own handler replaces it (named in the comment).
_EXACT: dict[str, str | None] = {
    "/quotes/{exchange}:{symbol}": None,  # /api/market/quotes/{instrument}
    "/history/{instrument_id}": None,  # /api/market/history/{instrument}
    "/api/charts/history/{exchange}:{symbol}": None,  # same
    "/api/lake/candles": None,  # same
    "/search": "/api/market/instruments",
    "/api/charts/symbols": None,  # /api/market/instruments
    "/option-chain/{underlying}": "/api/market/option-chain/{underlying}",
    "/future-chain/{underlying}": "/api/market/future-chain/{underlying}",
    "/v1/news": "/api/market/news",
    "/api/market/indian-heatmap": "/api/market/heatmap",
    "/desk/orders/{order_id}/cancel": None,  # DELETE /api/orders/{order_id}
    "/positions": None,  # /api/portfolio
    "/holdings": None,  # /api/portfolio
    "/account": None,  # /api/portfolio
    "/api/charts/account": None,  # /api/portfolio
    "/api/charts/book": None,  # /api/portfolio
    "/portfolio/export.csv": "/api/portfolio/export.csv",
    "/runs/{run_id}/status": "/api/research/runs/{run_id}/status",
    "/v1/health": None,  # /api/system/status
    "/v1/brokers": None,  # /api/system/status
    "/extensions": None,  # /api/system/status
    "/day-state": "/api/system/day-state",
    "/api/charts/safety": None,  # /api/safety
    "/health": None,  # /health/live
}
for _name in (
    "indicators", "indicators/compute", "transforms/{transform_id}",
    "profiles/{profile_id}", "seasonality", "scanner/run", "backtest", "strategies",
):
    _EXACT[f"/api/charts/{_name}"] = f"/api/analytics/{_name}"

#: Old prefix -> new prefix, for whole routers that only move.
_PREFIXES: tuple[tuple[str, str], ...] = (
    ("/api/intraday/restrictions/", "/api/market/restrictions/"),
    ("/api/research-artifacts", "/api/research/artifacts"),
    ("/api/runs", "/api/research/runs"),
    ("/orders", "/api/orders"),
    ("/desk/", "/api/desk/"),
    ("/options/", "/api/options/"),
    ("/safety", "/api/safety"),
)

_KEEP = object()


def new_path(path: str) -> Any:
    """The new path for *path*, ``None`` for a deprecated path with no twin,
    or ``_KEEP`` for a path this phase leaves alone."""
    if path in _EXACT:
        return _EXACT[path]
    for old, new in _PREFIXES:
        if path == old.rstrip("/") or path.startswith(old if old.endswith("/") else old + "/"):
            return new.rstrip("/") + path[len(old.rstrip("/")):]
    return _KEEP


def _flat(path: str) -> str:
    return re.sub(r"\W", "_", path)


def _routes(router: APIRouter) -> Iterator[APIRoute]:
    """Every route *router* declares, through the routers it includes."""
    for route in list(router.routes):
        if isinstance(route, APIRoute):
            yield route
        elif isinstance(getattr(route, "original_router", None), APIRouter):
            yield from _routes(route.original_router)


def include_router(app: FastAPI, router: APIRouter, **kwargs: Any) -> None:
    """``app.include_router`` plus the table: every route in it also answers at
    its new path (same handler, same dependencies) and the old path is marked
    deprecated. A fresh twin router per app, so a module-level router shared
    by several apps never accumulates twins."""
    twins = APIRouter()
    for route in _routes(router):
        target = new_path(route.path)
        if target is _KEEP:
            continue
        if target is not None:
            twins.add_api_route(
                target,
                route.endpoint,
                response_model=route.response_model,
                status_code=route.status_code,
                tags=route.tags,
                dependencies=route.dependencies,
                summary=route.summary,
                description=route.description,
                response_description=route.response_description,
                responses=route.responses,
                methods=route.methods,
                # The operation id is name + path with punctuation flattened, so
                # /api/research-artifacts and /api/research/artifacts would collide.
                name=route.name + ("_api" if _flat(target) == _flat(route.path) else ""),
                response_class=route.response_class,
                response_model_exclude_none=route.response_model_exclude_none,
                response_model_exclude_unset=route.response_model_exclude_unset,
                include_in_schema=route.include_in_schema,
                openapi_extra=route.openapi_extra,
            )
        route.deprecated = True
    app.include_router(router, **kwargs)
    app.include_router(twins, **kwargs)


class AliasHitCounter:
    """Count each request served by a deprecated route, by route path.

    Plain ASGI rather than ``BaseHTTPMiddleware``: that one buffers streamed
    responses, and the assistant's event stream must not be buffered.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await self.app(scope, receive, send)
        finally:
            route = scope.get("route")
            if scope["type"] == "http" and getattr(route, "deprecated", None):
                count_alias_hit(scope.get("app"), route.path)


def count_alias_hit(app: Any, path: str) -> None:
    metrics = getattr(getattr(app, "state", None), "metrics", None)
    counter = getattr(metrics, "counter", None)
    if callable(counter):
        counter(ALIAS_METRIC, "Requests served by a deprecated path").inc(path=path)
