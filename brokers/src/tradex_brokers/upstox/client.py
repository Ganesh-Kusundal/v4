"""Upstox REST API client for the v4 broker adapter.

Owns Upstox endpoint paths and native field mapping.  Authentication, retry,
rate limiting, circuit breaking, and caching are delegated to the composed
:class:`ProviderHttpClient` (transport + resilience pipeline).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from tradex_domain.enums import (
    OrderSide,
    OrderStatus,
    OrderType,
    ProductType,
    TimeInForce,
)
from tradex_domain.errors import SDKError
from tradex_domain.execution import Account, Order, OrderRequest, Position
from tradex_domain.instruments import Instrument
from tradex_domain.market import OHLC, Quote
from tradex_domain.value_objects import (
    Money,
    OrderId,
    Price,
    Quantity,
)
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.common.client_shared import (
    build_provider_client,
    correlation_id,
)
from tradex_brokers.common.endpoints import (
    UPSTOX_HFT_BASE_URL,
    UPSTOX_REST_BASE_URL,
    UPSTOX_V3_BASE_URL,
)
from tradex_brokers.common.order_status import map_order_status
from tradex_brokers.common.provider_client import ProviderHttpClient
from tradex_brokers.common.provider_common import (
    _venue_error_text,
    as_decimal,
    as_price,
    first_mapping,
    instrument_from_id,
    parse_timestamp,
    previous_close,
    provider_key,
    unwrap_data,
)
from tradex_brokers.common.streaming import StreamBackendMissing
from tradex_brokers.common.token_lifecycle import TokenLifecyclePort
from tradex_brokers.upstox._admin import AdminMixin
from tradex_brokers.upstox._alerts import AlertsMixin
from tradex_brokers.upstox._marketdata import MarketDataMixin
from tradex_brokers.upstox._orders import OrdersMixin
from tradex_brokers.upstox._portfolio import PortfolioMixin

# Shared value/response helpers — aliases into common/provider_common so the
# facade's private mapping helpers keep the short underscore names (DRY).
_as_price = as_price
_unwrap_data = unwrap_data
_first_mapping = first_mapping


def _trade_time(raw: Any) -> datetime | None:
    """Upstox's ``last_trade_time`` (an epoch in a string), or None when it has none.

    The row's ``timestamp`` is when Upstox answered, not when the stock traded.
    """
    try:
        epoch = float(raw)
        return parse_timestamp(epoch) if epoch > 0 else None
    except (TypeError, ValueError, SDKError):
        return None


class UpstoxApiClient(OrdersMixin, PortfolioMixin, MarketDataMixin, AlertsMixin, AdminMixin):
    """Upstox REST endpoint implementation for the v4 broker adapter."""

    @classmethod
    def from_fetch(
        cls,
        *,
        fetch: Callable[..., Any],
        registry: InstrumentRegistry,
        access_token: str = "",
        token_manager: TokenLifecyclePort | None = None,
        base_url: str = UPSTOX_REST_BASE_URL,
        base_hft: str = UPSTOX_HFT_BASE_URL,
        base_v3: str = UPSTOX_V3_BASE_URL,
        **http_options: Any) -> UpstoxApiClient:
        """Build a client around an injected fetch and optional token manager."""

        def auth_headers(token: str) -> dict[str, str]:
            return {
                "Authorization": f"Bearer {token or ''}",
            }

        http, ws_token_provider = build_provider_client(
            fetch=fetch,
            base_url=base_url,
            auth_headers=auth_headers,
            token_manager=token_manager,
            access_token=access_token,
            provider="upstox",
        )
        return cls(
            http=http,
            registry=registry,
            access_token=access_token,
            base_url=base_url,
            base_hft=base_hft,
            base_v3=base_v3,
            ws_fetch=fetch,
            ws_token_provider=ws_token_provider)

    def __init__(
        self,
        *,
        http: ProviderHttpClient,
        registry: InstrumentRegistry,
        access_token: str = "",
        base_url: str = UPSTOX_REST_BASE_URL,
        base_hft: str = UPSTOX_HFT_BASE_URL,
        base_v3: str = UPSTOX_V3_BASE_URL,
        ws_fetch: Callable[..., tuple[int, Any]] | None = None,
        ws_token_provider: Callable[[], str] | None = None) -> None:
        self._http = http
        self.rate_limiter = self._http.rate_limiter
        self._registry = registry
        self._access_token = access_token
        self._base_url = base_url.rstrip("/")
        self._base_hft = base_hft.rstrip("/")
        self._base_v3 = base_v3.rstrip("/")
        self._ws_fetch = ws_fetch
        self._ws_token_provider = ws_token_provider

    # -- internal helpers ---------------------------------------------------

    def invalidate_read_cache(self) -> None:
        """Drop cached read responses so a verification probe hits the wire."""
        self._http.invalidate_cache()

    def _url(self, path: str, *, host: str = "v2") -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        base = {"v2": self._base_url, "hft": self._base_hft, "v3": self._base_v3}[host]
        return f"{base}{path}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        host: str = "v2",
        cache_read: bool = False,
        **kwargs: Any) -> object:
        url = self._url(path, host=host)
        body = self._http.request(
            method,
            url,
            cache_read=cache_read,
            **kwargs)
        return body

    def _invalidate_after_write(self) -> None:
        self._http.invalidate_cache()

    @staticmethod
    def _native_order_type(request: OrderRequest) -> str:
        if request.order_type is OrderType.STOP_LIMIT:
            return "SL"
        if request.order_type is OrderType.STOP:
            return "SL" if request.price is not None else "SL-M"
        return request.order_type.value

    @staticmethod
    def _native_product_type(product_type: ProductType) -> str:
        product = {
            ProductType.INTRADAY: "I",
            ProductType.DELIVERY: "D",
            ProductType.MTF: "MTF",
            ProductType.COVER_ORDER: "CO",
        }.get(product_type)
        if product is None:
            raise ValueError(
                f"Upstox does not support product type {product_type.value!r}"
            )
        return product

    def _order_payload(self, request: OrderRequest) -> dict[str, object]:
        payload: dict[str, object] = {
            "instrument_token": provider_key(self._registry, request.instrument.instrument_id),
            "transaction_type": request.side.value,
            "quantity": int(request.quantity.value),
            "order_type": self._native_order_type(request),
            "product": self._native_product_type(request.product_type),
            "validity": request.time_in_force.value,
            "disclosed_quantity": int(request.disclosed_quantity),
            "market_protection": int(request.market_protection),
            "tag": str(request.correlation_id.value) if request.correlation_id is not None else "",
        }
        if request.price is not None:
            payload["price"] = float(request.price.value)
        if request.trigger_price is not None:
            payload["trigger_price"] = float(request.trigger_price.value)
        return payload

    @staticmethod
    def _domain_order_type(value: str) -> OrderType:
        native = value.upper()
        if native == "SL":
            return OrderType.STOP_LIMIT
        if native == "SL-M":
            return OrderType.STOP
        return OrderType(native)

    @staticmethod
    def _has_order_identity(row: Mapping[str, Any]) -> bool:
        return bool(row.get("instrument_token") or row.get("tradingsymbol"))

    @staticmethod
    def _response_order_id(body: object, provider: str) -> OrderId:
        row = _first_mapping(_unwrap_data(body))
        raw = row.get("order_id", row.get("orderId"))
        if raw is None:
            ids = row.get("order_ids", row.get("orderIds"))
            raw = ids[0] if isinstance(ids, list) and ids else None
        if raw is None:
            # A rejected mutation answers 200 with the venue's reason and no
            # order id — surface the reason instead of a bare "missing" (S3).
            venue_text = _venue_error_text(body)
            if venue_text:
                raise ValueError(f"{provider} order response missing order id: {venue_text}")
            raise ValueError(f"{provider} order response missing order id")
        return OrderId(value=str(raw))

    def _order_from_row(self, row: Mapping[str, Any], fallback_id: OrderId | None = None) -> Order:
        order_id = str(row.get("order_id", fallback_id.value if fallback_id else ""))
        instrument_id = self._registry.resolve(
            str(row.get("instrument_token", row.get("tradingsymbol", "")))
        )
        if instrument_id is None:
            raise ValueError(f"Upstox order missing mapped instrument token: {row!r}")
        status = map_order_status(str(row.get("status", "open")))
        filled_quantity = Quantity(value=as_decimal(str(row.get("filled_quantity"))))
        # Upstox has no partial-fill status: a partially-filled resting order
        # stays ``open`` with 0 < filled_quantity < quantity. Without this
        # branch partials collapse into the terminal fill — the fill-bridge
        # then reports one lump delta instead of granular partials (Dhan maps
        # its PART_TRADED equivalent natively).
        if status is OrderStatus.ACK and filled_quantity.value > 0:
            status = OrderStatus.PARTIALLY_FILLED
        native_type = str(row.get("order_type", "MARKET")).upper()
        order_type = self._domain_order_type(native_type)
        avg = (
            row.get("average_price")
            or row.get("averagePrice")
            or row.get("avgPrice")
            or row.get("avg_price")
            or row.get("avg_traded_price")
        )
        order_avg: Price | None = None
        if avg not in (None, "", 0, "0", 0.0):
            try:
                order_avg = Price(value=Decimal(str(avg)))
                if order_avg.value <= 0:
                    order_avg = None
            except Exception:
                order_avg = None
        return Order(
            order_id=OrderId(value=order_id),
            instrument=instrument_from_id(instrument_id),
            side=OrderSide(str(row.get("transaction_type", "BUY")).upper()),
            order_type=order_type,
            quantity=Quantity(value=as_decimal(str(row.get("quantity")))),
            price=_as_price(row["price"]) if row.get("price") not in (None, "") else None,
            time_in_force=TimeInForce.DAY,
            status=status,
            filled_quantity=filled_quantity,
            correlation_id=correlation_id(row.get("tag"), fallback_seed="upstox-unknown"),
            avg_price_traded=order_avg)

    def _stream_order_from_row(self, row: Mapping[str, Any]) -> Order:
        """Map a live order-update row, surfacing traded price in avg_price_traded for fills."""
        order = self._order_from_row(row)
        if order.avg_price_traded is None:
            traded = row.get("average_price")
            if (
                traded not in (None, "", 0, "0", 0.0)
                and order.status in (OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED)
            ):
                try:
                    avg = Price(value=Decimal(str(traded)))
                    if avg.value > 0:
                        return replace(order, price=avg, avg_price_traded=avg)
                except Exception:
                    pass
            return order
        if (
            order.status in (OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED)
            and order.price is not None
            and order.price.value != order.avg_price_traded.value
        ):
            return replace(order, price=order.avg_price_traded)
        return order

    def _quote_from_row(self, instrument: Instrument, row: dict[str, Any]) -> Quote:
        depth = row.get("depth", {}) if isinstance(row.get("depth"), dict) else {}
        bids = depth.get("buy", []) if isinstance(depth.get("buy"), list) else []
        asks = depth.get("sell", []) if isinstance(depth.get("sell"), list) else []
        ohlc_data = row.get("ohlc", {}) if isinstance(row.get("ohlc"), dict) else {}
        ohlc_obj = OHLC(
            open=_as_price(ohlc_data.get("open")),
            high=_as_price(ohlc_data.get("high")),
            low=_as_price(ohlc_data.get("low")),
            close=_as_price(ohlc_data.get("close"))) if ohlc_data else None
        oi_raw = row.get("oi", row.get("open_interest"))
        open_interest = Quantity(value=as_decimal(str(oi_raw))) if oi_raw else None
        prev_raw = row.get("prev_close_price", row.get("prev_close", row.get("previous_close")))
        metadata: dict[str, object] | None = None
        greeks = row.get("greeks", row.get("option_greeks"))
        if isinstance(greeks, dict) and greeks:
            metadata = {"greeks": dict(greeks)}
        raw_volume = row.get("volume")
        volume = (
            Quantity(Decimal(str(raw_volume)))
            if raw_volume not in (None, "")
            else None
        )
        return Quote(
            instrument=instrument,
            ltp=_as_price(row.get("last_price", row.get("ltp"))),
            bid=_as_price(bids[0].get("price")) if bids else None,
            ask=_as_price(asks[0].get("price")) if asks else None,
            prev_close=previous_close(
                prev_raw, row.get("last_price", row.get("ltp")), row.get("net_change")
            ),
            volume=volume,
            open_interest=open_interest,
            ohlc=ohlc_obj,
            exchange=instrument.exchange.value,
            provider="upstox",
            metadata=metadata,
            timestamp=_trade_time(row.get("last_trade_time")))

    def _positions(self, rows: object) -> list[Position]:
        if not isinstance(rows, list):
            return []
        out: list[Position] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            iid = self._registry.resolve(
                str(row.get("instrument_token", row.get("tradingsymbol", "")))
            )
            if iid is None:
                continue
            out.append(
                Position(
                    instrument=instrument_from_id(iid),
                    quantity=Quantity(
                        value=as_decimal(str(row.get("quantity", row.get("day_buy_quantity"))))
                    ),
                    avg_price=_as_price(row.get("average_price")),
                    realized_pnl=Money(
                        amount=as_decimal(str(row.get("realised"))), currency="INR"
                    ),
                    unrealized_pnl=Money(
                        amount=as_decimal(str(row.get("unrealised"))), currency="INR"
                    ))
            )
        return out

    @staticmethod
    def _market_row(raw: object, key: str) -> dict[str, Any]:
        """Resolve the per-instrument row from a market-quote payload."""
        if not isinstance(raw, dict):
            return {}
        row = raw.get(key, {})
        if isinstance(row, dict) and row:
            return row
        for candidate in raw.values():
            if isinstance(candidate, dict) and candidate.get("instrument_token") == key:
                return candidate
        if len(raw) == 1:
            only = next(iter(raw.values()))
            if isinstance(only, dict):
                return only
        return row if isinstance(row, dict) else {}

    def _resolve_batch_keys(
        self, instruments: Sequence[Instrument]
    ) -> tuple[list[str], dict[str, Instrument]]:
        """Registry keys for the batch endpoints."""
        keys: list[str] = []
        key_map: dict[str, Instrument] = {}
        for instrument in instruments:
            key = self._registry.provider_key(instrument.instrument_id)
            if key is None:
                continue
            keys.append(key)
            key_map[key] = instrument
        return keys, key_map

    def _account_for_portfolio(self) -> Account:
        snapshot = self.get_account()
        return Account(
            account_id=snapshot.account_id,
            balance=snapshot.balance or Money(amount=Decimal("0"), currency="INR"),
            margin=snapshot.margin or Money(amount=Decimal("0"), currency="INR"),
            equity=snapshot.equity or Money(amount=Decimal("0"), currency="INR"))


    # ======================================================================
    # Streaming backends
    # ======================================================================

    def portfolio_stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Authorized order/position stream; no socket until subscribe.

        Materializes a real ``UpstoxPortfolioStreamBackend`` when the client
        has a WS transport (``ws_fetch``/``ws_token_provider``, wired by
        ``from_fetch``). With no WS transport it raises
        ``StreamBackendMissing`` — an HTTP-only client must never hand back
        an inert backend a caller could bind and believe subscribed (T1).
        """
        if self._ws_fetch is None or self._ws_token_provider is None:
            raise StreamBackendMissing(
                "upstox portfolio stream backend requires a WS transport"
            )
        from tradex_brokers.upstox.ws_streams import (  # noqa: PLC0415
            UPSTOX_PORTFOLIO_AUTHORIZE_PATH,
            UpstoxPortfolioStreamBackend,
        )

        return UpstoxPortfolioStreamBackend(
            authorize_url=f"{self._base_url}{UPSTOX_PORTFOLIO_AUTHORIZE_PATH}",
            ws_fetch=self._ws_fetch,
            token_provider=self._ws_token_provider,
            map_order=lambda row: self._stream_order_from_row(dict(row)),
            map_position=lambda row: next(iter(self._positions([dict(row)])), None),
            ws_factory=ws_factory)

    def market_stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Authorized market-data stream; no socket until subscribe.

        Materializes a real ``UpstoxMarketDataStreamBackend`` when the client
        has a WS transport (``ws_fetch``/``ws_token_provider``, wired by
        ``from_fetch``). With no WS transport it raises
        ``StreamBackendMissing`` — parity with ``portfolio_stream_backend``.
        """
        if self._ws_fetch is None or self._ws_token_provider is None:
            raise StreamBackendMissing(
                "upstox market-data stream backend requires a WS transport"
            )
        from tradex_brokers.upstox.ws_streams import (  # noqa: PLC0415
            UPSTOX_MARKET_DATA_AUTHORIZE_PATH,
            UpstoxMarketDataStreamBackend,
        )

        return UpstoxMarketDataStreamBackend(
            authorize_url=f"{self._base_v3}{UPSTOX_MARKET_DATA_AUTHORIZE_PATH}",
            ws_fetch=self._ws_fetch,
            token_provider=self._ws_token_provider,
            registry=self._registry,
            ws_factory=ws_factory)

    def order_stream_backend(self, *, ws_factory: Any | None = None) -> Any:
        """Order-update websocket backend; no socket until subscribe."""
        return self.portfolio_stream_backend(ws_factory=ws_factory)


__all__ = ["UpstoxApiClient"]
