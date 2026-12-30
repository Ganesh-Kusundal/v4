"""Fill source abstraction — the key seam between execution modes.

A FillSource is what turns an OrderRequest into an Order + optional Fill.
Different implementations serve backtesting, paper trading, and live broker
execution. All price-resolving sources delegate to the shared ``FillModel``
so identical input events fill identically in every mode (cross-mode parity,
HIGH-6b).
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Protocol, runtime_checkable

from tradex_domain.correlation_id import mint_correlation_id
from tradex_domain.enums import OrderSide, OrderStatus, OrderType
from tradex_domain.errors import CapabilityNotSupportedError, OrderSubmissionUnknownError
from tradex_domain.events import (
    DomainEvent,
    OrderCancelled,
    OrderFilled,
    OrderPlaced,
    OrderRejected,
)
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.market import Candle
from tradex_domain.protective import is_valid_bracket, is_valid_stop, stop_hit, target_hit
from tradex_domain.protocols import BrokerAdapter, TradingCacheProtocol
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_observability.tracing import trace_id_of

from tradex_execution.fill_model import FillModel

log = logging.getLogger(__name__)


@runtime_checkable
class FillSource(Protocol):
    """Source of order fills — the key abstraction for execution modes.

    The three data members are capabilities the engine depends on, declared
    here so they cannot be discovered by ``getattr`` probing. The engine reads
    ``reaches_venue`` to decide how to classify a submission failure, and
    ``position_projection_owned`` to decide whether it applies fills to the
    book itself. ``@runtime_checkable`` only checks *method* presence, so an
    undeclared data member is precisely how a probe default went unnoticed
    (M-2).
    """

    #: True when a submit can leave this process and be accepted by a venue.
    #: False for backtest/paper, where every failure is definitively local.
    #: A source that reaches a venue must be failed toward UNKNOWN on error:
    #: a caller may retry a REJECTED order, and retrying one that the venue
    #: actually accepted places a second live order.
    reaches_venue: bool

    #: True when this source already applies fills to its own OMS projection,
    #: so the engine must not also project position and cash. Offline sources
    #: own nothing and must declare False.
    position_projection_owned: bool

    #: Whether the current submit attempt crossed into the venue. Meaningful
    #: only when ``reaches_venue`` is True.
    submission_boundary_crossed: bool

    #: True when the execution venue itself holds and executes bracket
    #: stop/target/trailing legs. Offline sources declare False so the
    #: pipeline attaches ``ProtectiveExitModel``.
    manages_brackets_on_venue: bool

    def submit(self, request: OrderRequest) -> tuple[Order, Fill | None]: ...

    def cancel(self, order_id: OrderId) -> None: ...

    def modify(self, order_id: OrderId, request: OrderRequest) -> None:
        """Forward an order modification to the execution venue (live sources).
        Simulated/paper sources are no-ops — their OMS projection is
        the authoritative state."""


def _make_order(
    request: OrderRequest,
    status: OrderStatus = OrderStatus.FILLED,
    order_id: OrderId | None = None,
) -> Order:
    """Create an Order from an OrderRequest.

    Uses *order_id* when provided (broker-assigned), otherwise generates a
    fresh UUID (paper/simulated paths). Raw string ids from broker adapters
    are wrapped in ``OrderId`` so the OMS always sees a value object.
    """
    if order_id is not None and not isinstance(order_id, OrderId):
        raw = str(order_id)
        # M6: reject empty / whitespace-only ids that would otherwise
        # propagate to the OMS cache and break every later lookup
        # that joins on order_id.
        if not raw.strip():
            raise ValueError(
                "BrokerFillSource: broker returned an empty order_id; "
                "cannot build an Order with a blank id"
            )
        order_id = OrderId(value=raw)
    if order_id is None:
        order_id = OrderId(value=str(uuid.uuid4()))
    return Order(
        order_id=order_id,
        instrument=request.instrument,
        side=request.side,
        order_type=request.order_type,
        quantity=request.quantity,
        price=request.price,
        time_in_force=request.time_in_force,
        status=status,
        correlation_id=request.correlation_id,
        trigger_price=request.trigger_price,
        product_type=request.product_type,
        tag=request.tag,
        strategy_id=request.strategy_id,
        # A bracket (super) order must retain its protective legs in the OMS
        # so later lifecycle mutations (cancel/modify) can be dispatched to
        # the venue's super-order endpoints instead of the plain ones.
        target_price=request.target_price,
        stop_loss_price=request.stop_loss_price,
        trailing_jump=request.trailing_jump,
    )


#: Public spelling (REF-14 guardrail): the runtime paper fill source consumes
#: this cross-package, so it must not be reachable only under the
#: underscore-private name.
make_order = _make_order


class SimulatedFillSource(FillModel):
    """Backtest fill source — immediate fill at requested price.

    If no price is specified (MARKET order), uses the trigger_price or
    falls back to a zero price (caller should set explicit prices).

    Parameters
    ----------
    portfolio_state:
        Optional live portfolio for position-constraint checks.
    slippage_model:
        Optional slippage model applied to the fill price.
    """

    #: Never contacts a venue: every failure here is definitively local, so the
    #: engine may file it as a rejection rather than an unknown outcome.
    reaches_venue = False
    #: Owns no OMS projection, so the engine applies position and cash itself.
    position_projection_owned = False
    #: Simulated venue does not execute bracket legs itself; pipeline attaches
    #: ProtectiveExitModel.
    manages_brackets_on_venue = False
    #: The label every fill from this source carries (W3G T2).
    fill_model_name = "simulated"

    def __init__(
        self,
        portfolio_state: object | None = None,
        slippage_model: object | None = None,
        *,
        clock: object | None = None,
        require_reference_timestamp: bool = True,
        max_fill_fraction: Decimal | float | str = Decimal("1"),
        volume_provider: Any | None = None,
    ) -> None:
        super().__init__(
            slippage_model=slippage_model,
            clock=clock,
            require_reference_timestamp=require_reference_timestamp,
        )
        self._portfolio_state = portfolio_state
        #: Fraction of the reference bar's volume one submit may fill (P0.2).
        #: ``1`` (default) fills the whole order, the historical behaviour.
        self._max_fill_fraction = Decimal(str(max_fill_fraction))
        #: ``(instrument, timestamp) -> Decimal`` available volume. When set,
        #: the fill is capped at ``volume * max_fill_fraction`` and the OMS
        #: books a ``PARTIALLY_FILLED`` order for the remainder.
        self._volume_provider = volume_provider
        #: Orders a liquidity cap left resting: ``order_id -> (order, request,
        #: filled so far)``. ``advance`` fills them on a later observation under
        #: the SAME order id, instead of the caller minting a new order each bar.
        self._resting: dict[str, tuple[Order, OrderRequest, Decimal]] = {}
        #: Number of times the venue was asked to fill. Tests assert the engine
        #: did NOT cross the broker boundary, which a mock return value cannot show.
        self.submit_calls = 0

    def _fillable_quantity(self, request: OrderRequest) -> Quantity:
        """Quantity this submit may fill: the order size, capped by liquidity."""
        full = request.quantity.value
        if self._volume_provider is None and self._max_fill_fraction >= 1:
            return request.quantity
        available = full
        if self._volume_provider is not None:
            available = Decimal(
                str(self._volume_provider(
                    request.instrument, request.reference_timestamp
                ))
            )
        capped = min(full, available * self._max_fill_fraction)
        if capped < full:  # a partial fill is whole lots; a full fill is never rounded
            lot = Decimal(str(getattr(request.instrument, "lot_size", None) or 1))
            capped = (capped // lot) * lot
        if capped <= 0:
            return Quantity(value=Decimal("0"))
        return Quantity(value=capped)

    def submit(self, request: OrderRequest) -> tuple[Order, Fill | None]:
        self.submit_calls += 1
        # ACK + fill: the OMS owns ACK → FILLED via on_order_filled.
        # Pre-marking FILLED made transition_to() raise FILLED → FILLED.
        order = _make_order(request, status=OrderStatus.ACK)

        fillable = self._fillable_quantity(request)
        if fillable.value < request.quantity.value:
            # Liquidity-capped (or none at all): the order rests, and the
            # caller advances it on a later bar via ``advance``.
            self._resting[order.order_id.value] = (
                order, request, max(fillable.value, Decimal("0")),
            )
        if fillable.value <= 0:
            return order, None

        # Shared FillModel: request/trigger price -> positive-price guard ->
        # slippage. A zero-priced fill silently corrupts every downstream P&L
        # number (avg_price=0) and breaks FeeCalculator — fail loudly so the
        # caller prices the order (strategy bridge now stamps reference prices;
        # direct callers must pass price/trigger_price too).
        fill_price = self.resolve_fill_price(request)

        # If portfolio state available, check position constraints
        if self._portfolio_state is not None and hasattr(
            self._portfolio_state, "get_position"
        ):
            self._portfolio_state.get_position(request.instrument)
            # Could add position limit checks here

        fill = self.make_fill(
            order, fill_price, self.fill_timestamp(request), quantity=fillable
        )

        return order, fill

    def advance(
        self, order_id: OrderId, *, reference_timestamp: Any, price: Any
    ) -> Fill | None:
        """Fill what a later observation allows of a resting order.

        Returns the next fill of the SAME order (its id, correlation id and
        attributes), or ``None`` when the order is not resting or this bar has
        no liquidity for it. The order stays resting until fully filled.
        """
        entry = self._resting.get(order_id.value)
        if entry is None:
            return None
        order, request, filled = entry
        remaining = request.quantity.value - filled
        derived = replace(
            request,
            quantity=Quantity(value=remaining),
            price=price,
            reference_timestamp=reference_timestamp,
        )
        fillable = self._fillable_quantity(derived)
        if fillable.value <= 0:
            return None
        fill = self.make_fill(
            order,
            self.resolve_fill_price(derived),
            self.fill_timestamp(derived),
            quantity=fillable,
        )
        if filled + fillable.value >= request.quantity.value:
            del self._resting[order_id.value]
        else:
            self._resting[order_id.value] = (order, request, filled + fillable.value)
        return fill

    def cancel(self, order_id: OrderId) -> None:
        """Stop a resting order's remainder from filling (else a no-op)."""
        self._resting.pop(order_id.value, None)

    def rescale_resting(self, order_id: OrderId, ratio: Decimal) -> None:
        """Re-size a resting order by a split ratio (else a no-op)."""
        entry = self._resting.get(order_id.value)
        if entry is not None:
            order, request, filled = entry
            prices: dict[str, Any] = {
                name: Price(value=level.value / ratio)
                for name in (
                    "price", "trigger_price", "stop_loss_price",
                    "target_price", "trailing_jump",
                )
                if (level := getattr(request, name, None)) is not None
            }
            quantity = Quantity(value=request.quantity.value * ratio)
            self._resting[order_id.value] = (
                order, replace(request, quantity=quantity, **prices), filled * ratio,
            )

    def cancel_super_order(self, order_id: OrderId) -> None:
        """A bracket's legs live in ``ProtectiveExitModel``, so only the order rests here."""
        self.cancel(order_id)

    def modify(self, order_id: OrderId, request: OrderRequest) -> None:
        """No-op for simulated fills — backtest orders fill immediately."""


