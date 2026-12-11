"""R11: a sync fill refused for cash ends REJECTED (durable); the cash gate counts pending buys and fees."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderPlaced, OrderRejected
from tradex_domain.execution import Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore, recover_trading_cache
from tradex_execution.risk import RiskManager
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INST = Equity.of("NSE", "RELIANCE")
TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
NOTIONAL = Decimal("1000")


def _buy(cid: str = "c1") -> OrderRequest:
    return OrderRequest(
        instrument=INST, side=OrderSide.BUY, quantity=Quantity(Decimal("10")),
        order_type=OrderType.MARKET, price=Price(Decimal("100")),
        correlation_id=CorrelationId(cid), reference_timestamp=TS,
    )


def _engine(cash: Decimal, store, risk: RiskManager | None = None) -> ExecutionEngine:
    return ExecutionEngine(
        bus=ReactiveBus(), fill_source=SimulatedFillSource(), cache=TradingCache(),
        event_store=store, cash=cash, fee_calculator=FeeCalculator(), risk_manager=risk,
    )


def test_cash_refused_sync_fill_ends_rejected_with_a_durable_event() -> None:
    store = InMemoryEventStore()
    engine = _engine(NOTIONAL, store)  # notional affordable, notional + fee not
    try:
        with pytest.raises(ValueError, match="insufficient buying power"):
            engine.submit(_buy())
        orders = engine.cache.all_orders()
        assert [o.status for o in orders] == [OrderStatus.REJECTED]
        events = list(store.replay("orders"))
        placed = [e for e in events if isinstance(e, OrderPlaced)]
        rejected = [e for e in events if isinstance(e, OrderRejected)]
        assert len(placed) == 1 and len(rejected) == 1
        assert rejected[0].order.order_id == placed[0].order.order_id
        assert rejected[0].order.status is OrderStatus.REJECTED
    finally:
        engine.shutdown()
    recovered = TradingCache()
    recover_trading_cache(store, recovered)
    assert [o.status for o in recovered.all_orders()] == [OrderStatus.REJECTED]


def test_cash_refused_append_failure_releases_key_and_preserves_error() -> None:
    """R11 failure path: REJECTED append fails -> original error, key released.

    Before the fix the cache was flipped to REJECTED before the append, so
    a failed append (a) masked FillCashRefused with RuntimeError and
    (b) stranded the idempotency reservation before the caller's release
    could run.
    """
    from tradex_domain.events import DomainEvent as _DE

    class _FailRejected(InMemoryEventStore):
        def append(self, event: _DE) -> int:
            if isinstance(event, OrderRejected):
                raise RuntimeError("disk full")
            return super().append(event)

    from tradex_execution.idempotency import MemoryIdempotencyGuard

    guard = MemoryIdempotencyGuard()
    engine = ExecutionEngine(
        bus=ReactiveBus(), fill_source=SimulatedFillSource(), cache=TradingCache(),
        event_store=_FailRejected(), cash=NOTIONAL, fee_calculator=FeeCalculator(),
        idempotency_guard=guard,
    )
    try:
        with pytest.raises(ValueError, match="insufficient buying power"):
            engine.submit(_buy())
        # Key handed back: a retry is not answered idempotency_in_flight.
        assert guard.check_and_reserve(CorrelationId("c1")) is None
    finally:
        engine.shutdown()


def test_advance_resting_cash_refusal_ends_rejected() -> None:
    """R11: a resting remainder refused for cash gets a durable terminal REJECTED."""

    store = InMemoryEventStore()
    engine = _engine(Decimal("100000"), store)
    try:
        receipt = engine.submit(_buy("rest-1"))  # fills immediately at 1000; cash now 98999-ish
        assert receipt.status is OrderStatus.FILLED
        # Drain cash so the resting advance cannot pay, then rest an order:
        # simpler — construct via a fresh engine whose source rests.
        engine.shutdown()
    finally:
        pass
    # Direct resting path with a source that returns a too-expensive fill.

    class _Resting:
        reaches_venue = False
        position_projection_owned = False

        def submit(self, request):
            from tradex_execution.fill_sources import make_order

            return make_order(request, status=OrderStatus.ACK), None

        def cancel(self, order_id):  # noqa: ARG002
            return None

        def advance(self, order_id, *, reference_timestamp, price):
            from tradex_domain.execution import Fill as _Fill

            order = engine2.cache.get_order(order_id.value)
            return _Fill(
                order_id=order_id, instrument=INST, side=OrderSide.BUY,
                quantity=Quantity(Decimal("10")), price=Price(Decimal("100")),
                product_type=order.product_type,
            )

    engine2 = ExecutionEngine(
        bus=ReactiveBus(), fill_source=_Resting(), cache=TradingCache(),
        event_store=store, cash=Decimal("500"), fee_calculator=FeeCalculator(),
    )
    try:
        engine2.submit(_buy("rest-2"))
        resting = engine2.cache.all_orders()[0]
        assert resting.status is OrderStatus.ACK
        result = engine2.advance_resting(
            resting.order_id, reference_timestamp=TS, price=Price(Decimal("100")),
        )
        assert result is not None and result.status is OrderStatus.REJECTED, result
        rejected = [e for e in store.replay("orders") if isinstance(e, OrderRejected)]
        assert rejected and rejected[-1].order.order_id == resting.order_id
    finally:
        engine2.shutdown()


def _pending_buy() -> Order:
    return Order(
        order_id=OrderId("p1"), instrument=INST, side=OrderSide.BUY,
        order_type=OrderType.LIMIT, quantity=Quantity(Decimal("10")),
        price=Price(Decimal("100")), time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK, correlation_id=CorrelationId("other"),
    )


def test_cash_gate_counts_pending_buy_commitments() -> None:
    rm = RiskManager(orders_provider=lambda: [_pending_buy()])
    rm.bind_cash_provider(lambda: Decimal("1500"))
    assert rm.check(_buy()) is False  # 1000 pending + 1000 incoming > 1500
    assert rm._last_deny_reason == "insufficient_cash"
    control = RiskManager(orders_provider=lambda: [])
    control.bind_cash_provider(lambda: Decimal("1500"))
    assert control.check(_buy()) is True


def test_cash_gate_counts_a_quoted_fee() -> None:
    rm = RiskManager()
    rm.bind_cash_provider(lambda: NOTIONAL)
    assert rm.check(_buy()) is True  # no fee quoter: notional alone fits
    rm = RiskManager()
    rm.bind_cash_provider(lambda: NOTIONAL)
    rm.bind_fee_quoter(lambda req, price: Decimal("5"))
    assert rm.check(_buy()) is False
    assert rm._last_deny_reason == "insufficient_cash"


def test_engine_wires_its_fee_calculator_into_the_gate() -> None:
    rm = RiskManager()
    engine = _engine(NOTIONAL, InMemoryEventStore(), risk=rm)
    try:
        rm.bind_cash_provider(lambda: engine.cash_snapshot().cash)
        receipt = engine.submit(_buy())
        assert receipt.status is OrderStatus.REJECTED
        assert rm._last_deny_reason == "insufficient_cash"
    finally:
        engine.shutdown()
