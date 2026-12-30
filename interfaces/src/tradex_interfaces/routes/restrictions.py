"""``/api/intraday/restrictions`` — instrument restriction facts for gate checks.

Reads the bound session broker's instrument directory (series, tick, lot)
and the module corporate action store (ex dates). Unknown fields are
returned as null rather than invented: the BFF gate treats circuit and
trade-to-trade unknowns as fail-closed.

Production note: ``corporate_action_store`` starts empty. Nothing seeds it
today (only tests populate it), so ``exDates`` is empty until a seeding
source lands. That emptiness is intentional and visible via ``source``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends
from tradex_market_data.corporate_actions import CorporateActionStore

from tradex_interfaces.contracts import RestrictionsResponse
from tradex_interfaces.routes.deps import data_broker, require_session

router = APIRouter(prefix="/api/market", tags=["intraday"])

corporate_action_store: CorporateActionStore = CorporateActionStore()


def set_corporate_action_store(store: CorporateActionStore) -> None:
    """Replace the module store. Exists for app wiring and tests."""
    global corporate_action_store
    corporate_action_store = store


#: Delivery only, no intraday: BE and BZ on the main board, ST and SZ for SMEs.
_T2T_SERIES = {"T", "T2T", "TS", "BE", "BZ", "ST", "SZ"}


def _meta_value(instrument: Any, *names: str, known: Any = None) -> Any:
    """First non-None value among instrument attr, meta attr, meta.extra, then
    ``known``: the broker registry's metadata for the instrument."""
    meta = getattr(instrument, "meta", None)
    extra = getattr(meta, "extra", None) or {}
    known = known or {}
    for name in names:
        for holder in (instrument, meta):
            value = getattr(holder, name, None) if holder is not None else None
            if value is not None:
                return value
        if isinstance(extra, dict) and extra.get(name) is not None:
            return extra[name]
        if known.get(name) is not None:
            return known[name]
    return None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _t2t_state(series: str | None, instrument: Any) -> str:
    segment = _meta_value(instrument, "segment", "instrument_segment")
    if isinstance(segment, str) and "T2T" in segment.upper():
        return "yes"
    if series in _T2T_SERIES:
        return "yes"
    if series == "EQ":
        return "no"
    return "unknown"


async def restrictions_for(
    session: Any, exchange: str, symbol: str
) -> RestrictionsResponse | None:
    """Restriction facts for one instrument; ``None`` when it is unknown."""
    wanted = symbol.strip().upper()
    broker = data_broker(session)
    results = await asyncio.to_thread(broker.search, wanted)
    venue = exchange.strip().upper()

    def _on_venue(item: Any) -> bool:
        ex = getattr(item, "exchange", None)
        return str(getattr(ex, "value", ex)).upper() == venue

    # The same symbol is listed on more than one exchange: take the asked one first.
    named = [item for item in results if str(getattr(item, "symbol", "")).upper() == wanted]
    instrument = next(iter(sorted(named, key=lambda item: not _on_venue(item))), None)
    if instrument is None:
        return None

    # A real broker keeps master-row metadata (series, tick, lot) in its
    # registry; the instruments its search returns carry none of it.
    registry = getattr(broker, "registry", None)
    known = registry.meta(instrument.instrument_id) if registry is not None else {}

    raw_series = _meta_value(instrument, "series", known=known)
    series = str(raw_series).strip().upper() if raw_series else None

    ex_dates: set[str] = set()
    for key in {wanted, f"{exchange.strip().upper()}:{wanted}"}:
        for action in corporate_action_store.get_typed(key):
            if action.ex_date:
                ex_dates.add(str(action.ex_date))

    return RestrictionsResponse(
        symbol=wanted,
        exchange=exchange.strip().upper(),
        series=series,
        isT2T=_t2t_state(series, instrument),
        freeFloatPct=_as_float(
            _meta_value(instrument, "free_float_pct", "freeFloatPct", known=known)
        ),
        circuitBandPct=_as_float(
            _meta_value(instrument, "circuit_band_pct", "circuitBandPct", known=known)
        ),
        exDates=sorted(ex_dates),
        tickSize=_as_float(_meta_value(instrument, "tick_size", "tickSize", known=known)),
        lotSize=_as_float(_meta_value(instrument, "lot_size", "lotSize", known=known)),
        source="core_directory+corporate_action_store",
    )


@router.get(
    "/restrictions/{exchange}:{symbol}",
    response_model=RestrictionsResponse,
)
async def get_restrictions(
    exchange: str,
    symbol: str,
    session: Any = Depends(require_session(404)),
) -> RestrictionsResponse:
    """Restriction facts for one instrument, or 404 when unknown."""
    from fastapi import HTTPException

    result = await restrictions_for(session, exchange, symbol)
    if result is None:
        raise HTTPException(
            status_code=404, detail=f"unknown instrument {exchange}:{symbol.strip().upper()}"
        )
    return result