class ModelledDepthFillSource(SimulatedFillSource):
    """Backtest/paper fill source that charges a modelled spread from the bar.

    A fill at the bar's own traded price assumes the order crossed no spread,
    which is the single largest optimism left in a simulated run. This source
    prices a buy above the bar's mid and a sell below it by half the modelled
    spread, then holds the result to what the bar actually printed: a buy is
    never filled below the bar's low and a sell never above its high, because a
    price better than anything the bar traded at is a discount, not a model of
    depth.

    The spread comes from the bar the order is priced against, so a quiet bar
    fills near its price and a wide one fills worse:

        width      = high - low
        half_slip  = width * spread_fraction_of_range / 2

    Nothing else is re-implemented (Q4). Impact is the existing ``slippage``
    family — ``MarketImpactSlippageModel`` over the order's participation when
    one is supplied — and the liquidity cap is ``SimulatedFillSource``'s
    ``volume_provider`` + ``max_fill_fraction``. A limit price the bar never
    reached does not fill: the order is returned resting, with no fill, rather
    than being filled at a level the market did not offer.
    """

    #: The label every fill from this source carries (W3G T2).
    fill_model_name = "modelled_depth"

    def __init__(
        self,
        *,
        bar_provider: Any,
        spread_fraction_of_range: Decimal | float | str = Decimal("0.1"),
        portfolio_state: object | None = None,
        slippage_model: object | None = None,
        clock: object | None = None,
        require_reference_timestamp: bool = True,
        max_fill_fraction: Decimal | float | str = Decimal("1"),
        volume_provider: Any | None = None,
    ) -> None:
        super().__init__(
            portfolio_state,
            slippage_model,
            clock=clock,
            require_reference_timestamp=require_reference_timestamp,
            max_fill_fraction=max_fill_fraction,
            volume_provider=volume_provider,
        )
        #: ``(instrument, timestamp) -> Candle | None``: the bar the order is
        #: priced against. No bar means no spread to model, and the fill falls
        #: back to the requested price with the label still attached.
        self._bar_provider = bar_provider
        self._spread_fraction = Decimal(str(spread_fraction_of_range))
        if self._spread_fraction < 0:
            raise ValueError("spread_fraction_of_range must be non-negative")

    def _bar_for(self, request: OrderRequest) -> Candle | None:
        if self._bar_provider is None:
            return None
        return self._bar_provider(request.instrument, request.reference_timestamp)

    def _spread_priced(self, request: OrderRequest, bar: Candle) -> Price:
        """The bar's mid, moved against the order by half the modelled spread."""
        mid = bar.ohlc.close
        half = (bar.ohlc.high.value - bar.ohlc.low.value) * self._spread_fraction / 2
        if half <= 0:
            return mid
        value = mid.value + half if request.side == OrderSide.BUY else mid.value - half
        return Price(value=value)

    def resolve_fill_price(
        self, request: OrderRequest, market_price: Price | None = None
    ) -> Price:
        """Spread-priced reference, then the shared slippage + limit rules."""
        bar = self._bar_for(request)
        reference = market_price
        if reference is None and bar is not None:
            reference = self._spread_priced(request, bar)
        filled = super().resolve_fill_price(request, market_price=reference)
        if bar is None:
            return filled
        # Never better than the bar's own range (W3G T1 proof).
        if request.side == OrderSide.BUY and filled.value < bar.ohlc.low.value:
            return bar.ohlc.low
        if request.side == OrderSide.SELL and filled.value > bar.ohlc.high.value:
            return bar.ohlc.high
        return filled

    def submit(self, request: OrderRequest) -> tuple[Order, Fill | None]:
        """Fill at the modelled depth, or rest when the bar never reached it."""
        bar = self._bar_for(request)
        if (
            bar is not None
            and request.order_type == OrderType.LIMIT
            and request.price is not None
            and (
                (request.side == OrderSide.BUY and request.price.value < bar.ohlc.low.value)
                or (
                    request.side == OrderSide.SELL
                    and request.price.value > bar.ohlc.high.value
                )
            )
        ):
            return _make_order(request, status=OrderStatus.ACK), None
        return super().submit(request)


