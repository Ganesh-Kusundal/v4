"""Reactive cash snapshot contract."""

from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_reactive.bus import ReactiveBus

_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _request(side: OrderSide) -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=side,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("2")),
        price=Price(value=Decimal("100")),

        reference_timestamp=_TS,
    )


def test_first_restore_preserves_total_fees() -> None:
    """A first restore (no ledger yet) must keep the folded fee total.

    Production restart is always this shape: the engine is built without
    ``cash=`` and recovery restores the folded balance *and* fee total
    into a manager holding no ledger. Creating the ledger with only the
    cash figure silently dropped the fees to zero.
    """
    engine = ExecutionEngine(ReactiveBus(), SimulatedFillSource())
    try:
        engine.restore_cash(Decimal("500"), Decimal("123"))
        snapshot = engine.cash_snapshot()
        assert snapshot.cash == Decimal("500")
        assert snapshot.total_fees == Decimal("123")
    finally:
        engine.shutdown()


def test_cash_snapshot_debits_buys_and_credits_sells() -> None:
    engine = ExecutionEngine(
        ReactiveBus(),
        SimulatedFillSource(),
        cash=Decimal("1000"),
    )
    try:
        engine.submit(_request(OrderSide.BUY))
        assert engine.cash_snapshot().cash == Decimal("800")
        engine.submit(_request(OrderSide.SELL))
        assert engine.cash_snapshot().cash == Decimal("1000")
    finally:
        engine.shutdown()
