"""Upstox broker adapter.

Implements the ``BrokerAdapter`` protocol using the
composed :class:`UpstoxApiClient` for HTTP calls and WebSocket streams.

Without a bound transport the adapter is capability-loud: market-data /
order / portfolio calls raise ``BrokerUnavailableError`` while
``capabilities``, ``load_instruments`` and ``search`` stay usable.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from typing import Any, cast

from tradex_domain.capabilities import require_capability
from tradex_domain.enums import OrderSide, ProductType, Timeframe
from tradex_domain.errors import (
    BrokerUnavailableError,
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    ConnectionTimeoutError,
    RateLimitError,
)
from tradex_domain.instruments import Instrument
from tradex_domain.market import OHLC, HistoricalSeries
from tradex_domain.options import OptionChain
from tradex_domain.protocols import DepthStreamPort
from tradex_domain.universe import CASH_SERIES
from tradex_domain.value_objects import InstrumentId, Price
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.common.base import BaseBroker
from tradex_brokers.common.endpoints import (
    UPSTOX_HFT_BASE_URL,
    UPSTOX_REST_BASE_URL,
    UPSTOX_V3_BASE_URL,
)
from tradex_brokers.common.instruments import canonical_size_str
from tradex_brokers.common.mixins import SharedAdminMixin, SharedPortfolioMixin
from tradex_brokers.common.provider_common import option_chain_from_master, provider_key
from tradex_brokers.common.token_lifecycle import TokenLifecyclePort
from tradex_brokers.upstox.capabilities import upstox_capabilities
from tradex_brokers.upstox.client import UpstoxApiClient

log = logging.getLogger(__name__)

_UPSTOX_EQUITY_UNIVERSE = ("RELIANCE", "TCS", "INFY", "HDFCBANK")
_UPSTOX_INDEX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
}


class UpstoxBroker(BaseBroker, SharedPortfolioMixin, SharedAdminMixin):
    """Upstox broker adapter — implements BrokerAdapter.

    Uses :class:`UpstoxApiClient` for HTTP calls and WebSocket streams.
    Without a bound transport, trading calls raise ``BrokerUnavailableError``.
    Common lifecycle, gating, and pass-throughs are provided by
    :class:`BaseBroker`; only Upstox-specific behavior lives here. The REF-8
    shared mixins sit behind the ``BaseBroker`` pass-throughs: the wall wins
    for ``get_portfolio`` (delegating to the transport composite) and the
    mixins supply ``invalidate_read_cache``.
    """

    _fallback_equities = _UPSTOX_EQUITY_UNIVERSE
    _fallback_index_keys = _UPSTOX_INDEX_KEYS

    def __init__(
        self,
        transport: UpstoxApiClient | None = None,
        registry: InstrumentRegistry | None = None,
        allow_order_operations: bool = True,
        instrument_loader: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
    ) -> None:
        super().__init__(
            capabilities=upstox_capabilities(),
            transport=transport,
            registry=registry,
            allow_order_operations=allow_order_operations,
            instrument_loader=instrument_loader,
        )
        self.rate_limiter = (
            getattr(self._transport, "rate_limiter", None)
            if self._transport is not None
            else None
        )

    @classmethod
    def from_fetch(
        cls,
        *,
        fetch: Callable[..., Any],
        registry: InstrumentRegistry | None = None,
        access_token: str = "",
        token_manager: TokenLifecyclePort | None = None,
        base_url: str = UPSTOX_REST_BASE_URL,
        base_hft: str = UPSTOX_HFT_BASE_URL,
        base_v3: str = UPSTOX_V3_BASE_URL,
        allow_order_operations: bool = True,
        instrument_loader: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
        **http_options: Any,
    ) -> UpstoxBroker:
        """Build an Upstox adapter over an injected resilient HTTP fetch."""
        resolved_registry = registry or InstrumentRegistry()
        client = UpstoxApiClient.from_fetch(
            fetch=fetch,
            registry=resolved_registry,
            access_token=access_token,
            token_manager=token_manager,
            base_url=base_url,
            base_hft=base_hft,
            base_v3=base_v3,
            **http_options,
        )
        broker = cls(
            transport=client,
            registry=resolved_registry,
            allow_order_operations=allow_order_operations,
            instrument_loader=instrument_loader,
        )
        broker.set_token_manager(token_manager)
        return broker

    # ------------------------------------------------------------------
    # portfolio (Upstox-specific)
    # ------------------------------------------------------------------

    def convert_position(
        self,
        instrument: Instrument,
        *,
        from_product: ProductType,
        to_product: ProductType,
        quantity: int,
    ) -> dict[str, object]:
        self._require_mutation()
        return self._require().convert_position(
            instrument,
            from_product=from_product,
            to_product=to_product,
            quantity=quantity,
        )

    # ------------------------------------------------------------------
    # market data (Upstox-specific: option chains)
    # ------------------------------------------------------------------

    def get_option_chain(
        self,
        underlying: Instrument,
        expiry: date | str | None = None,
        *,
        allow_master_fallback: bool = True,
    ) -> OptionChain:
        require_capability(self.capabilities, "supports_option_chain")
        from_master = option_chain_from_master(self._loaded_instruments, underlying, expiry)
        # MCX and other non-NSE/BSE/NFO/BFO/IDX exchanges have no Upstox REST
        # chain endpoint — the loaded instrument master is the source of truth.
        # NSE/BSE equities, NFO/BFO derivatives, and IDX indices use the live
        # REST chain (OI/volume/greeks); the master is the fallback.
        exchange = underlying.exchange.value
        if exchange not in ("NSE", "BSE", "NFO", "BFO", "IDX") and from_master.expiries():
            return from_master
        if self._transport is None or not self._connected:
            if allow_master_fallback and from_master.expiries():
                return from_master
            raise BrokerUnavailableError("upstox broker not connected")
        if expiry is None:
            if allow_master_fallback and from_master.expiries():
                return from_master
            raise CapabilityNotSupportedError(
                "Upstox option-chain requests require an explicit expiry"
            )
        try:
            return self._require().get_option_chain(underlying, expiry)
        except (
            BrokerUnavailableError,
            ConnectionTimeoutError,
            RateLimitError,
            BudgetExhaustedError,
        ) as exc:  # transport only — never mask auth failures (Dhan parity)
            if allow_master_fallback and from_master.expiries():
                log.warning(
                    "upstox REST option chain failed (%s); serving master chain", exc
                )
                return from_master
            raise

    # ------------------------------------------------------------------
    # expired instruments (Upstox Plus tier)
    # ------------------------------------------------------------------

    def expired_contracts(
        self,
        underlying: Instrument,
        expiry: date,
        kind: str = "option",
    ) -> list[dict]:
        """Expired option/future contracts for an underlying + expiry."""
        key = provider_key(self._registry, underlying.instrument_id)
        expiry_text = expiry.isoformat() if isinstance(expiry, date) else str(expiry)
        if kind == "future":
            return self._require().expired_future_contracts(key, expiry_text)
        return self._require().expired_option_contracts(key, expiry_text)

    def expired_candles(
        self,
        expired_instrument_key: str,
        interval: str,
        from_date: date,
        to_date: date,
    ) -> list:
        """OHLC candles for an expired contract key."""
        return self._require().expired_candles(
            expired_instrument_key,
            interval,
            to_date.isoformat(),
            from_date.isoformat(),
        )

    # ------------------------------------------------------------------
    # instruments
    # ------------------------------------------------------------------

    #: Cash-segment series codes for the exchange's *equity* series. Every other
    #: series in the same segment (D1/W1/N1/N2… debentures, warrants, bonds) can
    #: carry an equity's trading symbol — ``CHOLAFIN`` is both the equity
    #: ``NSE_EQ|INE121A01024`` (series ``EQ``) and the debenture
    #: ``NSE_EQ|INE121A08PJ0`` (series ``D1``) — and must never own its key.
    _CASH_EQUITY_SERIES = CASH_SERIES

    def _row_claim_priority(self, row: Mapping[str, Any]) -> int:
        """Cash-equity rows outrank the other securities sharing their symbol.

        Without this, an equity's provider key goes to whichever of the rows
        the master happens to list last. A request resolved to a debenture that
        does not trade returns an empty series, which is indistinguishable
        downstream from a broker that has no history for the symbol.
        """
        series = str(row.get("instrument_type") or "").strip().upper()
        return 1 if series in self._CASH_EQUITY_SERIES else 0

    def _extra_row_meta(self, row: Mapping[str, Any], meta: dict[str, object]) -> None:
        """Upstox contract metadata (position sizing + ISIN from instrument key)."""
        lot_size = row.get("lot_size")
        if lot_size not in (None, ""):
            meta["lot_size"] = canonical_size_str(lot_size)
        series = str(row.get("instrument_type") or "").strip().upper()
        if series:
            meta["series"] = series
            meta["instrument_type"] = series
        key = str(row.get("key") or "")
        if "|" in key:
            isin = key.split("|", 1)[1].strip().upper()
            if isin.startswith("IN"):
                meta["isin"] = isin

    def subscribe_quotes(self, instruments: object, handler: object) -> object:
        """Subscribe to quote stream via WebSocket backend.

        A missing backend raises, like ``market_stream_backend()``: returning
        ``None`` made the caller believe it had subscribed (the feed and the
        gateway both read ``None`` as "no subscription" and retried forever).
        """
        if self._ws_backend is None:
            raise BrokerUnavailableError("upstox stream backend not bound")
        return self._ws_backend.subscribe_quotes(instruments, handler)

    def subscribe_depth(self, instruments: object, handler: object) -> object:
        """Subscribe to 5-level depth via the market-data stream backend."""
        if self._ws_backend is not None:
            # Upstox serves depth on the market-data stream itself, so the same
            # object is both the MarketStreamPort and the DepthStreamPort. The
            # static type of _ws_backend (MarketStreamPort) does not declare
            # subscribe_depth, because the Dhan market backend genuinely has no
            # depth endpoint. The runtime value satisfies DepthStreamPort, so
            # the cast is honest here; the cleaner fix (a provider-specific
            # depth port, or splitting the market/depth seam) is tracked in
            # docs/specs/remediation-and-hardening.md.
            depth = cast(DepthStreamPort, self._ws_backend)
            return depth.subscribe_depth(instruments, handler)
        raise BrokerUnavailableError("upstox stream backend not bound")

    def subscribe_depth_30(self, instruments: object, handler: object) -> object:
        """Subscribe to 30-level depth via the market-data stream backend."""
        if self._ws_backend is not None:
            # 30-level depth is a provider-specific capability: Upstox's market
            # backend offers it, Dhan's does not (it has a dedicated 5-level
            # depth socket), so it is not on the shared DepthStreamPort. The
            # runtime object here is always the Upstox market backend, which has
            # the method. A provider-specific depth port is the clean fix and is
            # tracked in docs/specs/remediation-and-hardening.md.
            depth = cast(Any, self._ws_backend)
            return depth.subscribe_depth_30(instruments, handler)
        # Raise, never ``None``: the gateway reads ``None`` as "no subscription"
        # and retries forever, as it did for the quote and 5-level paths.
        raise BrokerUnavailableError("upstox stream backend not bound")

    def unsubscribe(self, subscription: object) -> None:
        """Unsubscribe from a stream."""
        if self._ws_backend is not None:
            self._ws_backend.unsubscribe(subscription)

    def unsubscribe_instruments(
        self, instruments: object, subscription: object | None = None
    ) -> None:
        """Drop *instruments* from the live wire set of any stream backend."""
        if self._ws_backend is None:
            return
        drop = getattr(self._ws_backend, "unsubscribe_instruments", None)
        if callable(drop):
            if subscription is None:
                drop(instruments)
            else:
                drop(instruments, subscription=subscription)

    @property
    def registry(self) -> InstrumentRegistry:
        return self._registry

    # -- auxiliary account surface ---------------------------------------

    def margin(
        self,
        instrument: Instrument,
        *,
        side: OrderSide,
        quantity: int,
        product_type: ProductType = ProductType.INTRADAY,
        price: Price | None = None,
    ) -> dict[str, object]:
        return self._require().margin(
            instrument,
            side=side,
            quantity=quantity,
            product_type=product_type,
            price=price,
        )

    def get_trade_book(self) -> list[dict[str, object]]:
        return list(self._require().get_trade_book())

    def get_news(
        self,
        category: str = "instrument_keys",
        instrument_keys: list[str] | None = None,
        page_number: int | None = None,
        page_size: int | None = None,
        instruments: Iterable[Instrument] | None = None,
    ) -> list[dict[str, object]]:
        """News items; ``instruments`` are mapped to provider keys, and each
        item gains ``instrument_id`` (canonical) when its key is registered."""
        require_capability(self.capabilities, "supports_news")
        if instruments is not None:
            instrument_keys = [
                provider_key(self._registry, i.instrument_id) for i in instruments
            ]
        rows = self._require().get_news(
            category,
            instrument_keys=instrument_keys,
            page_number=page_number,
            page_size=page_size,
        )
        out = []
        for row in rows:
            item = dict(row)
            iid = self._registry.resolve(str(item.get("instrument_key", "")))
            if iid is not None:
                item["instrument_id"] = iid
            elif instrument_keys:
                # An unmapped key means the response keys differ from the request's.
                log.warning("news key %r not in registry", item.get("instrument_key"))
            out.append(item)
        return out

    def get_ohlc(
        self, instruments: Iterable[Instrument], interval: str = "1d"
    ) -> dict[InstrumentId, OHLC]:
        return self._require().get_ohlc(list(instruments), interval=interval)

    def intraday_candles(
        self, instrument: Instrument, timeframe: Timeframe | str
    ) -> HistoricalSeries:
        return self._require().intraday_candles(instrument, timeframe)

    # -- streaming -------------------------------------------------------

    def _create_order_backend(self, *, ws_factory: Any | None = None) -> Any:
        return self._transport.portfolio_stream_backend(ws_factory=ws_factory)

    def stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Order/position stream backend (cached; shared across subscribers)."""
        if self._transport is None:
            raise BrokerUnavailableError("upstox transport not bound")
        if self._order_backend is None:
            with self._stream_lock:
                if self._order_backend is None:  # double-checked lazy init
                    self._order_backend = self._create_order_backend(ws_factory=ws_factory)
        return self._order_backend

    def market_stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Market-data stream backend."""
        if self._transport is None:
            raise BrokerUnavailableError("upstox transport not bound")
        return self._transport.market_stream_backend(ws_factory=ws_factory)

    def depth_stream_backend(
        self, *, total_slots: int = 20, ws_factory: Any | None = None
    ) -> Any:
        """Depth stream backend (delegates to market-data stream).

        Upstox serves depth on the market-data stream itself; the effective
        level count is fixed at subscribe time (``subscribe_depth_30`` /
        ``subscribe_depth``), so ``total_slots`` is accepted for protocol
        parity but not applied here.
        """
        if self._transport is None:
            raise BrokerUnavailableError("upstox transport not bound")
        return self._transport.market_stream_backend(ws_factory=ws_factory)


__all__ = ["UpstoxBroker"]
