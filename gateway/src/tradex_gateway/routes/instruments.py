"""``/v1/instruments`` — instrument search and cross-broker resolution."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from tradex_gateway.directory import InstrumentDirectory

router = APIRouter()


@router.get("/v1/instruments/search")
async def search(
    request: Request,
    q: str,
    asset_class: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    # In-memory directory scan: run directly instead of queuing behind broker HTTP calls.
    return request.app.state.directory.search(
        q,
        asset_class=asset_class,
        limit=max(1, min(limit, 200)),
    )


@router.get("/v1/instruments/resolve")
async def resolve(
    request: Request,
    q: str,
    asset_class: str | None = None,
) -> dict[str, Any]:
    # In-memory canonical resolve: avoid executor starvation under broker load.
    resolved = request.app.state.directory.resolve(q, asset_class)
    return {
        **InstrumentDirectory.instrument_meta(
            resolved.instrument, resolved.brokers, resolved.lot_sizes
        ),
        "tick_size": request.app.state.directory.tick_size(resolved.instrument_id),
        "per_broker": {
            name: str(instrument.instrument_id) if instrument is not None else None
            for name, instrument in resolved.per_broker.items()
        },
    }
