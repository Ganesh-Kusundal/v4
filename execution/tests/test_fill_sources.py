"""Tests for fill sources — BrokerFillSource, PaperFillSource, SimulatedFillSource."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, ProductType, TimeInForce
from tradex_domain.errors import CapabilityNotSupportedError
from tradex_domain.execution import BracketOrderRequest, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price, Quantity
from tradex_execution.fill_sources import (
    BrokerFillSource,
    PaperFillSource,
    SimulatedFillSource,
)

_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)


def _make_request(
    price: Decimal | None = None,
    quantity: Decimal = Decimal("10"),
) -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT if price else OrderType.MARKET,
        quantity=Quantity(value=quantity),
        price=Price(value=price) if price else None,
        time_in_force=TimeInForce.DAY,
        product_type=ProductType.INTRADAY,

        reference_timestamp=_TS,
    )


class TestSimulatedFillSource:
    """SimulatedFillSource fills at request price; rejects price-less orders."""

    def test_fill_at_limit_price(self) -> None:
        fill_source = SimulatedFillSource()
        req = _make_request(price=Decimal("2500.00"))
        order, fill = fill_source.submit(req)
        assert order.status == OrderStatus.ACK
        assert fill is not None
        assert fill.price.value == Decimal("2500.00")

    def test_price_less_market_order_raises(self) -> None:
        """A zero-priced fill silently corrupts P&L (avg_price=0) and breaks
        FeeCalculator — SimulatedFillSource must fail loudly instead."""
        fill_source = SimulatedFillSource()
        req = _make_request()  # MARKET, no price
        with pytest.raises(ValueError, match="without a positive price"):
            fill_source.submit(req)

    def test_fill_uses_trigger_price_as_fallback(self) -> None:
        fill_source = SimulatedFillSource()
        req = OrderRequest(
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("10")),
            price=None,
            trigger_price=Price(value=Decimal("100.50")),
            time_in_force=TimeInForce.DAY,
            product_type=ProductType.INTRADAY,

            reference_timestamp=_TS,
        )
        order, fill = fill_source.submit(req)
        assert fill is not None
        assert fill.price.value == Decimal("100.50")


class TestPaperFillSource:
    """PaperFillSource fills at LTP, request price, or nominal."""

    def test_price_less_market_order_raises(self) -> None:
        """PaperFillSource must reject price-less MARKET orders just like
        SimulatedFillSource — a zero-priced fill corrupts P&L."""
        fill_source = PaperFillSource()
        req = _make_request()  # MARKET, no price
        with pytest.raises(ValueError, match="without a positive price"):
            fill_source.submit(req)

    def test_fill_at_request_price(self) -> None:
        fill_source = PaperFillSource()
        req = _make_request(price=Decimal("3000.00"))
        order, fill = fill_source.submit(req)
        assert fill is not None
        assert fill.price.value == Decimal("3000.00")


class TestBrokerFillSource:
    """BrokerFillSource delegates to broker adapter's submit_order."""

    def test_concurrent_submits_are_serialized_so_the_latch_is_per_attempt(self) -> None:
        """The submission-boundary latch is instance state the engine reads
        after a failed submit. Two concurrent submits interleaving the latch
        can make an unknown-outcome failure read as a plain rejection (or
        vice versa). Submits must therefore not overlap inside the broker.
        """
        import threading
        import time

        entered_a = threading.Event()
        release_a = threading.Event()
        entered_b = threading.Event()
        calls: list[str] = []

        class _Broker:
            def submit_order(self, request):  # noqa: ANN001 - stub shape
                tag = request.correlation_id.value if request.correlation_id else "?"
                calls.append(f"enter:{tag}")
                if tag == "a":
                    entered_a.set()
                    assert release_a.wait(timeout=5)
                else:
                    entered_b.set()
                calls.append(f"exit:{tag}")
                return f"oid-{tag}"

        from dataclasses import replace as _replace

        from tradex_domain.value_objects import CorrelationId

        fill_source = BrokerFillSource(_Broker())  # type: ignore[arg-type]
        req_a = _replace(
            _make_request(price=Decimal("2500.00")), correlation_id=CorrelationId("a")
        )
        req_b = _replace(
            _make_request(price=Decimal("2500.00")), correlation_id=CorrelationId("b")
        )

        def _run(req) -> None:  # noqa: ANN001
            try:
                fill_source.submit(req)
            except Exception:
                pass

        thread_a = threading.Thread(target=_run, args=(req_a,), daemon=True)
        thread_b = threading.Thread(target=_run, args=(req_b,), daemon=True)
        thread_a.start()
        assert entered_a.wait(timeout=5)
        thread_b.start()
        time.sleep(0.3)
        # B must still be waiting: entering the broker now would interleave
        # the latch with A's in-flight attempt.
        assert not entered_b.is_set(), f"submits overlapped: {calls}"
        release_a.set()
        thread_a.join(timeout=5)
        thread_b.join(timeout=5)
        assert calls[0] == "enter:a" and calls[1] == "exit:a", calls

    def test_calls_submit_order(self) -> None:
        mock_broker = MagicMock()
        mock_broker.submit_order.return_value = "order-123"
        fill_source = BrokerFillSource(mock_broker)

        req = _make_request(price=Decimal("2500.00"))
        order, fill = fill_source.submit(req)

        mock_broker.submit_order.assert_called_once_with(req)
        assert order.status == OrderStatus.ACK
        assert fill is None

    def test_does_not_call_place_order(self) -> None:
        """BrokerFillSource must NOT call place_order (old bug)."""
        mock_broker = MagicMock()
        mock_broker.submit_order.return_value = "order-123"
        fill_source = BrokerFillSource(mock_broker)

        req = _make_request(price=Decimal("2500.00"))
        fill_source.submit(req)

        mock_broker.place_order.assert_not_called()

    def test_broker_without_submit_order_fails_loudly(self) -> None:
        """submit_order is a BrokerAdapter protocol member (defaulted on
        BaseBroker) — a broker missing it is a protocol violation and must
        fail loudly, not silently produce an undispatched ACK order."""
        plain_broker = object()  # no submit_order method
        fill_source = BrokerFillSource(plain_broker)  # type: ignore[arg-type]

        req = _make_request(price=Decimal("2500.00"))
        with pytest.raises(AttributeError, match="submit_order"):
            fill_source.submit(req)

    def test_bracket_request_calls_submit_super_order(self) -> None:
        """A BracketOrderRequest must hit the broker's super-order endpoint,
        never the plain submit_order (a bracket submitted as a bare entry
        would silently lose its protective legs)."""
        mock_broker = MagicMock()
        mock_broker.submit_super_order.return_value = "super-1"
        fill_source = BrokerFillSource(mock_broker)

        req = BracketOrderRequest(
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("2500.00")),
            stop_loss_price=Price(value=Decimal("2450.00")),
            target_price=Price(value=Decimal("2600.00")),
            time_in_force=TimeInForce.DAY,

            reference_timestamp=_TS,
        )
        order, fill = fill_source.submit(req)

        mock_broker.submit_super_order.assert_called_once_with(req)
        mock_broker.submit_order.assert_not_called()
        assert order.status == OrderStatus.ACK
        assert order.order_id.value == "super-1"
        assert fill is None

    def test_bracket_request_rejected_when_broker_lacks_super_orders(self) -> None:
        """A broker with no super-order endpoint must fail loudly, not degrade
        to an unprotected entry submission. submit_super_order is a protocol
        member (BaseBroker gates it on ``supports_super_order``), so a broker
        genuinely missing the method is a protocol violation: AttributeError.
        """
        mock_broker = MagicMock()
        del mock_broker.submit_super_order  # broker without the method
        fill_source = BrokerFillSource(mock_broker)

        req = BracketOrderRequest(
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("2500.00")),
            stop_loss_price=Price(value=Decimal("2450.00")),
            target_price=Price(value=Decimal("2600.00")),
            time_in_force=TimeInForce.DAY,

            reference_timestamp=_TS,
        )
        with pytest.raises(AttributeError, match="submit_super_order"):
            fill_source.submit(req)
        mock_broker.submit_order.assert_not_called()

    def test_bracket_modify_calls_submit_super_order_sibling(self) -> None:
        """Modifying a bracket must reach modify_super_order — sending the
        composite id to the plain modify endpoint would drop its legs."""
        mock_broker = MagicMock()
        fill_source = BrokerFillSource(mock_broker)
        req = BracketOrderRequest(
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("2500.00")),
            stop_loss_price=Price(value=Decimal("2450.00")),
            target_price=Price(value=Decimal("2600.00")),
            time_in_force=TimeInForce.DAY,

            reference_timestamp=_TS,
        )
        oid = OrderId(value="super-1")
        fill_source.modify(oid, req)

        mock_broker.modify_super_order.assert_called_once_with(oid, req)
        mock_broker.modify_order.assert_not_called()

    def test_bracket_modify_plain_order_uses_plain_endpoint(self) -> None:
        """A non-bracket modification keeps using modify_order."""
        mock_broker = MagicMock()
        fill_source = BrokerFillSource(mock_broker)
        req = _make_request(price=Decimal("2500.00"))
        oid = OrderId(value="o-1")
        fill_source.modify(oid, req)

        mock_broker.modify_order.assert_called_once_with(oid, req)

    def test_broker_cancel_super_order(self) -> None:
        """cancel_super_order delegates to the broker's super endpoint."""
        mock_broker = MagicMock()
        fill_source = BrokerFillSource(mock_broker)
        oid = OrderId(value="super-1")
        fill_source.cancel_super_order(oid)

        mock_broker.cancel_super_order.assert_called_once_with(oid)

    def test_broker_cancel_super_order_fails_loudly_without_endpoint(self) -> None:
        """A broker without super-order cancellation must raise, never fall
        back to a plain cancel on the composite id. cancel_super_order is a
        protocol member (BaseBroker gates it on ``supports_super_order``), so
        a mock missing the method surfaces the protocol violation directly.
        """
        mock_broker = MagicMock()
        del mock_broker.cancel_super_order
        fill_source = BrokerFillSource(mock_broker)

        with pytest.raises(AttributeError, match="cancel_super_order"):
            fill_source.cancel_super_order(OrderId(value="super-1"))
        mock_broker.cancel_order.assert_not_called()


@pytest.mark.parametrize("leg", [
    {"stop_loss_price": Price(Decimal("95"))},
    {"trailing_jump": Price(Decimal("2"))},
])
def test_live_refuses_a_protection_the_venue_cannot_carry(leg) -> None:
    broker = MagicMock()
    source = BrokerFillSource(broker)
    request = replace(_make_request(price=Decimal("100")), **leg)
    with pytest.raises(CapabilityNotSupportedError):
        source.submit(request)
    broker.submit_order.assert_not_called()
    broker.submit_super_order.assert_not_called()
    assert source.submission_boundary_crossed is False