class PaperFillSource(FillModel):
    """Paper fill source — immediate fill at latest quote or request price.

    If a quote is available in the cache, uses LTP; otherwise falls back
    to the request price. For MARKET orders without a price, uses a
    nominal value. Mirrors ``SimulatedFillSource``: optional slippage and
    deterministic fill timestamps from the request's reference timestamp.

    **Convergence with PaperBroker** (GAP-3, closed by Task 12):
    ``PaperFillSource`` fills at LTP from the reactive cache (used by the
    ``ExecutionEngine`` pipeline) through the unified FillModel price
    resolution shared with backtest. ``PaperBroker`` (standalone
    ``BrokerAdapter``) now matches it for seeded quotes: its quote path
    fills at the quote price improved-vs-limit, clamped by the limit
    (BUY ``min(quote, limit)``, SELL ``max(quote, limit)``), its book walk
    books execution prices, and only with no quote seeded does it fill at
    the limit. Both paths converge for MARKET and LIMIT orders with seeded
    quotes — proven by ``test_paper_fill_convergence.py``.
    """

    #: Never contacts a venue: every failure here is definitively local, so the
    #: engine may file it as a rejection rather than an unknown outcome.
    reaches_venue = False
    #: Owns no OMS projection, so the engine applies position and cash itself.
    position_projection_owned = False
    #: Paper venue does not execute bracket legs itself; pipeline attaches
    #: ProtectiveExitModel.
    manages_brackets_on_venue = False
    #: The label every fill from this source carries (W3G T2).
    fill_model_name = "paper"

    def __init__(
        self,
        cache: object | None = None,
        slippage_model: object | None = None,
        *,
        clock: object | None = None,
        require_reference_timestamp: bool = False,
    ) -> None:
        super().__init__(
            slippage_model=slippage_model,
            clock=clock,
            require_reference_timestamp=require_reference_timestamp,
        )
        self._cache = cache

    def bind_cache(self, cache: object) -> None:
        """Attach the OMS cache after engine construction.

        The composition root creates the fill source before the execution
        engine (which owns the cache), so paper mode binds the shared cache
        through this declared seam once the engine exists.
        """
        self._cache = cache

    def submit(self, request: OrderRequest) -> tuple[Order, Fill | None]:
        # ACK + fill: OMS transitions to FILLED (see SimulatedFillSource).
        order = _make_order(request, status=OrderStatus.ACK)

        # Paper-specific: prefer the LTP from the cache quote (mode-specific
        # market reference). Resolved through the shared FillModel so slippage
        # and the zero-price guard match every other mode.
        ltp = self._ltp_from_cache(request)
        if ltp is not None:
            fill_price = self.resolve_fill_price(request, market_price=ltp)
        elif request.price is not None:
            fill_price = self.resolve_fill_price(request)
        else:
            raise ValueError(
                f"cannot fill {request.instrument} ({request.side.value}) "
                f"without a positive price"
            )

        fill = self.make_fill(order, fill_price, self.fill_timestamp(request))
        return order, fill

    def _ltp_from_cache(self, request: OrderRequest) -> Price | None:
        """Latest traded price from the cache quote, if any."""
        if self._cache is None or not hasattr(self._cache, "get_quote"):
            return None
        quote = self._cache.get_quote(request.instrument)
        if quote is None:
            return None
        return Price(value=quote.ltp.value)

    def cancel(self, order_id: OrderId) -> None:
        """No-op for paper fills."""

    def modify(self, order_id: OrderId, request: OrderRequest) -> None:
        """No-op for paper fills — the OMS projection IS the paper state."""


class BrokerFillSource(FillModel):
    """Live fill source — delegates to broker adapter.

    Exposes boundary/projection metadata so the execution engine can
    make safe idempotency and position-management decisions.

    The adapter is typed as the domain ``BrokerAdapter`` protocol: every
    member used below is declared (and defaulted on ``BaseBroker``), so the
    former ``getattr``/``hasattr`` probes are gone — a broker missing a
    member is a protocol violation that fails loudly, not a silent fallback.
    """

    def __init__(self, broker: BrokerAdapter) -> None:
        super().__init__()
        self._broker = broker
        self._submission_boundary_crossed = False
        # Serializes submit attempts: the latch above is instance state the
        # engine reads after a failed submit, so overlapping submits would
        # interleave it and misfile an unknown outcome as a plain rejection.
        self._submit_lock = threading.Lock()

    #: A submit can leave this process and be accepted by the venue, so a
    #: failure here is failed toward UNKNOWN unless the adapter proves the
    #: request never crossed. Declared on the class (not the instance) because
    #: it is a property of the source, not of one attempt.
    reaches_venue = True
    #: Live brokers manage composite bracket (super-order) legs at the venue.
    manages_brackets_on_venue = True
    #: The label every fill the venue reports carries (W3G T2).
    fill_model_name = "broker"

    @property
    def submission_boundary_crossed(self) -> bool:
        """Whether the current submit attempt crossed into the broker adapter."""
        return self._submission_boundary_crossed

    @property
    def position_projection_owned(self) -> bool:
        """Whether the adapter already applies fills to its own OMS projection."""
        return bool(self._broker.owns_position_projection)

    @property
    def position_projection_cache(self) -> TradingCacheProtocol | None:
        """Return the adapter's projection cache when it exposes one."""
        return self._broker.trading_cache

    def submit(self, request: OrderRequest) -> tuple[Order, Fill | None]:
        with self._submit_lock:
            return self._submit_once(request)

    def _submit_once(self, request: OrderRequest) -> tuple[Order, Fill | None]:
        from tradex_domain.execution import BracketOrderRequest

        # The flag describes *this* attempt, so it is cleared here: it is a
        # one-way latch set only after a call is actually dispatched into the
        # adapter, and ExecutionEngine reads it when submit raises, to choose
        # between "rejected, safe to retry" and "outcome unknown, trip the
        # kill switch". Leaving a previous attempt's True in place made every
        # later failure misread as unknown-outcome.
        self._submission_boundary_crossed = False

        if isinstance(request, BracketOrderRequest):
            # A bracket is a *composite* submission: entry + protective legs
            # are placed together by the venue's super-order endpoint. The
            # adapter's capability gate is the backstop (the route preflights
            # the capability before reaching the engine), and the returned
            # id is the venue's super-order id — the OMS records it as the
            # entry order so dedup/replay and later lifecycle events join.
            broker_order_id = self._dispatch(self._broker.submit_super_order, request)
            order = _make_order(request, status=OrderStatus.ACK, order_id=broker_order_id)
            return order, None
        # A plain order's adapter payload would silently drop these.
        if request.stop_loss_price is not None or request.trailing_jump is not None:
            raise CapabilityNotSupportedError(
                "live cannot carry a stop without a target, or a trailing stop, "
                "on a plain order"
            )
        # Delegate to broker adapter's submit_order method
        broker_order_id = self._dispatch(self._broker.submit_order, request)
        order = _make_order(request, status=OrderStatus.ACK, order_id=broker_order_id)
        return order, None

    def _dispatch(self, send: Any, request: OrderRequest) -> Any:
        """Invoke *send* and record whether the attempt reached the venue.

        The latch is a best-effort signal for third-party fill sources; the
        authoritative one is the typed ``OrderSubmissionUnknownError`` that
        ``ProviderClient.submit_mutation`` raises for a transport failure after
        send or a 5xx. It is deliberately NOT set for a failure the adapter
        raises before anything is transmitted: entering the adapter is not the
        same as reaching the venue, and conflating the two used to trip the
        kill switch on a plain local validation error.
        """
        self._submission_boundary_crossed = True
        # AC-17 / lane 5c, last link in the chain. ``_dispatch`` is the one
        # place a request actually leaves this process for the venue, so this is
        # where the order's trace id is stamped on the outbound call — the
        # record an operator greps for to see that the order reached the broker
        # at all, and (paired with the engine's audit lines) to see whether the
        # venue's answer ever came back.
        log.info(
            "trace venue.request instrument=%s",
            request.instrument.instrument_id,
            extra={
                "stage": "venue.request",
                "instrument": request.instrument.instrument_id,
                "correlation_id": trace_id_of(request.correlation_id),
            },
        )
        try:
            return send(request)
        except OrderSubmissionUnknownError:
            # Authoritative: the send failed *after* the request left.
            self._submission_boundary_crossed = True
            raise
        except Exception:
            # Definitive failure. Clear the latch so the engine treats the
            # order as rejected and retryable rather than unknown.
            self._submission_boundary_crossed = False
            raise

    def cancel(self, order_id: OrderId) -> None:
        """Cancel order at broker."""
        self._broker.cancel_order(order_id)

    def cancel_super_order(self, order_id: OrderId) -> None:
        """Cancel a bracket (super) order at the broker.

        The venue cancels the whole composite — entry plus protective legs —
        via its super-order endpoint (``leg="ENTRY"`` default on the broker
        adapters). Reaching this method means the order is a bracket; a broker
        without super-order cancellation fails loudly at its capability gate
        (``supports_super_order``), never silently falling back to a plain
        cancel on the composite id.
        """
        self._broker.cancel_super_order(order_id)

    def modify(self, order_id: OrderId, request: OrderRequest) -> None:
        """Modify order at broker.

        A bracket modification carries the full composite (entry + protective
        legs) and must reach ``modify_super_order`` — a bracket sent through
        the plain modify endpoint would lose its legs. The engine refuses
        plain requests on bracket orders before this dispatch runs.
        """
        from tradex_domain.execution import BracketOrderRequest

        if isinstance(request, BracketOrderRequest):
            self._broker.modify_super_order(order_id, request)
            return
        self._broker.modify_order(order_id, request)


