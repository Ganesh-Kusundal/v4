"""Dhan broker adapter.

Implements the ``BrokerAdapter`` protocol using the
composed :class:`DhanApiClient` for HTTP calls and WebSocket streams.

Without a bound transport the adapter is capability-loud: market-data /
order / portfolio calls raise ``BrokerUnavailableError`` while
``capabilities``, ``load_instruments`` and ``search`` stay usable.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from typing import Any

from tradex_domain.capabilities import require_capability
from tradex_domain.enums import OrderSide, OrderType, ProductType
from tradex_domain.errors import (
    BrokerUnavailableError,
    BudgetExhaustedError,
    ConnectionTimeoutError,
    RateLimitError,
)
from tradex_domain.execution import Order
from tradex_domain.instruments import Future, Instrument
from tradex_domain.options import OptionChain
from tradex_domain.universe import CASH_SERIES
from tradex_domain.value_objects import InstrumentId, Price
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.common.base import BaseBroker
from tradex_brokers.common.endpoints import DHAN_REST_BASE_URL
from tradex_brokers.common.instruments import canonical_size_str
from tradex_brokers.common.mixins import SharedAdminMixin, SharedPortfolioMixin
from tradex_brokers.common.provider_common import (
    future_chain_from_master,
    option_chain_from_master,
)
from tradex_brokers.common.token_lifecycle import TokenLifecyclePort
from tradex_brokers.dhan.capabilities import dhan_capabilities
from tradex_brokers.dhan.client import DhanApiClient

log = logging.getLogger(__name__)
_DHAN_EQUITY_UNIVERSE = ("RELIANCE", "TCS", "INFY", "HDFCBANK")
_DHAN_INDEX_KEYS = {"NIFTY": "26000", "BANKNIFTY": "26009", "FINNIFTY": "26037"}


class DhanBroker(BaseBroker, SharedPortfolioMixin, SharedAdminMixin):
    """Dhan broker adapter — implements BrokerAdapter.

    Uses :class:`DhanApiClient` for HTTP calls and WebSocket streams.
    Without a bound transport, trading calls raise ``BrokerUnavailableError``.
    Common lifecycle, gating, and pass-throughs are provided by
    :class:`BaseBroker`; only Dhan-specific behavior lives here. The REF-8
    shared mixins sit behind the ``BaseBroker`` pass-throughs: the wall wins
    for ``get_portfolio`` (delegating to the transport composite) and the
    mixins supply ``invalidate_read_cache``.
    """

    _fallback_equities = _DHAN_EQUITY_UNIVERSE
    _fallback_index_keys = _DHAN_INDEX_KEYS

    def __init__(
        self,
        transport: DhanApiClient | None = None,
        registry: InstrumentRegistry | None = None,
        allow_order_operations: bool = True,
        instrument_loader: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
    ) -> None:
        super().__init__(
            capabilities=dhan_capabilities(),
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
        client_id: str = "",
        access_token: str | None = None,
        token_manager: TokenLifecyclePort | None = None,
        base_url: str = DHAN_REST_BASE_URL,
        allow_order_operations: bool = True,
        instrument_loader: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
        **http_options: Any,
    ) -> DhanBroker:
        """Build a Dhan adapter over an injected resilient HTTP fetch."""
        resolved_registry = registry or InstrumentRegistry()
        client = DhanApiClient.from_fetch(
            fetch=fetch,
            registry=resolved_registry,
            client_id=client_id,
            access_token=access_token,
            token_manager=token_manager,
            base_url=base_url,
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
    # orders (Dhan-specific: order_list)
    # ------------------------------------------------------------------

    def get_order_list(
        self,
        *,
        status: str = "ALL",
        from_date: str | None = None,
        to_date: str | None = None,
        sector: str | None = None,
    ) -> list[Order]:
        return list(
            self._require().get_order_list(
                status=status, from_date=from_date, to_date=to_date, sector=sector
            )
        )

    # ------------------------------------------------------------------
    # portfolio (Dhan-specific)
    # ------------------------------------------------------------------

    def convert_position(
        self,
        instrument: Instrument,
        *,
        from_product: ProductType,
        to_product: ProductType,
        quantity: int,
        position_type: str = "LONG",
    ) -> dict[str, object]:
        self._require_mutation()
        return self._require().convert_position(
            instrument,
            from_product=from_product,
            to_product=to_product,
            quantity=quantity,
            position_type=position_type,
        )

    def mass_status(self) -> dict[str, object]:
        return self._require().mass_status()

    # ------------------------------------------------------------------
    # market data (Dhan-specific: option chains)
    # ------------------------------------------------------------------

    def get_option_chain(
        self,
        underlying: Instrument,
        expiry: date | str | None = None,
        *,
        allow_master_fallback: bool = True,
    ) -> OptionChain:
        require_capability(self.capabilities, "supports_option_chain")
        if self._transport is None or not self._connected:
            if allow_master_fallback:
                from_master = option_chain_from_master(
                    self._loaded_instruments, underlying, expiry
                )
                if from_master.expiries():
                    return from_master
            raise BrokerUnavailableError("dhan broker not connected")
        # Dhan serves option chains over REST for NFO/BFO/IDX and for the
        # commodity/currency segments (MCX, NSE_COMM, CDS, BCD) — the API takes
        # the exchange segment (``UnderlyingSeg``) plus a scrip id. Commodity
        # underlyings have no root instrument in the master, so the near-month
        # futures contract is the ``UnderlyingScrip`` (Tradehull parity) unless
        # the caller already passed a specific contract. The master-derived
        # chain is only the REST-failure fallback.
        rest_underlying = underlying
        if underlying.exchange.value in ("MCX", "NSE_COMM") and not isinstance(
            underlying, Future
        ):
            futures = future_chain_from_master(self._loaded_instruments, underlying)
            if futures:
                rest_underlying = futures[0]
        try:
            chain = self._require().get_option_chain(rest_underlying, expiry)
        except (
            BrokerUnavailableError,
            ConnectionTimeoutError,
            RateLimitError,
            BudgetExhaustedError,
        ) as exc:  # transport/local refusal only — never mask auth/validation failures
            # REST chain unavailable (e.g. unsupported expiry) — serve the
            # master-derived chain when the master carries the strikes.
            if allow_master_fallback:
                from_master = option_chain_from_master(
                    self._loaded_instruments, underlying, expiry
                )
                if from_master.expiries():
                    log.warning(
                        "dhan REST option chain failed (%s); serving master chain", exc
                    )
                    return from_master
            raise
        # expiries() lists Expiry rows even when every strike failed to pair —
        # "empty" means no OptionPairs, not no Expiry objects.
        if not any(e.pairs for e in chain.expiries()) and allow_master_fallback:
            master_expiry = (
                None
                if isinstance(underlying, Future)
                and expiry == underlying.instrument_id.expiry
                else expiry
            )
            from_master = option_chain_from_master(
                self._loaded_instruments, underlying, master_expiry
            )
            if from_master.expiries():
                log.warning(
                    "dhan REST option chain empty for %s; serving master chain",
                    underlying.instrument_id,
                )
                return from_master
        return chain

    # ------------------------------------------------------------------
    # instruments
    # ------------------------------------------------------------------

    #: Cash-segment series codes for the exchange's *equity* series. Other series
    #: in the same segment (D1/W1/N1/N2… debentures, warrants, bonds) can carry
    #: an equity's trading symbol — the master lists ``CHOLAFIN`` as both the
    #: equity (series ``EQ``, security id 685) and a debenture (series ``D1``,
    #: security id 19257) — and must never own its key. Dhan's own row order puts
    #: the equity last today, so it wins by luck; that luck is not guaranteed.
    _CASH_EQUITY_SERIES = CASH_SERIES

    def _row_claim_priority(self, row: Mapping[str, Any]) -> int:
        """Cash-equity rows outrank the other securities sharing their symbol."""
        series = str(row.get("series") or "").strip().upper()
        return 1 if series in self._CASH_EQUITY_SERIES else 0

    def _extra_row_meta(self, row: Mapping[str, Any], meta: dict[str, object]) -> None:
        """Dhan contract metadata (position sizing / tick maths / slippage)."""
        for name in ("lot_size", "tick_size"):
            value = row.get(name)
            if value not in (None, ""):
                meta[name] = canonical_size_str(value)
        series = str(row.get("series") or "").strip().upper()
        if series:
            meta["series"] = series
        isin = str(row.get("isin") or "").strip().upper()
        if isin:
            meta["isin"] = isin

    def _extra_row_aliases(
        self,
        fresh: InstrumentRegistry,
        row: Mapping[str, Any],
        iid: InstrumentId,
        key: str,
    ) -> None:
        """Bare security-id alias: Dhan WebSocket frames (market feed and
        depth) and REST responses identify instruments by the numeric id
        alone, while master rows register ``{exchange}:{id}`` keys.
        """
        security_id = str(row.get("security_id", "") or "").strip()
        if security_id and security_id != key:
            fresh.add_alias(security_id, iid)

    def subscribe_quotes(self, instruments: object, handler: object) -> object:
        """Subscribe to quote stream via WebSocket backend.

        A missing backend raises, like ``market_stream_backend()``: returning
        ``None`` made the caller believe it had subscribed (the feed and the
        gateway both read ``None`` as "no subscription" and retried forever).
        """
        if self._ws_backend is None:
            raise BrokerUnavailableError("dhan stream backend not bound")
        return self._ws_backend.subscribe_quotes(instruments, handler)

    def _create_depth_backend(self) -> Any:
        return self.depth_stream_backend()

    def subscribe_depth(self, instruments: object, handler: object) -> object:
        """Subscribe to depth stream via the dedicated depth-20 WebSocket backend.

        The market-data backend (``_ws_backend``) has no depth endpoint; the
        first call lazily creates ``DhanDepthStreamBackend`` (RequestCode 23
        socket) and reuses it for subsequent subscriptions.
        """
        if self._depth_backend is None:
            if self._transport is None:
                raise BrokerUnavailableError("dhan depth backend not bound")
            with self._stream_lock:
                if self._depth_backend is None:  # double-checked lazy init
                    self._depth_backend = self._create_depth_backend()
        return self._depth_backend.subscribe_depth(instruments, handler)

    def unsubscribe(self, subscription: object) -> None:
        """Unsubscribe from a stream."""
        if self._ws_backend is not None:
            self._ws_backend.unsubscribe(subscription)
        if self._depth_backend is not None:
            self._depth_backend.unsubscribe(subscription)

    def unsubscribe_instruments(
        self, instruments: object, subscription: object | None = None
    ) -> None:
        """Drop *instruments* from the live wire set of any stream backend.

        A named *subscription* is known to one backend only; the other treats
        it as a stranger and releases nothing.
        """
        for backend in (self._ws_backend, self._depth_backend):
            if backend is None:
                continue
            drop = getattr(backend, "unsubscribe_instruments", None)
            if callable(drop):
                if subscription is None:
                    drop(instruments)
                else:
                    drop(instruments, subscription=subscription)

    @property
    def registry(self) -> InstrumentRegistry:
        return self._registry

    # ------------------------------------------------------------------
    # Dhan-specific super / forever / eDIS lifecycle (capability-gated)
    # ------------------------------------------------------------------

    def generate_tpin(self) -> dict[str, object]:
        """eDIS status incl. TPIN. Dhan has no programmatic TPIN-minting
        endpoint — the TPIN is issued by CDSL out-of-band and surfaces in
        the eDIS status payload, so this fetches that."""
        require_capability(self.capabilities, "supports_edis")
        return self._require().edis_status("")

    def edis_status(self, isin: str) -> dict[str, object]:
        require_capability(self.capabilities, "supports_edis")
        return self._require().edis_status(isin)

    def authorize_edis(
        self, isin: str, quantity: int, exchange: str
    ) -> dict[str, object]:
        self._require_mutation()
        return self._require().authorize_edis(isin, quantity, exchange)

    # -- auxiliary account surface ----------------------------------------

    def margin_calculator(
        self,
        instrument: Instrument,
        *,
        side: OrderSide,
        quantity: int,
        product_type: ProductType = ProductType.INTRADAY,
        price: Price | None = None,
        order_type: OrderType | None = None,
    ) -> dict[str, object]:
        return self._require().margin_calculator(
            instrument,
            side=side,
            quantity=quantity,
            product_type=product_type,
            price=price,
            order_type=order_type,
        )

    def get_trade_history(
        self,
        instrument_id: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
    ) -> list[dict[str, object]]:
        return list(
            self._require().get_trade_history(
                instrument_id=instrument_id, from_date=from_date, to_date=to_date
            )
        )

    def trade_book(self) -> list[dict[str, object]]:
        return list(self._require().trade_book())

    # -- streaming --------------------------------------------------------

    def _create_order_backend(self, *, ws_factory: Any | None = None) -> Any:
        return self._transport.order_stream_backend(ws_factory=ws_factory)

    def stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Order-update stream backend (cached; shared across subscribers)."""
        if self._transport is None:
            raise BrokerUnavailableError("dhan transport not bound")
        if self._order_backend is None:
            with self._stream_lock:
                if self._order_backend is None:  # double-checked lazy init
                    self._order_backend = self._create_order_backend(ws_factory=ws_factory)
        return self._order_backend

    def market_stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Quote tick stream backend."""
        if self._transport is None:
            raise BrokerUnavailableError("dhan transport not bound")
        return self._transport.market_stream_backend(ws_factory=ws_factory)

    def depth_stream_backend(
        self, *, total_slots: int = 20, ws_factory: Any | None = None
    ) -> Any:
        """Depth stream backend."""
        if self._transport is None:
            raise BrokerUnavailableError("dhan transport not bound")
        return self._transport.depth_stream_backend(
            total_slots=total_slots, ws_factory=ws_factory
        )


__all__ = ["DhanBroker"]
