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
import time
from collections.abc import Callable

from fastapi import APIRouter
from tradex_application.desk.indicators import Bar
from tradex_application.desk.workspace import DeskState, sync_heatmap
from tradex_application.market_overview import (
    SeriesLoader,
    compute_indian_heatmap,
    get_market_overview,
)
from tradex_market_data.cache import SingleFlight, TTLCache

from tradex_interfaces.contracts import IndianHeatmapResponse, MarketOverviewResponse

StateProvider = Callable[[], DeskState | None]
StateSink = Callable[[DeskState], None]


#: Yahoo-style index tickers the heatmap asks for -> the lake symbol that
#: holds the same index (``tradex lake backfill --universe indices``).
_LAKE_ALIASES = {
    "^NSEBANK": "BANKNIFTY",
    "^CNXIT": "NIFTYIT",
    "^CNXAUTO": "NIFTYAUTO",
    "^CNXPHARMA": "NIFTYPHARMA",
    "^CNXFMCG": "NIFTYFMCG",
    "^CNXMETAL": "NIFTYMETAL",
    "^CNXENERGY": "NIFTYENERGY",
}

#: The app binds the market graph's Yahoo client here (``_wire_compat``);
#: without an app (the agent MCP server) one is built on first use.
_yahoo: object | None = None


def bind_yahoo(broker: object | None) -> None:
    """Use *broker* (the market graph's Yahoo client) for the Yahoo fallback."""
    global _yahoo
    _yahoo = broker


def _yahoo_bars(symbol: str, days: int) -> list[Bar]:
    """Daily bars from Yahoo, for what no Indian broker carries (FX spot,
    global indices). Any failure is an empty list: the tile says unavailable."""
    from datetime import UTC, datetime, timedelta

    from tradex_domain import Timeframe
    from tradex_domain.value_objects import InstrumentId
    from tradex_market_data.yahoo import YahooBroker, YahooConfig

    global _yahoo
    try:
        config = YahooConfig.from_env()
        if not config.enabled:
            return []
        if _yahoo is None:
            _yahoo = YahooBroker(config)  # caches history for 10 minutes itself
        broker: YahooBroker = _yahoo  # type: ignore[assignment]
        instrument = broker.instrument(InstrumentId.equity("YH", symbol))
        if instrument is None:
            return []
        # Whole-day bounds so the broker's (start, end)-keyed cache can hit.
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        end = today + timedelta(days=1)
        start = end - timedelta(days=int(days * 1.6) + 10)
        candles = broker.history(instrument, Timeframe.D1, start, end).candles
    except Exception:  # noqa: BLE001 — network/vendor failure must not 500 the page
        return []
    return [
        Bar(
            time=c.timestamp.date().isoformat(),
            open=float(c.ohlc.open.value),
            high=float(c.ohlc.high.value),
            low=float(c.ohlc.low.value),
            close=float(c.ohlc.close.value),
            volume=float(c.volume.value) if c.volume is not None else 0.0,
        )
        for c in candles
    ][-days:]


def datalake_loader(symbol: str, days: int) -> tuple[list[Bar], str]:
    """Daily bars for ``symbol``: the lake first, Yahoo when the lake has none."""
    from tradex_interfaces.routes.lake_simulator import _load_daily_bars

    # Lake partitions carry no spaces: "NIFTY IT" is stored as NIFTYIT.
    lake_symbol = _LAKE_ALIASES.get(symbol, symbol.replace(" ", ""))
    rows = _load_daily_bars(lake_symbol, days, None)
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
    if bars:
        return bars, "datalake"
    bars = _yahoo_bars(symbol, days)
    return bars, ("yahoo" if bars else "unavailable")


_OVERVIEW_CACHES: list[TTLCache] = []


def invalidate_overview_cache() -> None:
    """Clear all registered market overview caches after datalake writes."""
    for cache in _OVERVIEW_CACHES:
        cache.clear()


def create_market_overview_router(
    *,
    loader: SeriesLoader | None = None,
    state_provider: StateProvider | None = None,
    state_sink: StateSink | None = None,
    state_lock: asyncio.Lock | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/market", tags=["market-overview"])
    load: SeriesLoader = loader or datalake_loader

    overview_cache = TTLCache(maxsize=32)
    _OVERVIEW_CACHES.append(overview_cache)
    overview_flights = SingleFlight()
    overview_ttl = 60.0

    def _cached_overview_sync(range: str, market: str) -> dict:
        key = (range, market)
        cached = overview_cache.get(key, time.monotonic())
        if cached is not None:
            return cached
        with overview_flights.lock(key):
            cached = overview_cache.get(key, time.monotonic())
            if cached is None:
                cached = get_market_overview(
                    load, range_input=range, market_input=market
                )
                overview_cache.put(key, cached, overview_ttl, time.monotonic())
        return cached

    @router.get(
        "/overview",
        response_model=MarketOverviewResponse,
    )
    async def market_overview(
        range: str = "3M", market: str = "IN"
    ) -> MarketOverviewResponse:
        payload = await asyncio.to_thread(_cached_overview_sync, range, market)
        return MarketOverviewResponse(**payload)

    @router.get(
        "/heatmap",
        response_model=IndianHeatmapResponse,
    )
    async def indian_heatmap() -> IndianHeatmapResponse:
        result = await asyncio.to_thread(compute_indian_heatmap, load)
        if state_provider is not None:

            async def _sync_state() -> None:
                state = state_provider()
                if state is not None:
                    synced = sync_heatmap(
                        state,
                        result.sectors,
                        heatmap_as_of=result.payload["as_of"] or None,
                    )
                    if state_sink is not None:
                        state_sink(synced)

            # The read-modify-write must hold the same lock PUT /desk/state
            # uses, or a concurrent edit is overwritten by a stale snapshot.
            if state_lock is not None:
                async with state_lock:
                    await _sync_state()
            else:
                await _sync_state()
        return IndianHeatmapResponse(**result.payload)

    return router


router = create_market_overview_router()