# --- Simulated-venue protective fill model (moved from replay.backtest, W3A T12) ---

#: Adverse fill beyond a triggered stop, in basis points (AC-19). **This is a
#: stated assumption, not a measurement.** 25 bps (0.25%) is the conservative
#: end of what an intraday stop-market on a liquid NSE equity actually slips
#: when a sharp move triggers it — several ticks, more on a thin name. It is
#: deliberately not zero: a stop honoured at exactly its own price is an
#: optimism no venue grants, and a strategy whose edge survives only because its
#: stop is always filled precisely has been measured on a fiction.
#:
#: How it meets the bar depends on the execution policy, see
#: :func:`protective_fill_price`: ``ohlc`` never fills outside the bar, while
#: ``stress`` (:func:`stop_gap_price`) takes the worse of this gap and the
#: bar's worst print.
DEFAULT_STOP_GAP_BPS: Final = Decimal("25")

#: A fill price must stay positive: a zero- or negative-priced fill silently
#: corrupts every downstream P&L number and is refused by the fill model.
_MIN_FILL_PRICE: Final = Decimal("0.01")


def _dec(value: Any) -> Decimal:
    """Boundary normalizer: Decimal passes through, anything else via str."""
    return value if isinstance(value, Decimal) else Decimal(str(value))

@dataclass(slots=True)
class OpenBracket:
    """Engine-managed protective exit for one open entry fill.

    ``stop``/``target`` are the *current* protective levels (a trailing stop
    mutates ``stop`` as the market moves). ``trailing_jump`` is the trail
    distance when the strategy declared one; ``high_water``/``low_water`` track
    the favourable extreme reached since entry so the stop can ratchet.
    """

    instrument: Any
    side: OrderSide
    quantity: Quantity
    stop: Decimal
    target: Decimal | None
    trailing_jump: Decimal | None = None
    high_water: Decimal = Decimal("0")
    low_water: Decimal = Decimal("0")
    strategy_id: str | None = None


def stop_gap_price(
    kind: str,
    entry_side: OrderSide,
    level: Decimal,
    bar_low: Decimal,
    bar_high: Decimal,
    gap_bps: Decimal = DEFAULT_STOP_GAP_BPS,
) -> Decimal:
    """Price a triggered protective leg fills at under ``stress`` (AC-19).

    Not the default: see :data:`EXECUTION_POLICIES`. The default ``ohlc`` fills
    at the open when the bar opened past the stop, otherwise at the stop less
    the gap, never outside the bar. With tick exits the "bar" is one of four
    modelled prices per bar.

    *gap_bps* is in the same unit as :data:`DEFAULT_STOP_GAP_BPS` — basis
    points — so the public knob and the arithmetic cannot drift apart.

    **The stop is a stop-*market***: the instant a print is through the level the
    order is live, and the fill is the next price actually available — which is
    worse than the level whenever the bar moved through it. The old model
    returned the level itself, so a long stopped at 1,000.00 filled at 1,000.00
    on a bar that printed 980.00: a loss the market would not have allowed, and
    invisible because the number has the same shape as the right one.

    Two terms, and the **worse** one wins:

    * the bar's own adverse extreme — the best price the venue could possibly
      have given, so a bar that genuinely gapped through reports what it
      printed rather than a modelled approximation of it. This is arithmetic,
      not a modelling choice, so it always applies;
    * the adverse gap, ``level * (1 -/+ gap)`` — the slippage past the trigger,
      which ``gap`` controls. A zero gap is still sound (the bar bound alone
      cannot beat the stop) and is what the negative controls switch off; a
      *negative* gap would be a request to fill better than the stop, and
      ``BacktestEngine`` refuses it at construction.

    The second term is what the first is for. A gap model with no bar bound
    manufactures losses on bars that merely traded through the level; a bar
    bound with no gap model is the defect AC-19 removes.

    **A take-profit is a limit order and does not gap** — the venue fills it at
    the limit or better whenever the bar reaches the level — so ``kind ==
    "target"`` returns the level untouched. When both legs pierce one bar the
    caller's stop-first convention still decides which leg this prices.
    """
    level_d = _dec(level)
    if kind != "stop":
        return level_d
    gap = _dec(gap_bps) / Decimal("10000")
    if entry_side is OrderSide.BUY:
        # Long: the exit sells, so the adverse direction is down.
        adverse = min(level_d * (Decimal(1) - gap), _dec(bar_low))
    else:
        # Short: the exit buys back, so the adverse direction is up.
        adverse = max(level_d * (Decimal(1) + gap), _dec(bar_high))
    return max(adverse, _MIN_FILL_PRICE)


#: ``ohlc`` is the default everywhere (D5); ``stress`` is opt-in.
#: ``stress``: a triggered stop fills at the worse of the modelled gap and the bar's
#: worst print (adverse by design, not a claim about the venue). ``ohlc``: raw-price
#: execution from the bar alone: a stop gapped through fills at the open, otherwise at
#: its level less the named gap; a limit target fills at its level, or at a bar's open
#: if that is better.
EXECUTION_POLICIES: Final = frozenset({"stress", "ohlc"})


