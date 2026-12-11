"""Upstox WebSocket quote and depth streams.

Provider WebSocket transports for portfolio/order streams:

* Upstox portfolio stream: a REST authorize call returns a short-lived
  ``authorized_redirect_uri``; the socket then pushes plain JSON text frames.
* Upstox market-data stream: binary protobuf frames decoded by ws_decoder.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from tradex_domain.errors import (
    CapabilityNotSupportedError,
    SessionStateError,
)
from tradex_domain.execution import Order, Position
from tradex_domain.instruments import Instrument
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import InstrumentId

from tradex_brokers.common.provider_common import instrument_from_id
from tradex_brokers.common.ws_reconnect import AutoReconnectMixin, authorize_ws_url
from tradex_brokers.common.ws_shared import (
    default_ws_factory,
    row_to_quote,
)
from tradex_brokers.common.ws_subscriptions import SubscriptionLedger

log = logging.getLogger(__name__)

WsFactory = Callable[[str], Any]
MapOrder = Callable[[Mapping[str, Any]], Order]
MapPosition = Callable[[Mapping[str, Any]], Position | None]

#: Official Upstox V3 market-data feed authorize endpoint path.
UPSTOX_MARKET_DATA_AUTHORIZE_PATH = "/feed/market-data-feed/authorize"
#: Official Upstox V2 portfolio/order stream authorize endpoint path.
UPSTOX_PORTFOLIO_AUTHORIZE_PATH = "/feed/portfolio-stream-feed/authorize"
#: Subscription modes: 5-level quotes/depth vs 30-level depth. Upstox serves
#: both on the same socket, so mode is part of the subscription key.
_QUOTE_MODE = "full"
_DEPTH_30_MODE = "full_d30"


class UpstoxPortfolioStreamBackend(AutoReconnectMixin):
    """Authorized Upstox portfolio stream: JSON order/position updates.

    Portfolio sockets push every update with no subscribe frame, so
    ``_resubscribe`` is a no-op; reconnection re-authorizes with a fresh
    token and opens a new socket.
    """

    def __init__(
        self,
        *,
        authorize_url: str,
        ws_fetch: Callable[..., tuple[int, Any]],
        token_provider: Callable[[], str],
        map_order: MapOrder,
        map_position: MapPosition | None = None,
        ws_factory: WsFactory | None = None,
        reconnect: bool = True,
    ) -> None:
        self._authorize_url = authorize_url
        self._ws_fetch = ws_fetch
        self._token_provider = token_provider
        self._map_order = map_order
        self._map_position = map_position
        self._ws_factory = ws_factory or default_ws_factory
        self._order_handlers: dict[str, Callable[[Order], None]] = {}
        self._position_handlers: dict[str, Callable[[Position], None]] = {}
        self._ws: Any | None = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._init_reconnect(reconnect=reconnect)

    def subscribe_quotes(self, instruments: object, handler: object) -> object:
        raise CapabilityNotSupportedError(
            "Upstox quote websocket feed lands in a later wave; use polling quotes"
        )

    def subscribe_orders(self, handler: Callable[[Order], None]) -> str:
        subscription_id = f"upstox-order-{id(handler)}"
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Upstox portfolio stream is closed")
            self._order_handlers[subscription_id] = handler
        try:
            self._ensure_ws()
        except Exception:
            with self._state_lock:
                self._order_handlers.pop(subscription_id, None)
            raise
        return subscription_id

    def subscribe_positions(self, handler: Callable[[Position], None]) -> str:
        subscription_id = f"upstox-pos-{id(handler)}"
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Upstox portfolio stream is closed")
            self._position_handlers[subscription_id] = handler
        try:
            self._ensure_ws()
        except Exception:
            with self._state_lock:
                self._position_handlers.pop(subscription_id, None)
            raise
        return subscription_id

    def unsubscribe(self, subscription: str) -> None:
        with self._state_lock:
            self._order_handlers.pop(subscription, None)
            self._position_handlers.pop(subscription, None)

    def _authorize_ws_url(self) -> str:
        return authorize_ws_url(
            fetch=self._ws_fetch,
            url=self._authorize_url,
            token_provider=self._token_provider,
            label="Upstox portfolio stream",
        )

    def _open_socket(self) -> Any:
        """Authorize (fresh token) and open a new portfolio socket (reconnect)."""
        return self._ws_factory(self._authorize_ws_url())

    def _resubscribe(self, ws: Any) -> None:
        """Portfolio sockets push every update; there is nothing to replay."""

    _log_prefix = "upstox_portfolio"

    def feed_raw(self, raw: bytes | str) -> None:
        """Decode one JSON portfolio-stream frame and dispatch to handlers."""
        if isinstance(raw, (bytes, bytearray)):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                return
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        update_type = str(msg.get("type") or msg.get("update_type") or "").lower()
        payload = msg.get("data")
        if not isinstance(payload, dict):
            return
        if "order" in update_type:
            try:
                order = self._map_order(payload)
            except Exception:  # noqa: BLE001
                log.warning("upstox_order_update_unmapped", exc_info=True)
                return
            for handler in tuple(self._order_handlers.values()):
                try:
                    handler(order)
                except Exception:  # noqa: BLE001
                    log.warning("stream_handler_failed", exc_info=True)
        elif "position" in update_type and self._map_position is not None:
            try:
                position = self._map_position(payload)
            except Exception:  # noqa: BLE001
                log.warning("upstox_position_update_unmapped", exc_info=True)
                return
            if position is not None:
                for pos_handler in tuple(self._position_handlers.values()):
                    try:
                        pos_handler(position)
                    except Exception:  # noqa: BLE001
                        log.warning("stream_handler_failed", exc_info=True)


class UpstoxMarketDataStreamBackend(AutoReconnectMixin):
    """Authorized Upstox V3 market-data stream: binary protobuf frames."""

    def __init__(
        self,
        *,
        authorize_url: str,
        ws_fetch: Callable[..., tuple[int, Any]],
        token_provider: Callable[[], str],
        registry: Any,
        ws_factory: WsFactory | None = None,
        reconnect: bool = True,
    ) -> None:
        self._authorize_url = authorize_url
        self._ws_fetch = ws_fetch
        self._token_provider = token_provider
        self._registry = registry
        self._ws_factory = ws_factory or default_ws_factory
        self._quote_handlers: dict[str, Callable[[Quote], None]] = {}
        self._depth_handlers: dict[str, Callable[[Depth], None]] = {}
        self._ws: Any | None = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        #: One owner for per-(instrument, mode) refcounts, per-subscription
        #: sets and the live key set, so a partial unsubscribe cannot leave the
        #: key on the wire with no refcount holding it.
        self._subscriptions = SubscriptionLedger(
            provider_key=self._registry.provider_key
        )
        self._instrument_cache: dict[str, Instrument] = {}
        self._init_reconnect(reconnect=reconnect)

    @property
    def _subscribed_instruments(self) -> list[Instrument]:
        """The live wire set, replayed on reconnect."""
        return self._subscriptions.wire()

    @property
    def _subscribed_keys(self) -> dict[str, list[str]]:
        """Provider keys held per mode (what a reconnect replays)."""
        return {
            mode: self._subscriptions.mode_keys(mode)
            for mode in self._subscriptions.modes()
        }

    @property
    def _instrument_refs(self) -> dict[tuple[InstrumentId, str], int]:
        return self._subscriptions.refs()

    def subscribe_quotes(
        self, instruments: Sequence[Instrument], handler: Callable[[Quote], None]
    ) -> str:
        return self._subscribe_mode(
            f"upstox-quote-{id(handler)}",
            instruments,
            handler,
            mode=_QUOTE_MODE,
            depth=False,
        )

    def subscribe_depth(
        self, instruments: Sequence[Instrument], handler: Callable[[Depth], None]
    ) -> str:
        return self._subscribe_mode(
            f"upstox-depth-{id(handler)}",
            instruments,
            handler,
            mode=_QUOTE_MODE,
            depth=True,
        )

    def subscribe_depth_30(
        self, instruments: Sequence[Instrument], handler: Callable[[Depth], None]
    ) -> str:
        """Subscribe to 30-level market depth via ``full_d30`` mode."""
        return self._subscribe_mode(
            f"upstox-depth30-{id(handler)}",
            instruments,
            handler,
            mode=_DEPTH_30_MODE,
            depth=True,
        )

    def _subscribe_mode(
        self,
        subscription_id: str,
        instruments: Sequence[Instrument],
        handler: Any,
        *,
        mode: str,
        depth: bool,
    ) -> str:
        """Register a handler + refcounts, open if needed, send the delta."""
        with self._state_lock:
            if self._closing:
                raise SessionStateError("Upstox market-data stream is closed")
            handlers = self._depth_handlers if depth else self._quote_handlers
            fresh_handler = subscription_id not in handlers
            handlers[subscription_id] = handler
            added = [
                inst
                for inst in instruments
                if not self._subscriptions.holds(subscription_id, inst)
            ]
            new_instruments = self._subscriptions.register(
                subscription_id, instruments, mode=mode
            )
        try:
            # A fresh open already replayed every live mode, new instruments
            # included — sending the delta on top of it subscribes twice.
            opened = self._ensure_ws()
            if new_instruments and not opened:
                self._send_subscribes(new_instruments, mode=mode)
        except Exception:
            # The id is per *handler* and callers reuse one handler for
            # incremental adds — undo only what this call added, never the
            # subscription it extends.
            with self._state_lock:
                released = self._subscriptions.release(
                    added, subscription_id=subscription_id
                )
                if fresh_handler:
                    handlers.pop(subscription_id, None)
            try:
                self._send_unsub_frames(released)
            except Exception:  # noqa: BLE001 — the socket is what just failed
                log.warning("upstox rollback unsub failed", exc_info=True)
            raise
        return subscription_id

    def unsubscribe(self, subscription: str) -> None:
        with self._state_lock:
            self._quote_handlers.pop(subscription, None)
            self._depth_handlers.pop(subscription, None)
            released = self._subscriptions.release_subscription(subscription)
        self._send_unsub_frames(released)

    def unsubscribe_instruments(
        self, instruments: Sequence[Instrument], subscription: str | None = None
    ) -> None:
        """Drop *instruments* from the live wire set (partial unsubscribe)."""
        with self._state_lock:
            released = self._subscriptions.release(
                instruments, subscription_id=subscription
            )
        self._send_unsub_frames(released)

    def _send_unsub_frames(self, released: dict[str, list[InstrumentId]]) -> None:
        """Send per-mode ``unsub`` frames for released keys (socket live only)."""
        if not released:
            return
        ws = self._ws
        if ws is None or not hasattr(ws, "send"):
            return  # keys already pruned; a reconnect replays the live set
        for mode, ids in released.items():
            keys = [
                str(key)
                for key in (self._registry.provider_key(iid) for iid in ids)
                if key is not None
            ]
            if not keys:
                continue
            ws.send(
                json.dumps(
                    {
                        "guid": "tx",
                        "method": "unsub",
                        "data": {"mode": mode, "instrumentKeys": keys},
                    }
                ).encode("utf-8")
            )

    def _authorize_ws_url(self) -> str:
        return authorize_ws_url(
            fetch=self._ws_fetch,
            url=self._authorize_url,
            token_provider=self._token_provider,
            label="Upstox market-data stream",
        )

    def _open_socket(self) -> Any:
        """Authorize and open a new market socket (used on reconnect)."""
        return self._ws_factory(self._authorize_ws_url())

    def _resubscribe(self, ws: Any) -> None:
        """Replay every live mode's keys on a fresh socket.

        The ledger holds the keys whether or not a socket is up, so instruments
        subscribed during the reconnect window are replayed here too.
        """
        if not hasattr(ws, "send"):
            return
        # Snapshot under the state lock — subscribe/unsubscribe threads mutate
        # the key sets concurrently with the reconnect worker.
        with self._state_lock:
            snapshot = {
                mode: keys
                for mode in self._subscriptions.modes()
                if (keys := self._subscriptions.mode_keys(mode))
            }
        for mode, keys in snapshot.items():
            ws.send(
                json.dumps(
                    {
                        "guid": "tx",
                        "method": "sub",
                        "data": {"mode": mode, "instrumentKeys": keys},
                    }
                ).encode("utf-8")
            )

    def _send_subscribes(
        self, instruments: Sequence[Instrument], mode: str = _QUOTE_MODE
    ) -> None:
        """Send a ``sub`` frame for *instruments* in *mode* (already recorded)."""
        new_keys = [
            str(key)
            for key in (
                self._registry.provider_key(inst.instrument_id) for inst in instruments
            )
            if key is not None
        ]
        if not new_keys:
            return
        ws = self._ws
        if ws is None or not hasattr(ws, "send"):
            return  # recorded in the ledger; replayed by _resubscribe
        ws.send(
            json.dumps(
                {
                    "guid": "tx",
                    "method": "sub",
                    "data": {"mode": mode, "instrumentKeys": new_keys},
                }
            ).encode("utf-8")
        )

    _log_prefix = "upstox_market"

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
        """Decode one binary protobuf frame and dispatch Quote/Depth callbacks."""
        from tradex_brokers.upstox.ws_decoder import parse_feed_response

        rows = parse_feed_response(raw)
        for key, row in rows.items():
            instrument = self._cached_instrument(key)
            if instrument is None:
                continue
            quote = row_to_quote(instrument, row, provider="upstox")
            for handler in tuple(self._quote_handlers.values()):
                try:
                    handler(quote)
                except Exception:  # noqa: BLE001
                    log.warning("stream_handler_failed", exc_info=True)
            if quote.depth is not None:
                for depth_handler in tuple(self._depth_handlers.values()):
                    try:
                        depth_handler(quote.depth)
                    except Exception:  # noqa: BLE001
                        log.warning("stream_handler_failed", exc_info=True)


__all__ = [
    "UPSTOX_MARKET_DATA_AUTHORIZE_PATH",
    "UPSTOX_PORTFOLIO_AUTHORIZE_PATH",
    "UpstoxMarketDataStreamBackend",
    "UpstoxPortfolioStreamBackend",
    "default_ws_factory",
]
