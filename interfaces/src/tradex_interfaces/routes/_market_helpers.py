"""Pure transformation helpers for the ``/option-chain`` and ``/future-chain`` routes.

These functions used to live in :mod:`tradex_trading.interface.fastapi_app`
(underscore-prefixed) but they are only used by
:mod:`tradex_trading.interface.routes.market_data`, so they belong in the
market-data module's package. They are pure transformers — no FastAPI or
request-context coupling — so the rename drops the leading underscore.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tradex_domain.errors import SDKError
from tradex_domain.instruments import Future

from tradex_interfaces.routes.deps import data_broker, session_own


def resolve_underlying_instrument(session: Any, raw: str) -> Any:
    """Resolve a user-provided underlying string to a domain Instrument.

    Accepts ``EXCHANGE:SYMBOL`` (e.g. ``MCX:GOLD``), a registry alias/key,
    or a bare symbol found by searching the loaded master. Raises
    ``LookupError`` when nothing resolves.
    """
    from tradex_brokers.common.provider_common import instrument_from_id
    from tradex_domain.value_objects import InstrumentId

    stripped = raw.strip()
    if "::" not in stripped and ":" in stripped:
        try:
            return instrument_from_id(InstrumentId.parse(stripped))
        except ValueError:
            pass
    broker = session_own(session, "_data_broker") or getattr(session, "_broker", None)
    registry = getattr(broker, "registry", None)
    if registry is not None:
        iid = registry.resolve(stripped)
        if iid is not None:
            return instrument_from_id(iid)
    try:
        results = list(data_broker(session).search(stripped))
    except Exception:  # noqa: BLE001 — search is best-effort resolution
        results = []
    for inst in results:
        iid = getattr(inst, "instrument_id", None)
        if iid is not None and iid.underlying.upper() == stripped.upper():
            return inst
    raise LookupError(f"unknown underlying instrument: {stripped!r}")


def _atm_strike(pairs: Any, reference_price: Any) -> str | None:
    """Nearest listed strike to *reference_price* as a string, or None without both."""
    if reference_price is None or not pairs:
        return None
    reference = float(reference_price.value)
    nearest = min(pairs, key=lambda pair: abs(float(pair.strike.value) - reference))
    return str(nearest.strike.value)


def serialize_option_chain(chain: Any) -> dict:
    """Serialize an OptionChain into a JSON-friendly dict."""
    expiries = []
    for exp in chain.expiries():
        expiries.append(
            {
                "expiry": exp.expiry_date.isoformat(),
                "reference_price": (
                    str(exp.reference_price.value) if exp.reference_price is not None else None
                ),
                "atm_strike": _atm_strike(exp.pairs, exp.reference_price),
                "pairs": [
                    {
                        "strike": str(p.strike.value),
                        "call": str(p.call.instrument_id),
                        "put": str(p.put.instrument_id),
                        **({"call_leg": dict(p.call_leg)} if getattr(p, "call_leg", None) else {}),
                        **({"put_leg": dict(p.put_leg)} if getattr(p, "put_leg", None) else {}),
                    }
                    for p in exp.pairs
                ],
            }
        )
    return {"underlying": str(chain.underlying.instrument_id), "expiries": expiries}


def _underlying_price(session: Any, underlying: Any) -> Any:
    """Last price of *underlying*, or None when the broker has none.

    Commodities and currencies have no price of their own, so their nearest
    future stands in, as it does in Dhan's own chain request.
    """
    broker = data_broker(session)
    exchange = underlying.exchange.value
    try:
        if exchange not in {"NSE", "BSE", "NFO", "BFO", "IDX"} and not isinstance(
            underlying, Future
        ):
            underlying = broker.future_chain(underlying)[0]
        price = broker.ltp(underlying)
    except (SDKError, OSError, LookupError, ValueError, RuntimeError):
        return None  # live enrichment is best-effort
    return price if price.value > 0 else None  # brokers report a missing price as 0


def enrich_chain_live(session: Any, chain: Any, max_strikes: int = 11) -> dict:
    """Attach real-time LTP / OI / volume / greeks to the nearest expiry's strikes.

    Best-effort: batch-quotes the ATM-centred strike window (nearest expiry
    first) and attaches ``call_live``/``put_live`` legs per pair. Any quote
    failure degrades to the static chain rather than erroring the request.

    MCX (and other non-NFO/BFO/IDX) underlyings have no REST batch-quote
    endpoint, so OI/volume enrichment is opted out — only the ATM LTP window
    is kept, fetched per-leg and best-effort. Greeks ride in ``quote.metadata``
    when the provider feed carries them (Upstox WS ``option_greeks``).
    """
    expiries = chain.expiries()
    if not expiries:
        return {"underlying": str(chain.underlying.instrument_id), "live": True, "expiries": []}
    underlying_exchange = str(getattr(chain.underlying.exchange, "value", "")).upper()
    batch_supported = underlying_exchange in {"NFO", "BFO", "IDX"}
    target = min(expiries, key=lambda exp: exp.expiry_date)
    if target.reference_price is None:
        # A chain built from the contract list carries no price.
        price = _underlying_price(session, chain.underlying)
        expiries = [
            replace(exp, reference_price=exp.reference_price or price) for exp in expiries
        ]
        target = min(expiries, key=lambda exp: exp.expiry_date)
    if target.reference_price is not None:
        reference = target.reference_price.value
        chosen = sorted(target.pairs, key=lambda p: abs(p.strike.value - reference))[:max_strikes]
    else:
        # The middle of the list is a better guess than its far edge.
        start = max(0, (len(target.pairs) - max_strikes) // 2)
        chosen = target.pairs[start : start + max_strikes]
    instruments = [inst for p in chosen for inst in (p.call, p.put)]
    quotes: dict[Any, Any] = {}
    if batch_supported:
        try:
            quotes = data_broker(session).quote_batch(instruments)
        except Exception:  # noqa: BLE001 — live enrichment is best-effort
            quotes = {}
    by_id = {str(iid): quote for iid, quote in quotes.items()}
    # ATM-window ids only — the per-leg LTP fallback below must never fan out
    # over the whole chain (MCX has ~1800 pairs; that would be thousands of
    # REST calls).
    chosen_ids = {str(i.instrument_id) for i in instruments}

    def _leg(instrument_id: str, inst: Any) -> dict | None:
        if instrument_id not in chosen_ids:
            return None
        quote = by_id.get(instrument_id)
        if quote is None and not batch_supported:
            # MCX: no REST batch quotes — fetch LTP per-leg (ATM window only).
            try:
                quote = data_broker(session).ltp(inst)
            except Exception:  # noqa: BLE001 — best-effort LTP
                return None
            return {"ltp": str(quote.value)}
        if quote is None:
            return None
        metadata = quote.metadata or {}
        greeks = metadata.get("greeks")
        return {
            "ltp": str(quote.ltp.value),
            "oi": str(quote.open_interest.value) if quote.open_interest is not None else None,
            "volume": str(quote.volume.value) if quote.volume is not None else None,
            "greeks": dict(greeks) if isinstance(greeks, dict) else None,
        }

    def _merged_leg(static_leg: Any, live_leg: dict | None) -> dict | None:
        """OC-attached leg baseline overlaid with fresher live ltp/oi/volume."""
        if not static_leg:
            return None
        merged = dict(static_leg)
        if live_leg:
            for key in ("ltp", "oi", "volume"):
                if live_leg.get(key) is not None:
                    merged[key] = live_leg[key]
        return merged

    out_expiries = []
    for exp in expiries:
        pairs_out = []
        for p in exp.pairs:
            call_live = _leg(str(p.call.instrument_id), p.call)
            put_live = _leg(str(p.put.instrument_id), p.put)
            pair = {
                "strike": str(p.strike.value),
                "call": str(p.call.instrument_id),
                "put": str(p.put.instrument_id),
                "call_live": call_live,
                "put_live": put_live,
            }
            call_leg = _merged_leg(getattr(p, "call_leg", None), call_live)
            put_leg = _merged_leg(getattr(p, "put_leg", None), put_live)
            if call_leg is not None:
                pair["call_leg"] = call_leg
            if put_leg is not None:
                pair["put_leg"] = put_leg
            pairs_out.append(pair)
        out_expiries.append(
            {
                "expiry": exp.expiry_date.isoformat(),
                "reference_price": (
                    str(exp.reference_price.value) if exp.reference_price is not None else None
                ),
                "atm_strike": _atm_strike(exp.pairs, exp.reference_price),
                "pairs": pairs_out,
            }
        )
    return {
        "underlying": str(chain.underlying.instrument_id),
        "live": True,
        "expiries": out_expiries,
    }
