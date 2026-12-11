"""``/api/market/overview`` + ``/api/market/indian-heatmap`` (W4A T8).

Thin routes over ``tradex_application.market_overview`` (ported from Node
``getMarketOverview``/``getIndianSectorHeatmap``): the datalake daily-bar
loader is bound here, every computation lives in the service. The heatmap
route also syncs the computed sectors into desk workspace state through
W4B's ``sync_heatmap`` when INT binds a state provider/sink at registration
(``create_market_overview_router(state_provider=..., state_sink=...)``);
unbound, it returns the computed tiles without syncing. Registration by INT
at the 4a merge; the module-level ``router`` serves schema export.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import APIRouter, Depends
from tradex_application.desk.indicators import Bar
from tradex_application.desk.workspace import DeskState, sync_heatmap
from tradex_application.market_overview import (
    SeriesLoader,
    compute_indian_heatmap,
    get_market_overview,
)

from tradex_interfaces.auth.deps import require_auth
from tradex_interfaces.contracts import IndianHeatmapResponse, MarketOverviewResponse

StateProvider = Callable[[], DeskState | None]
StateSink = Callable[[DeskState], None]


def datalake_loader(symbol: str, days: int) -> tuple[list[Bar], str]:
    """Daily bars for ``symbol`` from the lake (unavailable when absent)."""
    from tradex_interfaces.routes.lake_simulator import _load_daily_bars

    rows = _load_daily_bars(symbol, days, None)
    bars = [
        Bar(
            time=str(row["time"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume") or 0),
        )
        for row in rows
    ]
    return bars, ("datalake" if bars else "unavailable")


def create_market_overview_router(
    *,
    loader: SeriesLoader | None = None,
    state_provider: StateProvider | None = None,
    state_sink: StateSink | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/market", tags=["market-overview"])
    load: SeriesLoader = loader or datalake_loader

    @router.get(
        "/overview",
        dependencies=[Depends(require_auth)],
        response_model=MarketOverviewResponse,
    )
    async def market_overview(
        range: str = "3M", market: str = "IN"
    ) -> MarketOverviewResponse:
        payload = await asyncio.to_thread(
            get_market_overview, load, range_input=range, market_input=market
        )
        return MarketOverviewResponse(**payload)

    @router.get(
        "/indian-heatmap",
        dependencies=[Depends(require_auth)],
        response_model=IndianHeatmapResponse,
    )
    async def indian_heatmap() -> IndianHeatmapResponse:
        result = await asyncio.to_thread(compute_indian_heatmap, load)
        if state_provider is not None:
            state = state_provider()
            if state is not None:
                synced = sync_heatmap(
                    state,
                    result.sectors,
                    heatmap_as_of=result.payload["as_of"] or None,
                )
                if state_sink is not None:
                    state_sink(synced)
        return IndianHeatmapResponse(**result.payload)

    return router


router = create_market_overview_router()
