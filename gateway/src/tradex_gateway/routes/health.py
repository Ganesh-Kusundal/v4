"""``/v1/health`` and ``/v1/brokers`` — liveness and broker inventory."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Request

from tradex_gateway.auth import check_api_key
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.errors import GatewayError

router = APIRouter()


@router.get("/v1/health")
async def health(request: Request) -> dict[str, Any]:
    runtimes_now: dict[str, BrokerRuntime] = request.app.state.runtimes or {}
    # An external source (the ``YH:`` one) is available whenever the process is, so
    # counting it reported "ready" for a gateway whose every broker session failed to
    # boot. Readiness is a broker question; the source stays listed in ``/v1/brokers``.
    ready = any(
        runtime.available for runtime in runtimes_now.values() if not runtime.exclusive
    )
    # Readiness is a feed question on top of boot state (T38/G10): a
    # sustained halt with subscribers waiting is not ready even though
    # broker sessions booted. Idle boot (no instruments) stays ready.
    hub = getattr(request.app.state, "hub", None)
    if hub is not None:
        feed_status = hub.status()
        if feed_status["state"] == "halted" and feed_status["instruments"] > 0:
            ready = False
    summary = {"status": "ok" if ready else "degraded", "ready": ready}
    # Liveness stays open for monitors; broker errors and feed detail need the key.
    try:
        check_api_key(request.headers.get("x-api-key"), request.app.state.config)
    except GatewayError:
        return summary
    return {
        **summary,
        "brokers": [
            {
                "name": name,
                "available": runtime.available,
                "error": runtime.error,
                "health": runtime.health.snapshot(),
                "budget": runtime.budget(),
            }
            for name, runtime in runtimes_now.items()
        ],
        "feed": request.app.state.hub.status(),
    }


@router.get("/v1/brokers")
async def brokers(request: Request) -> dict[str, Any]:
    runtimes_now: dict[str, BrokerRuntime] = request.app.state.runtimes or {}
    cfg = request.app.state.config
    return {
        "brokers": [
            {
                "name": name,
                "available": runtime.available,
                "error": runtime.error,
                "capabilities": _caps(runtime),
                "health": runtime.health.snapshot(),
                "budget": runtime.budget(),
            }
            for name, runtime in runtimes_now.items()
        ],
        "primaries": {
            "live": cfg.primary_live,
            "quotes": cfg.primary_quotes,
            "history": cfg.primary_history,
            "depth": cfg.primary_depth,
            "chain": cfg.primary_chain,
        },
    }


def _caps(runtime: BrokerRuntime) -> dict[str, Any] | list[Any] | None:
    """One runtime's declared capabilities: an adapter's field map, or its list.

    The shape follows the adapter: a dataclass (the brokers) goes out as an
    object, a plain list or tuple of names (the ``YH:`` source) as an array, so
    neither side has to be dressed up to fit the other.
    """
    capabilities = runtime.capabilities
    if capabilities is None:
        return None
    if isinstance(capabilities, (list, tuple)):
        return list(capabilities)
    try:
        data = asdict(capabilities)
    except TypeError:
        return {
            key: getattr(capabilities, key) for key in dir(capabilities) if not key.startswith("_")
        }
    return {key: list(value) if isinstance(value, tuple) else value for key, value in data.items()}
