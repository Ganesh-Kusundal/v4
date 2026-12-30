"""Inbound fills: a retry must survive a failed write, and fees are recorded.

Two ordering defects this pins:

1. The dedup fingerprint was committed *before* the durable write, so a failed
   write made the venue's identical retry look like a duplicate forever — the
   fill was never applied and never durable.
2. ``_apply_fill`` recomputed the fee, so a replayed event was charged at
   today's rate rather than the amount actually recorded on it.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from unittest.mock import MagicMock

from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderFilled
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.order_factory import create_order
from tradex_domain.value_objects import OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.risk import RiskManager
from tradex_execution.trading_cache import TradingCache

INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _bus() -> MagicMock:
    bus = MagicMock()
    bus.of_type.return_value.pipe.return_value.subscribe = MagicMock()
    return bus


def _fill(fill_id: str = "venue-1", qty: str = "10") -> Fill:
    return Fill(
        order_id=OrderId("o1"),
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal("100")),
        fill_id=fill_id,
    )


def _engine(store: InMemoryEventStore, **kw) -> ExecutionEngine:
    return ExecutionEngine(
        bus=_bus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        cash=Decimal("100000"),
        fee_calculator=FeeCalculator(),
        require_durable_events=True,
        **kw,
    )


def test_a_retry_after_a_failed_write_is_still_applied() -> None:
    """A failed write must not poison the venue's retry."""
    store = InMemoryEventStore()
    engine = _engine(store)
    original = store.append
    state = {"failed": False}

    def flaky(event):
        if type(event).__name__ == "OrderFilled" and not state["failed"]:
            state["failed"] = True
            raise RuntimeError("disk full")
        return original(event)

    store.append = flaky  # type: ignore[method-assign]

    engine._apply_fill(OrderFilled(fill=_fill()))  # noqa: SLF001
    assert engine.cache.all_positions() == [], "the first write failed"

    engine._apply_fill(OrderFilled(fill=_fill()))  # noqa: SLF001 - venue retry

    assert engine.cache.all_positions(), (
        "the retry was swallowed as a duplicate; the fingerprint was recorded "
        "before the durable write succeeded"
    )
    position = engine.cache.all_positions()[0]
    assert position.quantity.value == Decimal("10")
    assert engine.cash_snapshot().cash < Decimal("100000"), (
        "the retried fill must actually move cash"
    )


def test_a_persisted_fill_still_dedups_on_republish() -> None:
    """The dedup contract itself must survive the reordering."""
    store = InMemoryEventStore()
    engine = _engine(store)

    engine._apply_fill(OrderFilled(fill=_fill()))  # noqa: SLF001
    engine._apply_fill(OrderFilled(fill=_fill()))  # noqa: SLF001 - republish

    assert engine.cache.all_positions()[0].quantity.value == Decimal("10"), (
        "a re-published fill must not double-apply"
    )


def test_the_recorded_fee_is_applied_not_recomputed() -> None:
    """A replayed event is charged what it says it was charged."""
    store = InMemoryEventStore()
    engine = _engine(store)

    engine._apply_fill(  # noqa: SLF001
        OrderFilled(fill=_fill(), fee_amount=Decimal("20")),
    )

    assert engine.cash_snapshot().total_fees == Decimal("20"), (
        "the recorded fee was replaced by a recomputed one"
    )
    # And the same figure must be what the log now holds.
    persisted = [e for e in store.replay("orders") if isinstance(e, OrderFilled)]
    assert persisted[-1].fee_amount == Decimal("20")


def test_a_fill_without_a_recorded_fee_still_computes_one() -> None:
    """Live fills with no recorded fee fall back to the calculator."""
    store = InMemoryEventStore()
    engine = _engine(store)

    engine._apply_fill(OrderFilled(fill=_fill()))  # noqa: SLF001

    assert engine.cash_snapshot().total_fees > Decimal("0"), (
        "a live fill with no recorded fee must still be charged"
    )


def _held_long_with_a_working_close(store=None):
    """Long 10, and a venue-working SELL 10 for all of it."""
    engine = _engine(store or InMemoryEventStore())
    engine._apply_fill(OrderFilled(fill=_fill("buy")))  # noqa: SLF001
    close = OrderRequest(
        instrument=INSTRUMENT, side=OrderSide.SELL, order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")), price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
    )
    engine.cache.update_order(create_order(close, "c1", status=OrderStatus.ACK))
    risk = RiskManager(positions_provider=engine.cache.all_positions)
    risk.set_orders_provider(engine.cache.all_orders)
    fill = replace(_fill("sell"), order_id=OrderId("c1"), side=OrderSide.SELL)
    return engine, risk, close, fill


def test_a_second_close_is_never_proven_around_the_booking_of_the_first() -> None:
    """The order may not read FILLED while its shares still read as held."""
    engine, risk, close, fill = _held_long_with_a_working_close()
    proofs = []
    for name in ("update_position", "update_order"):
        write = getattr(engine.cache, name)

        def spied(value, write=write):
            proofs.append(risk._is_proven_reduction(close))  # noqa: SLF001
            write(value)
            proofs.append(risk._is_proven_reduction(close))  # noqa: SLF001

        setattr(engine.cache, name, spied)

    engine._apply_fill(OrderFilled(fill=fill))  # noqa: SLF001

    assert len(proofs) >= 4 and not any(proofs)
    assert engine.cache.get_order("c1").status is OrderStatus.FILLED
    assert engine.cache.get_position(INSTRUMENT).quantity.value == 0


def test_a_fill_that_is_not_durable_or_is_a_duplicate_books_nothing() -> None:
    store = InMemoryEventStore()
    engine, _, _, fill = _held_long_with_a_working_close(store)
    append = store.append

    def full(event):
        raise RuntimeError("disk full")

    before = engine.cash_snapshot()
    store.append = full  # type: ignore[method-assign]
    engine._apply_fill(OrderFilled(fill=fill))  # noqa: SLF001
    store.append = append  # type: ignore[method-assign]
    engine._record_applied_fill = lambda _fill: True  # type: ignore[method-assign]
    engine._apply_fill(OrderFilled(fill=fill))  # noqa: SLF001

    assert engine.cache.get_position(INSTRUMENT).quantity.value == 10
    assert engine.cache.get_order("c1").status is OrderStatus.ACK
    assert engine.cash_snapshot() == before
