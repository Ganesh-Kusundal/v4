"""Shared WebSocket stream helpers for broker adapters.

Contains common functions used by both Dhan and Upstox WebSocket streams
to avoid code duplication.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tradex_domain.instruments import Instrument
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import Price, Quantity

from tradex_brokers.common.provider_common import instrument_from_id

#: WebSocket keepalive (AC-12). A TCP half-open socket blocks ``recv()``
#: forever with no exception, so the library-level ping/pong is the only
#: thing that turns "silently dead" into a reconnect. Dhan's server pings
#: every 10s and closes clients that don't pong within 40s, so a 10s/30s
#: client keepalive bounds dead-socket detection to ~40s worst case. The
#: timeout was 10s until 2026-12-28: on a machine at load 28 the reader
#: thread missed it and a healthy feed dropped 9 times in an hour.
WS_PING_INTERVAL = 10.0
WS_PING_TIMEOUT = 30.0


def _guard_ping_teardown(ws: Any) -> Any:
    """Serialize ``acknowledge_pending_pings`` with ``ws.protocol_mutex``.

    In ``websockets`` 15.0.1, ``Connection.acknowledge_pending_pings()``
    iterates and clears ``ws.pong_waiters`` without acquiring
    ``ws.protocol_mutex``, racing with ``ping()`` and ``acknowledge_pings()``
    during socket teardown.
    """
    orig = getattr(ws, "acknowledge_pending_pings", None)
    mutex = getattr(ws, "protocol_mutex", None)
    if (
        callable(orig)
        and not getattr(orig, "_tradex_protocol_mutex_guarded", False)
        and hasattr(mutex, "__enter__")
        and hasattr(mutex, "__exit__")
    ):

        @functools.wraps(orig)
        def _guarded_acknowledge_pending_pings(*args: Any, **kwargs: Any) -> Any:
            with mutex:
                return orig(*args, **kwargs)

        _guarded_acknowledge_pending_pings._tradex_protocol_mutex_guarded = True  # type: ignore[attr-defined]
        ws.acknowledge_pending_pings = _guarded_acknowledge_pending_pings
    return ws


def default_ws_factory(url: str) -> Any:
    """Open a real synchronous WebSocket connection (``[live]`` extra).

    Single shared factory for every broker socket (Dhan order/market/depth,
    Upstox portfolio/market): the frame cap and the ping/pong keepalive are
    pinned here so no socket can be opened without a heartbeat (AC-12).
    """
    from websockets.sync.client import connect  # noqa: PLC0415 — optional dep

    return _guard_ping_teardown(
        connect(
            url,
            max_size=2**20,
            ping_interval=WS_PING_INTERVAL,
            ping_timeout=WS_PING_TIMEOUT,
        )
    )


def fan_out_handlers(
    handlers: Mapping[str, Callable[[Any], None]],
    item: Any,
    *,
    logger: logging.Logger,
) -> None:
    """Call every registered stream handler with *item*, isolating failures.

    One subscriber raising must not stop the fan-out to the other
    subscribers, and must not kill the socket's reader thread. That
    isolation is the contract, so this is the one place a broad handler is
    deliberate: a narrow one here would turn a bad subscriber into a dead
    feed. The handler set is snapshotted first, because a handler may
    unsubscribe while it runs.
    """
    for handler in tuple(handlers.values()):
        try:
            handler(item)
        except Exception:  # noqa: BLE001 — isolation is the contract
            logger.warning("stream_handler_failed", exc_info=True)


def level_pair(raw: dict[str, Any]) -> tuple[Price, Quantity]:
    """Build a ``(Price, Quantity)`` depth level from a raw buy/sell row."""
    return (
        Price(value=Decimal(str(raw["price"]))),
        Quantity(value=Decimal(str(raw["quantity"]))),
    )


def row_to_quote(
    instrument: Instrument,
    row: dict[str, Any],
    *,
    provider: str,
) -> Quote:
    """Build a domain ``Quote`` from a REST-shaped row dict."""
    depth_data = row.get("depth") or {}
    buys = depth_data.get("buy") or []
    sells = depth_data.get("sell") or []
    bid = Price(value=Decimal(str(buys[0]["price"]))) if buys else None
    ask = Price(value=Decimal(str(sells[0]["price"]))) if sells else None
    ltp = Price(value=Decimal(str(row.get("last_price", 0))))
    volume = (
        Quantity(Decimal(str(row["volume"])))
        if "volume" in row and row["volume"]
        else None
    )
    open_interest = (
        Quantity(value=Decimal(str(row["oi"]))) if row.get("oi") else None
    )
    prev_raw = row.get("prev_close", row.get("prev_close_price", row.get("previous_close")))
    prev_close = Price(value=Decimal(str(prev_raw))) if prev_raw else None
    ts = None
    if row.get("timestamp"):
        try:
            ts = datetime.fromisoformat(str(row["timestamp"]))
        except (ValueError, TypeError):
            ts = None
    # ponytail: depth construction single-sourced via build_depth (SMELL-04)
    depth_obj: Depth | None = None
    if buys or sells:
        from tradex_domain import build_depth

        depth_obj = build_depth(
            instrument,
            bids_raw=[b for b in buys if isinstance(b, dict)],
            asks_raw=[a for a in sells if isinstance(a, dict)],
            timestamp=ts,
        )
    metadata: dict[str, object] | None = None
    greeks = row.get("greeks", row.get("option_greeks"))
    if isinstance(greeks, dict) and greeks:
        metadata = {"greeks": dict(greeks)}
    return Quote(
        instrument=instrument,
        ltp=ltp,
        bid=bid,
        ask=ask,
        prev_close=prev_close,
        volume=volume,
        open_interest=open_interest,
        depth=depth_obj,
        metadata=metadata,
        timestamp=ts or datetime.now(UTC),
        provider=provider,
    )


def cached_instrument(
    cache: dict[str, Instrument],
    registry: Any,
    key: str,
    *,
    segment: int | None = None,
    segment_exchanges: dict[int, str] | None = None,
) -> Instrument | None:
    """Resolve *key* through *cache*, building from the registry on a miss.

    One helper for every backend's ``_cached_instrument``: with *segment* set
    (Dhan market frames), a segment-qualified lookup is tried first so
    cross-segment id collisions cannot resolve to the wrong exchange;
    otherwise the bare key resolves directly.
    """
    cache_key = f"{segment}:{key}" if segment is not None else key
    if cache_key in cache:
        return cache[cache_key]
    instrument_id = None
    if segment is not None and segment_exchanges:
        exchange = segment_exchanges.get(segment)
        if exchange is not None:
            instrument_id = registry.resolve(f"{exchange}:{key}")
    if instrument_id is None:
        instrument_id = registry.resolve(key)
    if instrument_id is None:
        return None
    instrument = instrument_from_id(instrument_id)
    cache[cache_key] = instrument
    return instrument


__all__ = [
    "WS_PING_INTERVAL",
    "WS_PING_TIMEOUT",
    "cached_instrument",
    "default_ws_factory",
    "fan_out_handlers",
    "level_pair",
    "row_to_quote",
]
