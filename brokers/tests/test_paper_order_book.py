"""Tests for PaperBroker order-book simulation (Phase 5.3)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from tradex_domain import Equity, OrderRequest, OrderSide, OrderStatus, OrderType, Price, Quantity
from tradex_domain.errors import OrderRejectedError

from tradex_brokers.paper.adapter import PaperBroker


def _session_clock() -> datetime:
    """A pinned in-session instant (Wed 2026-07-15 10:30 IST).

    ``PaperBroker``'s session gate refuses fills outside 09:15-15:30 IST, so a
    fill test that inherits the host clock passes in the morning and fails
    every evening.
    """
    return datetime(2026, 7, 15, 10, 30)


def _eq() -> Equity:
    return Equity.of("NSE", "RELIANCE")


class TestPaperOrderBook:
    """Order-book mode: multi-level matching, partial fills, price improvement."""

    def test_limit_buy_fills_against_ask(self) -> None:
        broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[(Price(Decimal("99.90")), Quantity(Decimal("100")))],
            asks=[(Price(Decimal("100.10")), Quantity(Decimal("50")))],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("30")),
            price=Price(Decimal("100.10")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.filled_quantity.value == Decimal("30")
        assert order.price.value == Decimal("100.10")

    def test_limit_buy_rests_when_price_not_met(self) -> None:
        broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[(Price(Decimal("99.90")), Quantity(Decimal("100")))],
            asks=[(Price(Decimal("100.50")), Quantity(Decimal("50")))],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("30")),
            price=Price(Decimal("100.00")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.ACK

    def test_partial_fill_across_levels(self) -> None:
        broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[
                (Price(Decimal("100.00")), Quantity(Decimal("20"))),
                (Price(Decimal("100.10")), Quantity(Decimal("30"))),
            ],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("40")),
            price=Price(Decimal("100.10")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.filled_quantity.value == Decimal("40")
        # M4 fix: order.price preserves the original limit price (100.10).
        # The weighted-average fill price is in avg_price_traded.
        # Weighted avg: (20*100 + 20*100.10) / 40 = 100.05
        assert order.price.value == Decimal("100.10")
        assert order.avg_price_traded is not None
        assert order.avg_price_traded.value == Decimal("100.05")

    def test_market_buy_walks_book(self) -> None:
        broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[
                (Price(Decimal("100.00")), Quantity(Decimal("10"))),
                (Price(Decimal("100.50")), Quantity(Decimal("10"))),
            ],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(Decimal("15")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.filled_quantity.value == Decimal("15")
        # (10*100 + 5*100.50) / 15 = 100.1666...
        assert order.price.value > Decimal("100.00")

    def test_set_depth_triggers_resting_order(self) -> None:
        broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
        eq = _eq()
        # Set initial depth with asks above the limit price
        broker.set_depth(
            eq,
            bids=[(Price(Decimal("99.00")), Quantity(Decimal("50")))],
            asks=[(Price(Decimal("101.00")), Quantity(Decimal("50")))],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("10")),
            price=Price(Decimal("100.00")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.ACK

        # Now set depth with asks below the limit — should trigger fill
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("99.90")), Quantity(Decimal("50")))],
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED

    def test_partial_fill_completes_when_more_depth_arrives(self) -> None:
        """A PARTIALLY_FILLED order is retried on later depth and completes.

        Regression: set_depth/set_quote only retried ACK orders, so a 20/50
        partial rested forever even after liquidity arrived; and the
        completion check compared the incremental fill against the TOTAL
        quantity, so a cumulative fill could never reach FILLED either.
        Cash/position must move by the incremental quantity only — the
        first 20 were already booked when the partial filled.
        """
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=True,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("100.00")), Quantity(Decimal("20")))],
        )
        req = OrderRequest(
            instrument=eq,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("50")),
            price=Price(Decimal("100.00")),
        )
        oid = broker.submit_order(req)
        order = broker.get_order(oid)
        assert order.status is OrderStatus.PARTIALLY_FILLED
        assert order.filled_quantity.value == Decimal("20")
        assert broker.get_account().balance.amount == Decimal("98000")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("20")

        # More liquidity arrives, but not enough to complete: cumulative 30/50.
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("100.00")), Quantity(Decimal("10")))],
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.PARTIALLY_FILLED
        assert order.filled_quantity.value == Decimal("30")
        assert broker.get_account().balance.amount == Decimal("97000")

        # Enough depth now: the resting partial completes cumulatively.
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("100.00")), Quantity(Decimal("100")))],
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.filled_quantity.value == Decimal("50")
        assert order.avg_price_traded is not None
        assert order.avg_price_traded.value == Decimal("100.00")
        # Cash/position booked exactly 50 x 100 in total — no double-count
        # of the earlier increments when the order completed.
        assert broker.get_account().balance.amount == Decimal("95000")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("50")
        assert positions[0].avg_price.value == Decimal("100.00")

    # -- Execution-price booking parity (reviewer scenario) ----------------
    # Buy 50 @ limit 100 against fills 20@98 + 30@99: economic debit is
    # 20*98 + 30*99 = 4930 and VWAP 98.60, however the fills arrive. The
    # stored order keeps the limit price (M4); cash/position must book the
    # execution prices, not the limit.

    def test_single_submit_multilevel_fill_books_execution_prices(self) -> None:
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=True,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[
                (Price(Decimal("98.00")), Quantity(Decimal("20"))),
                (Price(Decimal("99.00")), Quantity(Decimal("30"))),
            ],
        )
        oid = broker.submit_order(
            OrderRequest(
                instrument=eq,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("50")),
                price=Price(Decimal("100.00")),
            )
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.filled_quantity.value == Decimal("50")
        # M4: stored order price remains the limit; the VWAP is recorded apart.
        assert order.price.value == Decimal("100.00")
        assert order.avg_price_traded is not None
        assert order.avg_price_traded.value == Decimal("98.60")
        # Cash debits execution prices (4930), not limit x qty (5000).
        assert broker.get_account().balance.amount == Decimal("95070")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("50")
        assert positions[0].avg_price.value == Decimal("98.60")

    def test_split_arrival_fill_books_identical_cash_and_avg(self) -> None:
        """Same 20@98 + 30@99 fills arriving in two depths book identically
        to the single-submit case above (arrival-split must not matter)."""
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=True,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("98.00")), Quantity(Decimal("20")))],
        )
        oid = broker.submit_order(
            OrderRequest(
                instrument=eq,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("50")),
                price=Price(Decimal("100.00")),
            )
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.PARTIALLY_FILLED
        assert broker.get_account().balance.amount == Decimal("98040")

        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("99.00")), Quantity(Decimal("30")))],
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert order.avg_price_traded is not None
        assert order.avg_price_traded.value == Decimal("98.60")
        assert broker.get_account().balance.amount == Decimal("95070")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("50")
        assert positions[0].avg_price.value == Decimal("98.60")

    def test_quote_path_limit_buy_fills_at_quote_with_improvement(self) -> None:
        """Quote path mirrors FillModel: a marketable limit fills at the
        quote price when the quote improves on the limit (limit is a bound,
        not the fill price); with no quote seeded it still fills at limit
        (pinned by test_v3_port::test_submit_order_limit_fills_at_limit)."""
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=False,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_quote(eq, ltp=Price(Decimal("99.00")))
        oid = broker.submit_order(
            OrderRequest(
                instrument=eq,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("10")),
                price=Price(Decimal("100.00")),
            )
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert broker.get_account().balance.amount == Decimal("99010")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].avg_price.value == Decimal("99.00")

    def test_quote_path_limit_sell_fills_at_quote_with_improvement(self) -> None:
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=False,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_quote(eq, ltp=Price(Decimal("101.00")))
        oid = broker.submit_order(
            OrderRequest(
                instrument=eq,
                side=OrderSide.SELL,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("10")),
                price=Price(Decimal("100.00")),
            )
        )
        order = broker.get_order(oid)
        assert order.status is OrderStatus.FILLED
        assert broker.get_account().balance.amount == Decimal("101010")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("-10")
        assert positions[0].avg_price.value == Decimal("101.00")

    def test_fill_order_refuses_partially_filled_order(self) -> None:
        """_fill_order books the TOTAL quantity; on a PARTIALLY_FILLED order
        that would double-book the already-filled increment. It must refuse
        (OrderRejectedError — the gate idiom _attempt_fill absorbs) and
        leave cash/position/status untouched."""
        broker = PaperBroker(
            starting_cash=Decimal("100000"),
            auto_fill=True,
            order_book=True,
            clock=_session_clock,
        )
        eq = _eq()
        broker.set_depth(
            eq,
            bids=[],
            asks=[(Price(Decimal("98.00")), Quantity(Decimal("20")))],
        )
        oid = broker.submit_order(
            OrderRequest(
                instrument=eq,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("50")),
                price=Price(Decimal("100.00")),
            )
        )
        partial = broker.get_order(oid)
        assert partial.status is OrderStatus.PARTIALLY_FILLED

        with pytest.raises(OrderRejectedError):
            broker._fill_order(partial)

        order = broker.get_order(oid)
        assert order.status is OrderStatus.PARTIALLY_FILLED
        assert order.filled_quantity.value == Decimal("20")
        assert broker.get_account().balance.amount == Decimal("98040")
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("20")