def protective_fill_price(
    policy: str,
    kind: str,
    entry_side: OrderSide,
    level: Decimal,
    candle: Candle,
    gap_bps: Decimal,
    at_open: bool = True,
) -> Decimal:
    """Price a triggered protective leg under the declared execution *policy*.

    *at_open* is False for a modelled tick inside a bar: its price is a path
    point, not a gap, so a target gets nothing better than its level.
    """
    level_d = _dec(level)
    low = candle.ohlc.low.value
    high = candle.ohlc.high.value
    if policy == "stress":
        return stop_gap_price(kind, entry_side, level_d, low, high, gap_bps)
    open_ = candle.ohlc.open.value
    long = entry_side is OrderSide.BUY
    if kind == "stop":
        if (long and open_ <= level_d) or (not long and open_ >= level_d):
            return open_  # gapped through: the first price available
        gap = _dec(gap_bps) / Decimal("10000")
        slipped = level_d * (Decimal(1) - gap) if long else level_d * (Decimal(1) + gap)
        return max(slipped, low) if long else min(slipped, high)
    # target: a limit, filled at its level or at the open when that is better
    if at_open and ((long and open_ >= level_d) or (not long and open_ <= level_d)):
        return open_
    return level_d


def protective_trigger(
    candle: Candle,
    side: OrderSide,
    stop: Decimal,
    target: Decimal | None,
) -> tuple[str | None, Decimal | None]:
    """Return ``(kind, level)`` when the candle pierces a declared leg.

    ``level`` is the declared level the bar reached, **not** the price the leg
    fills at — a triggered stop is a stop-market and can fill past its own level
    (AC-19). Price it with :func:`protective_fill_price`.

    Stop is tested before target when both pierce on one bar — the same
    pessimistic convention as ``BracketBreakoutStrategy._exit_for_bar``.

    *target* may be ``None`` (a trailing-only protection with no take-profit),
    in which case only the stop is tested.
    """
    stop_d = _dec(stop)
    target_d = _dec(target) if target is not None else None
    stop_hit_result = stop_hit(candle, Price(value=stop_d), side)
    if target_d is None:
        return ("stop", stop_d) if stop_hit_result else (None, None)
    target_hit_result = target_hit(candle, Price(value=target_d), side)
    if not stop_hit_result and not target_hit_result:
        return (None, None)
    if stop_hit_result:
        return ("stop", stop_d)
    return ("target", target_d)



