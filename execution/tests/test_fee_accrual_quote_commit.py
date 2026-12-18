"""The capped-brokerage accrual must advance only for fills that land.

``FeeProcessor.compute_fee`` used to quote *and* advance the per-order
accrual in one step, at call sites that run before the fill is known to
apply: on the inbound door before the dedup check and before the durable
append, on the sync door before the affordability proof and append. A
re-delivered duplicate therefore consumed the ₹20 cap headroom it never
used (accrued 15 → 20, then skipped), and a genuine next partial was
undercharged against a cap already spent on paper.

The split: quote pure against the current accrual, commit the advance
only after the durable append and booking. These tests pin all three
failure shapes — duplicate skip, append-failure retry, and the sync
door — plus the sequential partials that must keep charging exactly as
before.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderFilled, OrderPlaced
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")
_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
OID = OrderId("o1")


def _fill(fill_id: str) -> Fill:
    """5 @ 10000: brokerage ₹15 uncapped, so the ₹20 cap binds on partial 2."""
    return Fill(
        order_id=OID,
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal("5")),
        price=Price(value=Decimal("10000")),
        fill_id=fill_id,
    )


def _seed_order(engine: ExecutionEngine) -> None:
    engine.cache.update_order(
        Order(
            order_id=OID,
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("10000")),
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.ACK,
        )
    )


def _engine(store: InMemoryEventStore) -> ExecutionEngine:
    return ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        cash=Decimal("1000000"),
        fee_calculator=FeeCalculator(),
    )


def test_accrued_read_surface_is_a_copy_not_the_live_dict() -> None:
    """Mutating the returned accrual dict must not reset the ₹20 cap.

    `engine.accrued` re-exported the FeeProcessor's live dict, so any
    holder could zero an entry mid-order and double-charge later partials
    against a cap that looked unspent.
    """
    store = InMemoryEventStore()
    engine = _engine(store)
    try:
        _seed_order(engine)
        engine._apply_fill(OrderFilled(fill=_fill("f1")))  # noqa: SLF001
        assert engine.accrued.get(OID.value) == Decimal("15")

        snapshot = engine.accrued
        snapshot[OID.value] = Decimal("0")
        snapshot["injected"] = Decimal("999")

        assert engine.accrued.get(OID.value) == Decimal("15")
        assert "injected" not in engine.accrued
    finally:
        engine.shutdown()


def test_duplicate_inbound_fill_does_not_advance_accrual() -> None:
    store = InMemoryEventStore()
    engine = _engine(store)
    try:
        _seed_order(engine)

        engine._apply_fill(OrderFilled(fill=_fill("f1")))  # noqa: SLF001
        assert engine.accrued.get(OID.value, Decimal("0")) == Decimal("15")

        # Same venue fill re-delivered: skipped as a duplicate, and the
        # skip must leave the accrual exactly where the first landing put it.
        engine._apply_fill(OrderFilled(fill=_fill("f1")))  # noqa: SLF001
        assert engine.accrued.get(OID.value, Decimal("0")) == Decimal("15"), (
            "a skipped duplicate consumed cap headroom it never used"
        )

        # The genuine second partial is charged the remaining headroom (5),
        # landing the accrual on the cap — not on a cap spent by the retry.
        engine._apply_fill(OrderFilled(fill=_fill("f2")))  # noqa: SLF001
        assert engine.accrued.get(OID.value, Decimal("0")) == Decimal("20")
        assert engine.cache.all_positions()[0].quantity.value == Decimal("10")
    finally:
        engine.shutdown()


def test_append_failed_inbound_fill_advances_accrual_only_on_retry() -> None:
    store = InMemoryEventStore()
    engine = _engine(store)
    try:
        _seed_order(engine)
        state = {"failing": True}
        original = store.append

        def flaky(event):  # type: ignore[no-untyped-def]
            if state["failing"] and type(event).__name__ == "OrderFilled":
                raise RuntimeError("disk full")
            return original(event)

        store.append = flaky  # type: ignore[method-assign]

        engine._apply_fill(OrderFilled(fill=_fill("f1")))  # noqa: SLF001
        assert engine.cache.all_positions() == []
        assert engine.accrued.get(OID.value, Decimal("0")) == Decimal("0"), (
            "a fill that never reached the log advanced the accrual"
        )

        state["failing"] = False
        engine._apply_fill(OrderFilled(fill=_fill("f1")))  # noqa: SLF001

        assert engine.accrued.get(OID.value, Decimal("0")) == Decimal("15"), (
            "the retried fill must count exactly once, not once per attempt"
        )
        assert engine.cache.all_positions()[0].quantity.value == Decimal("5")
    finally:
        engine.shutdown()


def test_sync_fill_that_fails_to_append_leaves_no_accrual() -> None:
    store = InMemoryEventStore()
    engine = _engine(store)
    try:
        state = {"failing": True}
        original = store.append

        def flaky(event):  # type: ignore[no-untyped-def]
            if state["failing"] and type(event).__name__ == "OrderFilled":
                raise RuntimeError("disk full")
            return original(event)

        store.append = flaky  # type: ignore[method-assign]

        with pytest.raises(RuntimeError, match="not durable"):
            engine.submit(
                OrderRequest(
                    instrument=INSTRUMENT,
                    side=OrderSide.BUY,
                    quantity=Quantity(value=Decimal("5")),
                    order_type=OrderType.MARKET,
                    price=Price(value=Decimal("10000")),
                    reference_timestamp=_TS,
                )
            )

        placed = [
            e.order
            for e in store.replay("orders")
            if isinstance(e, OrderPlaced)
        ]
        assert placed, "the sync fill never reached a durable append"
        oid = placed[-1].order_id.value
        assert engine.accrued.get(oid, Decimal("0")) == Decimal("0"), (
            "the sync door advanced the accrual for a fill that did not land"
        )
        assert engine.cache.all_positions() == []
    finally:
        engine.shutdown()
