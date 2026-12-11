"""Fill source abstraction — the key seam between execution modes.

A FillSource is what turns an OrderRequest into an Order + optional Fill.
Different implementations serve backtesting, paper trading, and live broker
execution. All price-resolving sources delegate to the shared ``FillModel``
so identical input events fill identically in every mode (cross-mode parity,
HIGH-6b).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from tradex_domain.enums import OrderStatus
from tradex_domain.errors import OrderSubmissionUnknownError
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.protocols import BrokerAdapter, TradingCacheProtocol
from tradex_domain.value_objects import OrderId, Price, Quantity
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
        cap = available * self._max_fill_fraction
        capped = min(full, cap)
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

    def modify(self, order_id: OrderId, request: OrderRequest) -> None:
        """No-op for simulated fills — backtest orders fill immediately."""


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

    #: A submit can leave this process and be accepted by the venue, so a
    #: failure here is failed toward UNKNOWN unless the adapter proves the
    #: request never crossed. Declared on the class (not the instance) because
    #: it is a property of the source, not of one attempt.
    reaches_venue = True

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