class ProtectiveExitModel:
    """Stop, target and resting-order fill model of the simulated venue.

    Moved out of ``BacktestEngine.run`` (W3A T12, behaviour unchanged) so every
    driver that simulates fills (backtest, paper) shares ONE model. It owns the
    bracket registry (FIFO lots per instrument), the pending protective exits
    and the resting-order chase; the driver feeds it events and candles:

    * ``on_placed`` / ``on_fill`` / ``restore`` — order lifecycle events;
    * ``maybe_exit`` — per candle, after the strategy saw the bar;
    * ``track_resting`` / ``flush_remainder`` — volume-capped remainder chase.

    Exits go to ``engine.submit`` (AC-22: the bus is not an order door).
    """

    EXIT_TAG: Final = "backtest-protective-exit"

    def __init__(
        self,
        *,
        engine: Any,
        cache: Any,
        clock: Any,
        execution_policy: str,
        stop_gap_bps: Decimal,
        partial_fills: bool,
    ) -> None:
        self._engine = engine
        self._cache = cache
        self._clock = clock
        self._policy = execution_policy
        self._stop_gap_bps = stop_gap_bps
        self._partial_fills = partial_fills
        # Protective levels are a property of the ORDER, and a fill only carries
        # its order_id — so the legs are indexed as orders are placed and read
        # back when their fills arrive. `OrderPlaced` is published before the
        # `OrderFilled` of the same submit, so the entry is always there first.
        self._order_legs: dict[str, tuple[Decimal | None, Decimal | None, Decimal | None]] = {}
        # Strategy attribution per live order, so fills lacking strategy_id
        # (including during event-log recovery) still map to their bracket key.
        self._order_strategy: dict[str, str] = {}
        # FIFO lots per (strategy_id, instrument_id) so multiple strategies on
        # one instrument never collide, overwrite, or cross-settle brackets.
        self._active_brackets: dict[tuple[str | None, Any], list[OpenBracket]] = {}
        self._protective_seq = 0
        #: Bar each instrument's current lot was opened on, so a corporate
        #: action is applied only to the lots that existed at its ex-date.
        self.lot_opened_at: dict[Any, datetime] = {}
        #: P0.2 remainder chase: unfilled quantity left by a volume-capped
        #: fill, re-submitted at each following bar's open until filled.
        self._resting_orders: dict[str, dict[str, Any]] = {}
        #: Protective exits awaiting their outcome, keyed by correlation id
        #: (Finding 11).  A triggered lot is registered here *before*
        #: submit and shrinks only when a fill confirms quantity; a
        #: rejection or a zero-fill ACK restores it whole.  The correlation
        #: id is the join key because it is minted per exit and stamped on
        #: the order, the fill and the rejection alike.
        self._pending: dict[str, dict[str, Any]] = {}

    @property
    def resting_order_ids(self) -> list[str]:
        """Orders still working; one that finished stays tracked until its next bar."""
        return [
            oid for oid in self._resting_orders
            if (order := self._cache.get_order(oid)) is not None
            and order.status not in (
                OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
            )
        ]

    @staticmethod
    def legs_of(order: Any) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        stop = getattr(order, "stop_loss_price", None)
        target = getattr(order, "target_price", None)
        trailing = getattr(order, "trailing_jump", None)
        return (
            stop.value if stop is not None else None,
            target.value if target is not None else None,
            trailing.value if trailing is not None else None,
        )

    @staticmethod
    def _bracket_key(strategy_id: str | None, inst_id: Any) -> tuple[str | None, Any]:
        return (strategy_id, inst_id)

    def _clear_instrument_brackets(self, inst_id: Any) -> None:
        for key in [k for k in self._active_brackets if k[1] == inst_id]:
            self._active_brackets.pop(key, None)

    def _prune_order(self, order_id: str | None) -> None:
        if not order_id:
            return
        self._order_legs.pop(order_id, None)
        self._order_strategy.pop(order_id, None)
        self._resting_orders.pop(order_id, None)

    def _resolve_strategy_id(self, f: Any, *, use_cache: bool = True) -> str | None:
        strategy_id = getattr(f, "strategy_id", None)
        if strategy_id is not None:
            return strategy_id
        oid = getattr(getattr(f, "order_id", None), "value", None)
        if oid is not None and oid in self._order_strategy:
            return self._order_strategy[oid]
        if use_cache and oid is not None and self._cache is not None:
            order = self._cache.get_order(oid)
            if order is not None:
                return getattr(order, "strategy_id", None)
        return None

    @staticmethod
    def _ratchet_lot(lot: OpenBracket, high: Decimal, low: Decimal) -> None:
        if lot.trailing_jump is None:
            return
        jump = lot.trailing_jump
        if lot.side is OrderSide.BUY:
            lot.high_water = max(lot.high_water, high)
            lot.stop = max(lot.stop, lot.high_water - jump)
        else:
            lot.low_water = min(lot.low_water, low)
            lot.stop = min(lot.stop, lot.low_water + jump)

    def on_placed(self, ev: OrderPlaced) -> None:
        # Record strategy attribution for every order (including EXIT_TAG so
        # event-log replay can attribute exit fills that omit strategy_id).
        # Skip indexing protective legs for EXIT_TAG: those describe the lot
        # being exited, not a new entry, and registering them would resurrect
        # the lot just settled (Finding 11).
        oid = ev.order.order_id.value
        strategy_id = getattr(ev.order, "strategy_id", None)
        if strategy_id is not None:
            self._order_strategy[oid] = strategy_id
        if getattr(ev.order, "tag", None) == self.EXIT_TAG:
            return
        self._order_legs[oid] = self.legs_of(ev.order)

    def register_bracket(
        self,
        f: Any,
        stop: Decimal | None,
        target: Decimal | None,
        trailing: Decimal | None,
        *,
        strategy_id: str | None = None,
    ) -> None:
        entry = f.price.value
        # A trailing-only protection carries no initial stop: seed one at
        # entry ∓ jump so the ratchet has a level to move from.
        if stop is None and trailing is not None:
            stop = entry - trailing if f.side is OrderSide.BUY else entry + trailing
        if stop is None:
            return
        if target is not None:
            # The one validity rule, shared with strategy declaration.
            if not is_valid_bracket(
                f.side, Price(value=entry), Price(value=stop), Price(value=target)
            ):
                log.warning(
                    "stop %s / target %s do not bracket the %s fill at %s for %s; not armed",
                    stop, target, f.side.value, entry, f.instrument.instrument_id,
                )
                return
        elif not is_valid_stop(f.side, Price(value=entry), Price(value=stop)):
            log.warning(
                "stop %s is already past the %s fill at %s for %s; not armed",
                stop, f.side.value, entry, f.instrument.instrument_id,
            )
            return
        sid = strategy_id if strategy_id is not None else self._resolve_strategy_id(f)
        key = self._bracket_key(sid, f.instrument.instrument_id)
        self._active_brackets.setdefault(key, []).append(
            OpenBracket(
                instrument=f.instrument,
                side=f.side,
                quantity=f.quantity,
                stop=stop,
                target=target,
                trailing_jump=trailing,
                high_water=entry,
                low_water=entry,
                strategy_id=sid,
            )
        )

    def rebase_bracket(self, inst_id: Any, ratio: Decimal) -> None:
        """Re-scale open bracket legs and size by a split/bonus ratio across all strategies.

        A split re-bases the *position* (qty x ratio, avg / ratio) and the
        declared stop and target are prices in the same pre-split scale, so
        they must be re-based with it. Leaving them alone is worse than not
        applying the split at all: the position is 20 shares at 500.00 while
        the bracket still says *stop 950.00, sell 10*, so the next bar — in
        a market trading at 500.00 — "pierces" the stop and the run sells at
        950.00, a fill 90% above the market, on half the position (AC-19).

        The trailing distance and the high/low water marks are prices in the
        same pre-split scale, so they re-base by the same ratio; leaving the
        trail unscaled would make the stop jump on the next bar.

        Lots change in place, because a pending exit finds its lot by identity,
        and orders still resting re-base too, or they would go on trading the
        pre-split size.
        """
        if ratio <= 0:
            return
        r = _dec(ratio)

        def per_share(level: Decimal | None) -> Decimal | None:
            return None if level is None else level / r

        for (_, lot_inst), lots in self._active_brackets.items():
            if lot_inst != inst_id:
                continue
            for lot in lots:
                lot.quantity = Quantity(value=lot.quantity.value * r)
                lot.stop = lot.stop / r
                lot.target = per_share(lot.target)
                lot.trailing_jump = per_share(lot.trailing_jump)
                lot.high_water = lot.high_water / r
                lot.low_water = lot.low_water / r
        for rec in self._pending.values():
            if rec["inst_id"] == inst_id:
                rec["owed"] *= r
                for leg in ("stop", "target", "trailing_jump"):
                    rec[leg] = per_share(rec[leg])
        for oid, resting in self._resting_orders.items():
            if resting["instrument_id"] != inst_id:
                continue
            self._engine.rescale_resting(OrderId(value=oid), r)
            if oid in self._order_legs:
                stop, target, trailing = self._order_legs[oid]
                self._order_legs[oid] = (
                    per_share(stop), per_share(target), per_share(trailing),
                )

    @staticmethod
    def _pending_key(correlation_id: Any) -> str | None:
        return str(correlation_id.value) if correlation_id is not None else None

    def _protective_legs_for_fill(
        self, order_id: str, correlation_id: Any = None
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None] | None:
        """Bracket levels still owed by this fill's pending exit, if any.

        Joins on correlation id first — the fill settles synchronously
        inside submit, before the receipt's order id is known to the
        registry — then on order id for later subscribers.
        """
        key = self._pending_key(correlation_id)
        if key is not None and key in self._pending:
            rec = self._pending[key]
            return (rec["stop"], rec["target"], rec["trailing_jump"])
        for rec in self._pending.values():
            if rec["order_id"] is not None and rec["order_id"] == order_id:
                return (rec["stop"], rec["target"], rec["trailing_jump"])
        return None

    def exit_field(self, f: Any, field: str, default: Any) -> Any:
        """Field of the pending protective exit *f* belongs to, else *default*."""
        key = self._pending_key(getattr(f, "correlation_id", None))
        rec = self._pending.get(key) if key is not None else None
        if rec is None:
            for cand in self._pending.values():
                if cand["order_id"] is not None and cand["order_id"] == f.order_id.value:
                    rec = cand
                    break
        return rec[field] if rec is not None and field in rec else default

    def fill_legs(
        self, f: Any
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        """The levels the fill's order carried (a protective exit's come from
        the pending registry, so a record shows what the exit executed against)."""
        stop, target, trailing = self._order_legs.get(
            f.order_id.value, (None, None, None)
        )
        pending_legs = self._protective_legs_for_fill(
            f.order_id.value, getattr(f, "correlation_id", None)
        )
        if pending_legs is not None:
            stop, target, trailing = pending_legs
        return stop, target, trailing

    def _settle_protective_fill(self, f: Any) -> None:
        """Shrink the pending lot by this fill's confirmed quantity.

        Runs on every fill; only a fill whose correlation id matches a
        pending protective exit settles, and only by ``f.quantity`` —
        the executed amount, never the requested amount.  A partial
        leaves the lot (levels intact) holding the unfilled remainder;
        a full fill removes it.  The pending record outlives a partial
        so the remainder chase settles against the same lot.
        """
        key = self._pending_key(getattr(f, "correlation_id", None))
        rec = self._pending.get(key) if key is not None else None
        if rec is None:
            # By order id, never by side: a strategy's own exit fill must not
            # settle a protective exit that is still resting.
            for cand_key, cand in self._pending.items():
                if cand["order_id"] is not None and cand["order_id"] == f.order_id.value:
                    key, rec = cand_key, cand
                    break
        if rec is None:
            return
        rec["owed"] -= f.quantity.value
        lot = rec["lot"]
        bracket_key = rec["bracket_key"]
        filled = f.quantity.value
        if filled <= 0:
            return
        remaining_lot = lot.quantity.value - filled
        if remaining_lot > 0:
            lot.quantity = Quantity(value=remaining_lot)
        else:
            lots = self._active_brackets.get(bracket_key, [])
            kept = [other for other in lots if other is not lot]
            if kept:
                self._active_brackets[bracket_key] = kept
            else:
                self._active_brackets.pop(bracket_key, None)
        # A clamped exit owes less than its lot: once it has filled, the
        # leftover must be free to trigger again.
        if remaining_lot <= 0 or rec["owed"] <= 0:
            self._pending.pop(key, None)

    def restore(self, correlation_id: Any, order: Any) -> None:
        """Undo a pending exit that will never fill (rejection/zero-fill).

        The lot was never shrunk — shrinkage happens only in
        ``_settle_protective_fill`` — so restoring is dropping the
        pending record with the lot exactly as it stood: full size,
        original stop/target, re-armed for the next pierce.  The
        tag check keeps a plain order's rejection from touching the
        pending registry, while still pruning its order legs.
        """
        oid = getattr(getattr(order, "order_id", None), "value", None)
        self._prune_order(oid)
        if getattr(order, "tag", None) != self.EXIT_TAG:
            return
        key = self._pending_key(correlation_id)
        if key is not None:
            self._pending.pop(key, None)

    def on_cancelled(self, ev: OrderCancelled | Any) -> None:
        """Prune order legs and resting state when an order is cancelled."""
        order = getattr(ev, "order", ev)
        oid = getattr(getattr(order, "order_id", None), "value", None)
        self._prune_order(oid)
        if getattr(order, "tag", None) != self.EXIT_TAG:
            return
        key = self._pending_key(
            getattr(ev, "correlation_id", None) or getattr(order, "correlation_id", None)
        )
        if key is not None:
            self._pending.pop(key, None)
        if oid is not None:
            for cand_key in [k for k, rec in self._pending.items() if rec["order_id"] == oid]:
                self._pending.pop(cand_key, None)

    def on_fill(
        self,
        f: Any,
        *,
        prune_flat_cache: bool = True,
        replay: bool = False,
    ) -> None:
        """Bracket bookkeeping for one fill (call AFTER recording it).

        When *replay* is True, order lookup against ``self._cache`` is skipped
        so event-log recovery is decoupled from the post-restart final order
        snapshot: partial fills retain ``_order_legs``/``_order_strategy``
        until the caller sees full fill/cancel/reject, and executed
        ``EXIT_TAG`` fills FIFO-reduce their strategy's open lots.
        """
        oid = f.order_id.value
        stop, target, trailing = self._order_legs.get(oid, (None, None, None))
        pending_legs = self._protective_legs_for_fill(
            oid, getattr(f, "correlation_id", None)
        )
        if pending_legs is not None:
            stop, target, trailing = pending_legs
        inst_id = f.instrument.instrument_id
        strategy_id = self._resolve_strategy_id(f, use_cache=not replay)
        bracket_key = self._bracket_key(strategy_id, inst_id)
        # Confirmed protective quantity shrinks its lot now — and only
        # now (Finding 11).  The protective branch registers the
        # pending exit before submit; this fill is the first proof any
        # of it executed, so the lot loses exactly the filled amount
        # with its stop/target intact for whatever remains.  A
        # remainder-chase fill carries the same correlation family
        # through its order legs instead (see ``flush_remainder``),
        # so settlement by correlation id covers it too.
        self._settle_protective_fill(f)
        fill_order = (
            None if replay or self._cache is None
            else self._cache.get_order(oid)
        )
        if (stop is not None or trailing is not None) and pending_legs is None:
            self.register_bracket(f, stop, target, trailing, strategy_id=strategy_id)
        else:
            # A reducing fill with no legs shrinks the oldest opposite
            # lots FIFO for that strategy; it must not pop the whole book
            # or touch another strategy's lots. Live protective-exit fills
            # are settled against their pending lot above so they never
            # shrink a second lot here; during replay (_pending is empty),
            # fill_order is None so EXIT_TAG fills reduce their strategy's
            # open lots FIFO instead of resurrecting closed brackets.
            is_protective_exit = (
                fill_order is not None
                and getattr(fill_order, "tag", None) == self.EXIT_TAG
            ) or pending_legs is not None
            lots = self._active_brackets.get(bracket_key)
            if lots and not is_protective_exit:
                remaining = f.quantity.value
                kept: list[OpenBracket] = []
                for lot in lots:
                    if remaining > 0 and lot.side is not f.side:
                        if lot.quantity.value <= remaining:
                            remaining -= lot.quantity.value
                            continue
                        lot.quantity = Quantity(value=lot.quantity.value - remaining)
                        remaining = Decimal("0")
                    kept.append(lot)
                if kept:
                    self._active_brackets[bracket_key] = kept
                else:
                    self._active_brackets.pop(bracket_key, None)
        # TradingCache holds a single net aggregate Position per instrument_id;
        # a zero net quantity means no account exposure remains to protect.
        pos = self._cache.get_position(f.instrument) if self._cache is not None else None
        if (pos is not None and pos.quantity.value == Decimal("0")) or (
            prune_flat_cache and pos is None
        ):
            self._clear_instrument_brackets(inst_id)
            self.lot_opened_at.pop(inst_id, None)
        elif not prune_flat_cache and pos is None and not any(
            k[1] == inst_id for k in self._active_brackets
        ):
            self.lot_opened_at.pop(inst_id, None)
        elif inst_id not in self.lot_opened_at:
            # When the CURRENT lot opened. A corporate action is owed only
            # by the lots that existed at its ex-date; a position opened
            # afterwards never held a pre-split share, and re-basing it
            # invented a gain (AC-19). Cleared above when the lot goes flat,
            # so a later lot gets its own stamp.
            self.lot_opened_at[inst_id] = f.timestamp
        if fill_order is not None and (
            fill_order.status in (
                OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
            )
            or fill_order.filled_quantity.value >= fill_order.quantity.value
        ):
            self._order_legs.pop(oid, None)
            self._order_strategy.pop(oid, None)

    def recover_from_events(self, events: Iterable[DomainEvent]) -> int:
        """Rebuild open brackets by replaying order lifecycle events.

        Folds ``OrderPlaced``, ``OrderFilled``, ``OrderCancelled``, and
        ``OrderRejected`` in sequence order so restarts keep every open
        stop, target, and trailing stop intact. Decoupled from post-restart
        order state in ``self._cache``: order legs and strategy attribution
        are pruned only once replayed fills reach the order's placed quantity
        (or on cancel/reject). Returns the count of open bracket lots held
        after replay.
        """
        order_totals: dict[str, Decimal] = {}
        cumulative: dict[str, Decimal] = {}
        for ev in events:
            if isinstance(ev, OrderPlaced):
                self.on_placed(ev)
                oid = ev.order.order_id.value
                order_totals.setdefault(oid, ev.order.quantity.value)
            elif isinstance(ev, OrderFilled):
                f = ev.fill
                oid = f.order_id.value
                self.on_fill(f, prune_flat_cache=False, replay=True)
                cumulative[oid] = cumulative.get(oid, Decimal("0")) + f.quantity.value
                total = order_totals.get(oid)
                if total is not None and cumulative[oid] >= total:
                    self._prune_order(oid)
            elif isinstance(ev, OrderCancelled):
                self.on_cancelled(ev)
            elif isinstance(ev, OrderRejected):
                self.restore(ev.correlation_id, ev.order)
        return sum(len(lots) for lots in self._active_brackets.values())

    def maybe_exit(self, candle: Candle, *, at_open: bool = True) -> None:
        inst_id = candle.instrument.instrument_id
        inst_keys = [k for k in self._active_brackets if k[1] == inst_id]
        if not inst_keys:
            return
        high = candle.ohlc.high.value
        low = candle.ohlc.low.value
        # Every lot of every (strategy_id, instrument_id) bucket is visited
        # once per bar, FIFO, against the stop as it stood at the bar's open
        # (ratcheted by *prior* bars). Only lots that did not trigger ratchet.
        for key in inst_keys:
            # Snapshot: each exit's fill settles inside submit and rewrites the bucket.
            for bracket in list(self._active_brackets.get(key, ())):
                # A lot with an exit still settling (fill/reject/zero-fill)
                # waits: a second submit would double-exit the remainder.
                if any(rec["lot"] is bracket for rec in self._pending.values()):
                    continue
                kind, level = protective_trigger(
                    candle, bracket.side, bracket.stop, bracket.target,
                )
                if kind is None or level is None:
                    self._ratchet_lot(bracket, high, low)
                    continue
                # Re-read before every submit: TradingCache stores one net
                # aggregate Position per instrument_id, and an earlier exit on
                # this bar has already reduced it. Flat leaves nothing to close.
                pos = self._cache.get_position(candle.instrument)
                if pos is None or pos.quantity.value == Decimal("0"):
                    self._clear_instrument_brackets(inst_id)
                    return
                self._submit_exit(
                    candle, key, bracket, kind, level, pos.quantity.value, at_open
                )

    def _submit_exit(
        self,
        candle: Candle,
        key: tuple[str | None, Any],
        bracket: OpenBracket,
        kind: str,
        level: Decimal,
        pos_qty: Decimal,
        at_open: bool,
    ) -> None:
        inst_id = candle.instrument.instrument_id
        lots = self._active_brackets.get(key, [])
        exit_price = protective_fill_price(
            self._policy, kind, bracket.side, level, candle, self._stop_gap_bps, at_open,
        )
        # Stop-first on a bar that pierces both legs is a convention, not an
        # observation: record that the bar was ambiguous.
        dual_hit = bracket.target is not None and stop_hit(
            candle, Price(value=bracket.stop), bracket.side
        ) and target_hit(
            candle, Price(value=bracket.target), bracket.side
        )
        # Cap by both the live net account position and this strategy's
        # net lot quantity. Because TradingCache holds a single net
        # Position per instrument_id, require pos.quantity to share the
        # bracket's direction (LONG > 0, SHORT < 0) so an opposing
        # strategy cannot cause a LONG bracket to sell into a net SHORT
        # book (or a SHORT bracket to buy into a net LONG book).
        net_strat_qty = sum(
            (
                (lot.quantity.value if lot.side is OrderSide.BUY else -lot.quantity.value)
                for lot in lots
            ),
            Decimal("0"),
        )
        if (bracket.side is OrderSide.BUY and net_strat_qty > 0 and pos_qty > 0) or (
            bracket.side is OrderSide.SELL and net_strat_qty < 0 and pos_qty < 0
        ):
            # Earlier exits still resting are already spoken for.
            resting, own_resting = self._resting_exit_qty(
                inst_id,
                OrderSide.SELL if bracket.side is OrderSide.BUY else OrderSide.BUY,
                bracket.strategy_id,
            )
            strat_cap = min(abs(pos_qty) - resting, abs(net_strat_qty) - own_resting)
        else:
            strat_cap = Decimal("0")
        exit_qty = min(bracket.quantity.value, strat_cap)
        if exit_qty <= 0:
            return
        # Register the pending exit BEFORE submitting (Finding 11):
        # the fill settles synchronously inside submit, so the record
        # must exist first or there is nothing to settle against.
        self._protective_seq += 1
        correlation_id = CorrelationId(
            # The counter restarts at 0 every boot while the idempotency
            # store outlives the process, so the counter alone repeats an
            # id from the last run and the exit is answered as a replay.
            # Instrument and bar time keep it unique and still
            # deterministic for a backtest.
            value=mint_correlation_id(
                "backtest-protect",
                f"{self._protective_seq}:{inst_id}:{candle.timestamp.isoformat()}",
            ),
        )
        pending_key = self._pending_key(correlation_id) or ""
        self._pending[pending_key] = {
            "lot": bracket,
            "owed": exit_qty,
            "bracket_key": key,
            "inst_id": inst_id,
            "order_id": None,
            "stop": bracket.stop,
            "target": bracket.target,
            "trailing_jump": bracket.trailing_jump,
            "kind": kind,
            "dual_hit": dual_hit,
        }
        exit_side = OrderSide.SELL if bracket.side is OrderSide.BUY else OrderSide.BUY
        request = OrderRequest(
            instrument=bracket.instrument,
            side=exit_side,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=exit_qty),
            price=Price(value=exit_price),
            correlation_id=correlation_id,
            tag=self.EXIT_TAG,
            strategy_id=bracket.strategy_id,
            reference_timestamp=candle.timestamp,
            stop_loss_price=Price(value=bracket.stop),
            target_price=(
                None if bracket.target is None
                else Price(value=bracket.target)
            ),
            trailing_jump=(
                None if bracket.trailing_jump is None
                else Price(value=bracket.trailing_jump)
            ),
        )
        # Straight to the engine (AC-22) — the bus is not an order door.
        try:
            receipt = self._engine.submit(request)
        except BaseException:
            # A record left behind marks the lot as exiting forever, and
            # its stop and target never fire again.
            self._pending.pop(pending_key, None)
            raise
        rec = self._pending.get(pending_key)
        if rec is not None:
            rec["order_id"] = str(receipt.order_id.value)
        confirmed = self._cache.get_order(receipt.order_id.value)
        if getattr(receipt, "status", None) is OrderStatus.REJECTED or (
            confirmed is not None
            and confirmed.filled_quantity.value <= 0
            and receipt.order_id.value not in self._resting_orders
        ):
            # Refused, or a zero-fill ACK that does not rest: nothing will
            # execute, so the lot stays whole and armed for the next bar. A
            # resting order stays pending until it fills or is cancelled.
            self._pending.pop(pending_key, None)

    def _resting_exit_qty(
        self, inst_id: Any, side: OrderSide, strategy_id: str | None
    ) -> tuple[Decimal, Decimal]:
        """Unfilled quantity resting on the exit side: (all, this strategy's).

        A strategy's own exit counts as much as a protective one: both will
        close the same shares. Read from the orders, not the pending lots: a zero-fill exit has no
        pending record but still rests, and a clamped one owes less than its lot.
        """
        total = own = Decimal("0")
        for oid in self._resting_orders:
            order = self._cache.get_order(oid)
            if (
                order is None
                or order.side is not side
                or order.instrument.instrument_id != inst_id
            ):
                continue
            remaining = order.quantity.value - order.filled_quantity.value
            total += remaining
            if order.strategy_id == strategy_id:
                own += remaining
        return total, own

    def track_resting(self, ev: OrderPlaced) -> None:
        if self._partial_fills and ev.order.order_type is OrderType.MARKET:
            self._resting_orders[ev.order.order_id.value] = {
                "instrument_id": ev.order.instrument.instrument_id,
                "since": self._clock.now(),
            }

    def flush_remainder(self, candle: Candle) -> None:
        """Advance this instrument's resting orders on *candle*, as themselves.

        P0.2/T11. A volume-capped order keeps its identity, attributes and
        protection: the fill source simply gives it the next fill the bar's
        liquidity allows (none on a zero-volume bar) until it is complete.
        An order never trades on the bar that placed it or last advanced it,
        so one bar's volume cap is spent at most once.
        """
        inst_id = candle.instrument.instrument_id
        open_price = Price(value=candle.ohlc.open.value)
        for oid, rec in list(self._resting_orders.items()):
            if rec["instrument_id"] != inst_id or candle.timestamp <= rec["since"]:
                continue
            order = self._engine.advance_resting(
                OrderId(value=oid),
                reference_timestamp=candle.timestamp,
                price=open_price,
            )
            rec["since"] = candle.timestamp
            if (
                order is None
                or order.status in (
                    OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
                )
                or order.filled_quantity.value >= order.quantity.value
            ):
                # A cash refusal inside advance already pruned it.
                self._resting_orders.pop(oid, None)
