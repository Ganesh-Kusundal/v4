"""Correlation ID propagation across execution commands and events."""

from __future__ import annotations

from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import (
    BrokerOrderAcknowledged,
    BrokerOrderRequested,
    CancelRequested,
    OrderCancelled,
    OrderFilled,
    OrderPlaced,
    RiskDecision,
)
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.order_factory import create_order
from tradex_domain.value_objects import CorrelationId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.risk import RiskManager
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus


def _inst() -> Equity:
    return Equity.of("NSE", "RELIANCE")


def _req(cid: str = "corr-1") -> OrderRequest:
    return OrderRequest(
        instrument=_inst(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(Decimal("1")),
        price=Price(Decimal("100")),
        time_in_force=TimeInForce.DAY,
        correlation_id=CorrelationId(cid),
    )


class _FillSource:
    reaches_venue = False
    position_projection_owned = False

    def submit(self, request: OrderRequest):
        order = create_order(request, "ord-1", status=OrderStatus.FILLED)
        fill = Fill(
            order_id=order.order_id,
            instrument=request.instrument,
            side=request.side,
            quantity=request.quantity,
            price=request.price or Price(Decimal("100")),
        )
        return order, fill


class _AckOnlyFillSource:
    reaches_venue = False
    position_projection_owned = False

    def submit(self, request: OrderRequest):
        return create_order(request, "ack-1", status=OrderStatus.ACK), None


def _typed(events: list, cls):
    return [e for e in events if isinstance(e, cls)]


def test_submit_propagates_correlation_id_to_events_and_receipt() -> None:
    bus = ReactiveBus()
    events: list = []
    bus.subscribe(lambda e: events.append(e))
    engine = ExecutionEngine(
        bus,
        _FillSource(),
        risk_manager=RiskManager(max_order_value=Decimal("100000")),
        cache=TradingCache(),
        cash=Decimal("100000"),
    )
    appended: list = []
    orig_append = engine._append
    engine._append = lambda event: appended.append(event) or orig_append(event)

    cid = CorrelationId("corr-submit")
    receipt = engine.submit(_req("corr-submit"))

    assert receipt.correlation_id == cid
    assert receipt.status in {OrderStatus.FILLED, OrderStatus.ACK}

    seen = events + appended
    for cls in (
        BrokerOrderRequested,
        RiskDecision,
        OrderPlaced,
        BrokerOrderAcknowledged,
        OrderFilled,
    ):
        typed = _typed(seen, cls)
        assert typed, f"missing {cls.__name__}"
        assert all(e.correlation_id == cid for e in typed), cls.__name__

    filled = _typed(seen, OrderFilled)[0]
    assert filled.fill.correlation_id == cid
    engine.shutdown()


def test_cancel_propagates_correlation_id_to_events() -> None:
    bus = ReactiveBus()
    events: list = []
    bus.subscribe(lambda e: events.append(e))
    engine = ExecutionEngine(
        bus,
        _AckOnlyFillSource(),
        risk_manager=None,
        cache=TradingCache(),
        cash=Decimal("100000"),
    )
    appended: list = []
    orig_append = engine._append
    engine._append = lambda event: appended.append(event) or orig_append(event)

    submit = engine.submit(_req("corr-submit"))
    events.clear()
    appended.clear()

    cancel_cid = CorrelationId("corr-cancel")
    engine.cancel(submit.order_id, correlation_id=cancel_cid)

    cancel_req = _typed(appended, CancelRequested)
    cancelled = _typed(events, OrderCancelled)
    assert cancel_req and cancel_req[0].correlation_id == cancel_cid
    assert cancelled and cancelled[0].correlation_id == cancel_cid
    engine.shutdown()
