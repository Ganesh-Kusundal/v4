"""``/quotes``, ``/search``, ``/history``, ``/option-chain``, ``/future-chain``."""

from __future__ import annotations

import asyncio
import heapq
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from tradex_domain.enums import AssetClass
from tradex_domain.universe import available_universes, load_universe

from tradex_interfaces.contracts import (
    FutureChainResponse,
    HistoryBar,
    OptionChainResponse,
    SearchResultItem,
)
from tradex_interfaces.routes._market_helpers import (
    enrich_chain_live,
    resolve_underlying_instrument,
    serialize_option_chain,
)
from tradex_interfaces.routes.deps import data_broker, get_session, require_session

router = APIRouter()




@router.get(
    "/api/market/instruments",
    response_model=list[SearchResultItem],
)
async def search_instruments(
    q: str,
    session: Any | None = Depends(get_session),
) -> list[SearchResultItem]:
    """The 50 best matches for ``q``, best first."""
    if session is None:
        return []

    def search() -> list[SearchResultItem]:
        wanted = q.strip().upper()

        def rank(instrument: Any) -> tuple[bool, ...]:
            symbol = instrument.symbol.upper()
            return (
                instrument.asset_class != AssetClass.EQUITY,
                str(instrument.exchange) != "NSE",
                symbol != wanted,
                not symbol.startswith(wanted),
            )

        return [
            SearchResultItem(
                instrument_id=str(instrument.instrument_id),
                symbol=instrument.symbol,
                exchange=str(instrument.exchange),
                asset_class=str(instrument.asset_class.value).lower(),
            )
            for instrument in heapq.nsmallest(50, data_broker(session).search(q), key=rank)
        ]

    return await asyncio.to_thread(search)


@router.get(
    "/api/market/universe/{name}",
    response_model=list[SearchResultItem],
)
async def list_universe(name: str) -> list[SearchResultItem]:
    """Constituents of a checked-in index list, e.g. ``nifty50``."""
    if name not in available_universes():
        raise HTTPException(status_code=404, detail=f"unknown universe: {name}")
    return [
        SearchResultItem(
            instrument_id=str(instrument.instrument_id),
            symbol=instrument.symbol,
            exchange=str(instrument.exchange),
            asset_class=str(instrument.asset_class.value).lower(),
        )
        for instrument in await asyncio.to_thread(load_universe, name)
    ]


def _load_history_bars(
    session: Any, instrument_id: str, timeframe: str, limit: int
) -> list[HistoryBar]:
    """Sync broker-history fetch + bar mapping, run on a worker thread.

    ``broker.history`` is the sync REST call ``ParallelHistoryFetcher``
    already makes from a ``ThreadPoolExecutor`` in production; the mapping
    loop over the returned series rides along so a large series is also
    built off the loop.
    """
    from tradex_brokers.common.provider_common import instrument_from_id
    from tradex_domain.enums import Timeframe
    from tradex_domain.value_objects import InstrumentId

    iid = InstrumentId.parse(instrument_id)
    instrument = instrument_from_id(iid)
    tf = Timeframe(timeframe)
    history = data_broker(session).history(instrument, tf)
    bars = []
    for bar in history:
        bars.append(HistoryBar(
            timestamp=str(bar.timestamp),
            open=float(bar.ohlc.open.value),
            high=float(bar.ohlc.high.value),
            low=float(bar.ohlc.low.value),
            close=float(bar.ohlc.close.value),
            volume=float(bar.volume.value) if bar.volume else 0,
        ))
    # Newest bars, as the chart history route does.
    return bars[-limit:] if limit > 0 else []


@router.get(
    "/api/market/option-chain/{underlying}",
    response_model=OptionChainResponse,
)
async def get_option_chain(
    underlying: str,
    expiry: str | None = None,
    live: bool = False,
    session: Any = Depends(require_session(400)),
) -> OptionChainResponse:
    """Option chain for an underlying.

    ``underlying`` accepts ``EXCHANGE:SYMBOL`` (e.g. ``MCX:GOLD``), a
    registry alias/key, or a bare symbol resolved from the loaded master.
    NFO/BFO chains come from the live REST endpoint (OI/volume/greeks);
    MCX and other non-NFO exchanges are derived from the instrument master.
    An optional ``expiry`` (YYYY-MM-DD) filters to a single expiry.
    ``live=true`` enriches the nearest expiry's strikes with real-time
    LTP / OI / volume (best-effort batch quotes for the ATM region).
    """
    try:
        return await asyncio.to_thread(
            _load_option_chain, session, underlying, expiry, live
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _load_option_chain(
    session: Any, underlying: str, expiry: str | None, live: bool
) -> OptionChainResponse:
    """Sync chain resolution + broker REST + (live) enrichment, off-loop.

    Resolution may fall back to ``broker.search``, the chain fetch is REST,
    and live enrichment issues per-leg quote calls — all blocking work that
    previously ran on the event loop. Broker calls from worker threads are
    the ``ParallelHistoryFetcher`` precedent (see ``_load_history_bars``).
    """
    inst = resolve_underlying_instrument(session, underlying)
    chain = data_broker(session).get_option_chain(inst, expiry)
    if live:
        raw = enrich_chain_live(session, chain)
        return OptionChainResponse(**raw)
    raw = serialize_option_chain(chain)
    return OptionChainResponse(**raw)


@router.get(
    "/api/market/future-chain/{underlying}",
    response_model=FutureChainResponse,
)
async def get_future_chain(
    underlying: str,
    session: Any = Depends(require_session(400)),
) -> FutureChainResponse:
    """Future contracts on an underlying, derived from the loaded master."""
    try:
        return await asyncio.to_thread(_load_future_chain, session, underlying)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _load_future_chain(session: Any, underlying: str) -> FutureChainResponse:
    """Sync master resolution + future-chain derivation, off-loop."""
    inst = resolve_underlying_instrument(session, underlying)
    futures = data_broker(session).future_chain(inst)
    return FutureChainResponse(
        underlying=str(inst.instrument_id),
        futures=[
            {
                "instrument": str(f.instrument_id),
                "symbol": f.symbol,
                "expiry": f.expiry.isoformat() if getattr(f, "expiry", None) else None,
            }
            for f in futures
        ],
    )
