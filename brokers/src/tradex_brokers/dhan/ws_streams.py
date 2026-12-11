"""Dhan WebSocket quote and depth streams.

Provider WebSocket transports for portfolio/order streams:

* Dhan order-update stream: a token+clientId query-authenticated socket
  pushing native order rows as JSON.
* Dhan market-data stream: binary frames; mode via RequestCode (15/17/21).
* Dhan depth stream: binary frames via RequestCode 23.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from tradex_domain import build_depth
from tradex_domain.errors import (
    CapabilityNotSupportedError,
    SessionStateError,
)
from tradex_domain.execution import Order, Position
from tradex_domain.instruments import Instrument
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import InstrumentId

from tradex_brokers.common.provider_common import instrument_from_id
from tradex_brokers.common.ws_reconnect import AutoReconnectMixin
from tradex_brokers.common.ws_shared import (
    default_ws_factory,
    row_to_quote,
)
from tradex_brokers.common.ws_subscriptions import SubscriptionLedger
from tradex_brokers.dhan.client import dhan_segment
from tradex_brokers.dhan.tick_parser import SEGMENT_EXCHANGE, parse_tick_frames

log = logging.getLogger(__name__)

WsFactory = Callable[[str], Any]
MapOrder = Callable[[Mapping[str, Any]], Order]
MapPosition = Callable[[Mapping[str, Any]], Position | None]

#: Official Dhan order-update websocket (dhanhq ``OrderUpdate`` endpoint).
DHAN_ORDER_UPDATE_WS_URL = "wss://api-feed.dhan.co/v2/orderUpdate"
#: Official Dhan market-data websocket (modes selected by RequestCode:
#: 15 ticker / 17 quote / 21 full — see dhanhq annexure).
DHAN_MARKET_DATA_WS_URL = "wss://api-feed.dhan.co"
#: Subscribe Ticker Packet (LTP + LTT). Required for IDX_I spot indices.
DHAN_SUBSCRIBE_TICKER = 15
#: Subscribe Full Packet (LTP + vol/OI + 5-level depth). Not 15 (ticker-only).
DHAN_SUBSCRIBE_FULL = 21
#: Dhan caps one subscribe frame's InstrumentList; larger sets are chunked.
_DHAN_MAX_SUBSCRIBE_BATCH = 100
#: Official Dhan depth-20 websocket (RequestCode 23 binary feed).
DHAN_DEPTH_20_WS_URL = "wss://depth-api-feed.dhan.co/twentydepth"

#: Subscription modes. Dhan serves quotes and depth on separate sockets, so
#: each backend has exactly one mode; naming it keeps the shared ledger the
#: only place that knows how a subscription is tracked.
_MARKET_MODE = "quotes"
_DEPTH_MODE = "depth"


def _dhan_instrument_list(
    instruments: Iterable[Instrument], registry: Any
) -> list[dict[str, str]]:
    """Shape instruments into Dhan's ``{ExchangeSegment, SecurityId}`` rows.

    Shared by the market and depth sockets — the payload is identical, only the
    RequestCode differs, and two copies of this key/segment handling is how the
    two feeds drifted apart before.
    """
    rows: list[dict[str, str]] = []
    for instrument in instruments:
        key = registry.provider_key(instrument.instrument_id)
        if key is None:
            continue
        key_str = str(key)
        if ":" in key_str:
            key_str = key_str.split(":", 1)[1]
        rows.append(
            {"ExchangeSegment": dhan_segment(instrument), "SecurityId": key_str}
        )
    return rows


def _send_frames(
    ws: Any, request_code: int, rows: Sequence[dict[str, str]]
) -> None:
    """Send *rows* in RequestCode frames of at most _DHAN_MAX_SUBSCRIBE_BATCH."""
    for offset in range(0, len(rows), _DHAN_MAX_SUBSCRIBE_BATCH):
        chunk = list(rows[offset : offset + _DHAN_MAX_SUBSCRIBE_BATCH])
        ws.send(
            json.dumps(
                {
                    "RequestCode": request_code,
                    "InstrumentCount": len(chunk),
                    "InstrumentList": chunk,
                }
            )
        )


class DhanOrderStreamBackend(AutoReconnectMixin):
    """Dhan order-update websocket: token+clientId auth, JSON order rows.

    Order-update sockets push every update with no subscribe frame, so
    ``_resubscribe`` is a no-op; reconnection reopens with a fresh token.
    """

    def __init__(
        self,
        *,
        token_provider: Callable[[], str],
        client_id: str,
        map_order: MapOrder,
        ws_url: str = DHAN_ORDER_UPDATE_WS_URL,
        ws_factory: WsFactory | None = None,
        reconnect: bool = True,
    ) -> None:
        self._ws_url = ws_url
        self._token_provider = token_provider
        self._client_id = client_id
        self._map_order = map_order
        self._ws_factory = ws_factory or default_ws_factory
        self._order_handlers: dict[str, Callable[[Order], None]] = {}
        self._ws: Any | None = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._init_reconnect(reconnect=reconnect)

    def subscribe_quotes(self, instruments: object, handler: object) -> object:
        raise CapabilityNotSupportedError(
            "Dhan quote websocket feed lands in a later wave; use polling quotes"
        )

    def subscribe_positions(self, handler: object) -> object:
        raise CapabilityNotSupportedError(
            "Dhan order-update feed carries order updates only; poll positions"
        )

    def subscribe_orders(self, handler: Callable[[Order], None]) -> object:
        subscription_id = f"dhan-order-{id(handler)}"
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Dhan order-update stream is closed")
            self._order_handlers[subscription_id] = handler
        try:
            self._ensure_ws()
        except Exception:
            with self._state_lock:
                self._order_handlers.pop(subscription_id, None)
            raise
        return subscription_id

    def unsubscribe(self, subscription: str) -> None:
        with self._state_lock:
            self._order_handlers.pop(subscription, None)

    def _open_socket(self) -> Any:
        """Open a new order-update socket with a fresh token (reconnect)."""
        url = (
            f"{self._ws_url}?version=2"
            f"&token={self._token_provider()}&clientId={self._client_id}"
            f"&authType=2"
        )
        return self._ws_factory(url)

    def _resubscribe(self, ws: Any) -> None:
        """Order-update sockets push every update; there is nothing to replay."""

    _log_prefix = "dhan_order"

    def feed_raw(self, raw: bytes | str) -> None:
        """Decode one JSON order-update frame (single row or list) and dispatch."""
        if isinstance(raw, (bytes, bytearray)):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                return
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return
        rows = msg if isinstance(msg, list) else [msg]
        for row in rows:
            if not isinstance(row, dict):
                continue
            if "orderId" not in row and str(row.get("type") or "") != "order":
                continue
            try:
                order = self._map_order(row)
            except Exception:  # noqa: BLE001
                log.warning("dhan_order_update_unmapped", exc_info=True)
                continue
            for handler in tuple(self._order_handlers.values()):
                try:
                    handler(order)
                except Exception:  # noqa: BLE001
                    log.warning("stream_handler_failed", exc_info=True)


# ---------------------------------------------------------------------------
# Market-data streaming backends
# ---------------------------------------------------------------------------


def _shape_dhan_quote_row(payload: dict[str, Any]) -> dict[str, Any]:
    """Shape a raw Dhan quote WS payload into a REST-shaped row dict."""
    row: dict[str, Any] = {
        "last_price": payload.get("last_price", 0),
        "timestamp": payload.get("last_trade_time", payload.get("timestamp")),
        "depth": payload.get("depth", {"buy": [], "sell": []}),
        "ohlc": payload.get("ohlc"),
        "volume": payload.get("volume"),
        "oi": payload.get("oi"),
        "prev_close": payload.get("prev_close"),
    }
    greeks = payload.get("greeks", payload.get("option_greeks"))
    if isinstance(greeks, dict) and greeks:
        row["greeks"] = dict(greeks)
    return row


class DhanMarketDataStreamBackend(AutoReconnectMixin):
    """Dhan market-data stream: binary frames; subscribe via RequestCode 21 (Full)."""

    def __init__(
        self,
        *,
        token_provider: Callable[[], str],
        client_id: str,
        registry: Any,
        ws_url: str = DHAN_MARKET_DATA_WS_URL,
        ws_factory: WsFactory | None = None,
        reconnect: bool = True,
    ) -> None:
        self._ws_url = ws_url
        self._token_provider = token_provider
        self._client_id = client_id
        self._registry = registry
        self._ws_factory = ws_factory or default_ws_factory
        self._quote_handlers: dict[str, Callable[[Quote], None]] = {}
        #: One owner for refcounts, per-subscription sets and the live wire set.
        self._subscriptions = SubscriptionLedger(
            provider_key=self._registry.provider_key
        )
        self._instrument_cache: dict[str, Instrument] = {}
        self._ws: Any | None = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._init_reconnect(reconnect=reconnect)

    @property
    def _subscribed_instruments(self) -> list[Instrument]:
        """The live wire set, replayed on reconnect."""
        return self._subscriptions.wire()

    @property
    def _instrument_refs(self) -> dict[InstrumentId, int]:
        return self._subscriptions.flat_refs()

    def subscribe_quotes(
        self, instruments: Sequence[Instrument], handler: Callable[[Quote], None]
    ) -> str:
        subscription_id = f"dhan-market-{id(handler)}"
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Dhan market-data stream is closed")
            fresh_handler = subscription_id not in self._quote_handlers
            self._quote_handlers[subscription_id] = handler
            added = [
                inst
                for inst in instruments
                if not self._subscriptions.holds(subscription_id, inst)
            ]
            new_instruments = self._subscriptions.register(
                subscription_id, instruments, mode=_MARKET_MODE
            )
        try:
            # A fresh open already replayed the live wire set, new instruments
            # included — sending the delta on top of it subscribes everything
            # twice.
            opened = self._ensure_ws()
            if new_instruments and not opened:
                self._send_subscribe(new_instruments)
        except Exception:
            # Registration must be atomic, but the id is per *handler* and
            # callers reuse one handler for incremental adds — so undo only
            # what this call added, never the subscription it extends.
            with self._state_lock:
                self._subscriptions.release(added, subscription_id=subscription_id)
                if fresh_handler:
                    self._quote_handlers.pop(subscription_id, None)
            raise
        return subscription_id

    def unsubscribe(self, subscription: str) -> None:
        with self._state_lock:
            self._quote_handlers.pop(subscription, None)
            self._subscriptions.release_subscription(subscription)

    def unsubscribe_instruments(
        self, instruments: Sequence[Instrument], subscription: str | None = None
    ) -> None:
        """Drop *instruments* from the live wire set (partial unsubscribe).

        Dhan's market feed has no per-instrument unsubscribe frame, so the
        pruning lands on the tracked wire set: reconnects replay only live
        instruments and the set stops growing toward the broker's cap.
        """
        with self._state_lock:
            self._subscriptions.release(instruments, subscription_id=subscription)

    def _open_socket(self) -> Any:
        """Open a new market socket with a fresh token (used on reconnect)."""
        url = (
            f"{self._ws_url}?version=2"
            f"&token={self._token_provider()}&clientId={self._client_id}"
            f"&authType=2"
        )
        return self._ws_factory(url)

    def _resubscribe(self, ws: Any) -> None:
        """Replay the live subscription set on a freshly opened socket."""
        # Snapshot under the state lock — subscribe/unsubscribe threads mutate
        # the wire set concurrently with the reconnect worker.
        with self._state_lock:
            instruments = self._subscriptions.wire()
        if instruments and hasattr(ws, "send"):
            self._send_subscribe(instruments)

    def _send_subscribe(self, instruments: Sequence[Instrument]) -> None:
        ws = self._ws
        if ws is None or not hasattr(ws, "send"):
            return
        instrument_list = _dhan_instrument_list(instruments, self._registry)
        if not instrument_list:
            return
        ticker_list = [item for item in instrument_list if item["ExchangeSegment"] == "IDX_I"]
        full_list = [item for item in instrument_list if item["ExchangeSegment"] != "IDX_I"]
        # ponytail: mode IS the RequestCode (15 ticker / 17 quote / 21 full)
        if ticker_list:
            _send_frames(ws, DHAN_SUBSCRIBE_TICKER, ticker_list)
        if full_list:
            _send_frames(ws, DHAN_SUBSCRIBE_FULL, full_list)

    _log_prefix = "dhan_market"

    def _cached_instrument(
        self, key: str, segment: int | None = None
    ) -> Instrument | None:
        """Return a cached Instrument for *key*, building on miss.

        *key* is Dhan's bare numeric security id. Master rows register
        ``{exchange}:{security_id}`` keys, so a segment-qualified lookup is
        tried first when *segment* is present to prevent cross-segment collisions.
        """
        cache_key = f"{segment}:{key}" if segment is not None else key
        if cache_key in self._instrument_cache:
            return self._instrument_cache[cache_key]
        instrument_id = None
        if segment is not None:
            exchange = SEGMENT_EXCHANGE.get(segment)
            if exchange is not None:
                instrument_id = self._registry.resolve(f"{exchange}:{key}")
        if instrument_id is None:
            instrument_id = self._registry.resolve(key)
        if instrument_id is None:
            return None
        instrument = instrument_from_id(instrument_id)
        self._instrument_cache[cache_key] = instrument
        return instrument

    def _dispatch_row(self, row: dict[str, Any]) -> None:
        """Build a Quote from a REST-shaped row and fan out to handlers.

        Only frames carrying an LTP (ticker/quote/full) produce quotes; OI and
        prev-close frames have no price update and are skipped.
        """
        if "last_price" not in row:
            return
        security_id = row.get("security_id")
        if security_id is None:
            return
        instrument = self._cached_instrument(
            str(security_id), segment=row.get("exchange_segment")
        )
        if instrument is None:
            return
        quote = row_to_quote(instrument, row, provider="dhan")
        for handler in tuple(self._quote_handlers.values()):
            try:
                handler(quote)
            except Exception:  # noqa: BLE001
                log.warning("stream_handler_failed", exc_info=True)

    def _handle_server_disconnect(self) -> None:
        """Close the socket on a server disconnect frame and schedule reconnect.

        Dhan throttles connections by closing the feed with a disconnect
        frame. Without handling it the socket was left in limbo with no
        reconnect armed (the exact Dhan throttle signature observed live).
        """
        with self._state_lock:
            ws = self._ws
            self._ws = None
        if ws is not None and hasattr(ws, "close"):
            try:
                ws.close()
            except Exception:  # noqa: BLE001 — teardown
                pass
        self._schedule_reconnect()

    def feed_raw(self, raw: bytes | str) -> None:
        """Decode one Dhan market-data frame and dispatch to handlers.

        The market-data socket streams *binary* tick packets (see
        :mod:`tradex_brokers.dhan.tick_parser`); a small JSON path is kept for
        textual frames. Order-update frames (``orderId`` / type ``order``) are
        skipped — the order feed is serviced by :class:`DhanOrderStreamBackend`.
        """
        if isinstance(raw, (bytes, bytearray)):
            rows = parse_tick_frames(raw)
            if rows is not None:
                for row in rows:
                    if row.get("type") == "disconnect":
                        log.warning(
                            "dhan_market_feed_disconnect code=%s", row.get("error_code")
                        )
                        self._handle_server_disconnect()
                        return
                    self._dispatch_row(row)
                return
            # Not a recognized binary frame — try the legacy JSON path.
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return
            raw = text
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        if "orderId" in msg or str(msg.get("type") or "") == "order":
            return
        segment = msg.get("segment") or msg.get("ExchangeSegment") or ""
        sec_id = msg.get("securityId") or msg.get("SecurityId") or ""
        if not segment or not sec_id:
            return
        instrument = self._cached_instrument(str(sec_id))
        if instrument is None:
            return
        row = _shape_dhan_quote_row(msg)
        quote = row_to_quote(instrument, row, provider="dhan")
        for handler in tuple(self._quote_handlers.values()):
            try:
                handler(quote)
            except Exception:  # noqa: BLE001
                log.warning("stream_handler_failed", exc_info=True)


class DhanDepthStreamBackend(AutoReconnectMixin):
    """Dhan dedicated depth stream: binary frames via RequestCode 23."""

    def __init__(
        self,
        *,
        token_provider: Callable[[], str],
        client_id: str,
        registry: Any,
        ws_url: str = DHAN_DEPTH_20_WS_URL,
        total_slots: int = 20,
        ws_factory: WsFactory | None = None,
        reconnect: bool = True,
    ) -> None:
        self._ws_url = ws_url
        self._token_provider = token_provider
        self._client_id = client_id
        self._registry = registry
        self._total_slots = total_slots
        self._header_carries_security_id = total_slots <= 20
        self._ws_factory = ws_factory or default_ws_factory
        self._depth_handlers: dict[str, Callable[[Depth], None]] = {}
        #: One owner for refcounts, per-subscription sets and the live wire set.
        self._subscriptions = SubscriptionLedger(
            provider_key=self._registry.provider_key
        )
        self._instrument_cache: dict[str, Instrument] = {}
        self._ws: Any | None = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._init_reconnect(reconnect=reconnect)

    @property
    def _subscribed_instruments(self) -> list[Instrument]:
        """The live wire set, replayed on reconnect."""
        return self._subscriptions.wire()

    @property
    def _instrument_refs(self) -> dict[InstrumentId, int]:
        return self._subscriptions.flat_refs()

    def subscribe_depth(
        self, instruments: Sequence[Instrument], handler: Callable[[Depth], None]
    ) -> str:
        subscription_id = f"dhan-depth-{id(handler)}"
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Dhan depth stream is closed")
            fresh_handler = subscription_id not in self._depth_handlers
            self._depth_handlers[subscription_id] = handler
            added = [
                inst
                for inst in instruments
                if not self._subscriptions.holds(subscription_id, inst)
            ]
            new_instruments = self._subscriptions.register(
                subscription_id, instruments, mode=_DEPTH_MODE
            )
        try:
            # A fresh open already replayed the live wire set, new instruments
            # included — sending the delta on top of it subscribes everything
            # twice.
            opened = self._ensure_ws()
            if new_instruments and not opened:
                self._send_subscribe(new_instruments)
        except Exception:
            # Registration must be atomic, but the id is per *handler* and
            # callers reuse one handler for incremental adds — so undo only
            # what this call added, never the subscription it extends.
            with self._state_lock:
                self._subscriptions.release(added, subscription_id=subscription_id)
                if fresh_handler:
                    self._depth_handlers.pop(subscription_id, None)
            raise
        return subscription_id

    def unsubscribe(self, subscription: str) -> None:
        with self._state_lock:
            self._depth_handlers.pop(subscription, None)
            self._subscriptions.release_subscription(subscription)

    def unsubscribe_instruments(
        self, instruments: Sequence[Instrument], subscription: str | None = None
    ) -> None:
        """Drop *instruments* from the live wire set (partial unsubscribe).

        Dhan's depth feed has no per-instrument unsubscribe frame, so the
        pruning lands on the tracked wire set: reconnects replay only live
        instruments and the set stops growing toward the broker's cap.
        """
        with self._state_lock:
            self._subscriptions.release(instruments, subscription_id=subscription)

    def _open_socket(self) -> Any:
        """Open a new depth socket with a fresh token (used on reconnect)."""
        url = (
            f"{self._ws_url}?token={self._token_provider()}"
            f"&clientId={self._client_id}&authType=2"
        )
        return self._ws_factory(url)

    def _resubscribe(self, ws: Any) -> None:
        """Replay the live subscription set on a freshly opened socket."""
        # Snapshot under the state lock — subscribe/unsubscribe threads mutate
        # the wire set concurrently with the reconnect worker.
        with self._state_lock:
            instruments = self._subscriptions.wire()
        if instruments and hasattr(ws, "send"):
            self._send_subscribe(instruments)

    def _send_subscribe(self, instruments: Sequence[Instrument]) -> None:
        ws = self._ws
        if ws is None or not hasattr(ws, "send"):
            return
        instrument_list = _dhan_instrument_list(instruments, self._registry)
        if not instrument_list:
            return
        # Task 20 item 9: same 100-cap chunking as the market-data
        # backend — one RequestCode-23 frame must not exceed
        # _DHAN_MAX_SUBSCRIBE_BATCH instruments.
        _send_frames(ws, 23, instrument_list)

    _log_prefix = "dhan_depth"

    def _dispatch_frame(self, raw: Any) -> None:
        if isinstance(raw, (bytes, bytearray)):
            self.feed_raw(bytes(raw))

    def _cached_instrument(self, key: str) -> Instrument | None:
        if key in self._instrument_cache:
            return self._instrument_cache[key]
        instrument_id = self._registry.resolve(key)
        if instrument_id is None:
            return None
        instrument = instrument_from_id(instrument_id)
        self._instrument_cache[key] = instrument
        return instrument

    def feed_raw(self, raw: bytes) -> None:
        """Decode one binary depth frame and dispatch to handlers."""
        from tradex_brokers.dhan.depth_parser import parse_depth_frame

        packets = parse_depth_frame(
            raw,
            total_slots=self._total_slots,
            header_carries_security_id=self._header_carries_security_id,
        )
        if not packets:
            return
        by_security: dict[int, dict[str, list[Any]]] = {}
        for pkt in packets:
            sec_id = pkt["security_id"]
            by_security.setdefault(sec_id, {"bids": [], "asks": []})
            target = by_security[sec_id]
            if pkt["side"] == "bids":
                target["bids"].extend(pkt["levels"])
            else:
                target["asks"].extend(pkt["levels"])
        for sec_id, sides in by_security.items():
            instrument = self._cached_instrument(str(sec_id))
            if instrument is None:
                continue
            depth = build_depth(
                instrument,
                bids_raw=[{"price": p.value, "quantity": q.value} for p, q in sides["bids"]],
                asks_raw=[{"price": p.value, "quantity": q.value} for p, q in sides["asks"]],
            )
            for handler in tuple(self._depth_handlers.values()):
                try:
                    handler(depth)
                except Exception:  # noqa: BLE001
                    log.warning("stream_handler_failed", exc_info=True)


__all__ = [
    "DHAN_DEPTH_20_WS_URL",
    "DHAN_MARKET_DATA_WS_URL",
    "DHAN_ORDER_UPDATE_WS_URL",
    "DhanDepthStreamBackend",
    "DhanMarketDataStreamBackend",
    "DhanOrderStreamBackend",
    "default_ws_factory",
]
