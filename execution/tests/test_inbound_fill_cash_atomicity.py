"""Inbound-fill cash semantics — the recorded-``Fill`` door (AC-2, MP-4).

``ExecutionEngine._apply_fill`` handles a ``Fill`` arriving on the event bus:
the durable order store's replay and mirror path, a broker's async order
stream, and the only door a backtest fed a recorded ``Fill`` tape uses
(``BacktestEngine.run`` publishes each tape entry as ``OrderFilled``).

The contract has two separate facts, and this file pins both:

* **Local placement is refused when unaffordable.** The synchronous door
  proves affordability before booking and refuses an order the account cannot
  pay for (covered in ``test_seeded_ledger_cash_floor.py`` and the direct
  ``CashLedger`` tests).
* **A venue-confirmed fill is adopted even when deemed unaffordable (MP-4).**
  Once the venue reports a fill it is history: the position books, the cash
  ledger moves into overdraft, the fill is journaled once, and the engine
  flags the event with ``ErrorOccurred`` and a HIGH ``DriftItem``. A fill the
  book can pay for takes the ordinary path and publishes neither flag.

Affordability is still proved before booking when the account can pay. If that
proof is removed, the inner debit guard raises after the position booked and
the fill is left half-applied — the negative control below demonstrates that.
Re-delivery of the same fill is idempotent through the fill fingerprint,
including on the adopted path.
"""

from __future__ import annotations

from decimal import Decimal
from typing import NamedTuple

import pytest
from tradex_domain.enums import OrderSide, OrderStatus
from tradex_domain.events import ErrorOccurred, OrderFilled
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price, Quantity
from tradex_execution.cash_ledger import CashLedger
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.reconciliation import DriftItem, DriftSeverity
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")

#: Notional of the standard 10-share fill, so a test can set capital to
#: "exactly the trade" without repeating the multiplication.
NOTIONAL = Decimal("1000")


def _fill(
    side: OrderSide = OrderSide.BUY,
    qty: str = "10",
    price: str = "100",
    order_id: str = "o1",
    fill_id: str | None = None,
) -> OrderFilled:
    """One ``OrderFilled`` event. No recorded fee, so the engine charges one."""
    return OrderFilled(
        fill=Fill(
            order_id=OrderId(order_id),
            instrument=INSTRUMENT,
            side=side,
            quantity=Quantity(value=Decimal(qty)),
            price=Price(value=Decimal(price)),
            fill_id=fill_id,
        ),
    )


def _fee(side: OrderSide = OrderSide.BUY, qty: str = "10", price: str = "100") -> Decimal:
    """The fee the engine will quote for the matching fill."""
    return FeeCalculator().calculate(
        Fill(
            order_id=OrderId("probe"),
            instrument=INSTRUMENT,
            side=side,
            quantity=Quantity(value=Decimal(qty)),
            price=Price(value=Decimal(price)),
        ),
    ).amount


def _engine(
    cash: str,
    *,
    store: InMemoryEventStore | None = None,
    bus: ReactiveBus | None = None,
) -> ExecutionEngine:
    """An engine with its ledger armed: an opening balance, floor enforced."""
    return ExecutionEngine(
        bus=bus if bus is not None else ReactiveBus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        cash=Decimal(cash),
        allow_negative_cash=False,
        fee_calculator=FeeCalculator(),
    )


def _logged_fills(store: InMemoryEventStore) -> list[OrderFilled]:
    return [e for e in store.replay("orders") if isinstance(e, OrderFilled)]


class _State(NamedTuple):
    """The two books plus the log, so idempotence is compared in full."""

    positions: tuple[tuple[str, str, str], ...]
    cash: Decimal
    total_fees: Decimal
    logged: int

    @classmethod
    def of(cls, engine: ExecutionEngine, store: InMemoryEventStore) -> _State:
        return cls(
            positions=tuple(
                (
                    str(p.instrument),
                    str(p.quantity.value),
                    str(p.avg_price.value),
                )
                for p in engine.cache.all_positions()
            ),
            cash=engine.cash_snapshot().cash,
            total_fees=engine.cash_snapshot().total_fees,
            logged=len(_logged_fills(store)),
        )


class TestUnaffordableInboundFillIsAdopted:
    """Control 1: a venue-confirmed fill is booked, journaled and flagged."""

    def test_adoption_books_debits_logs_and_flags(self) -> None:
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _engine("500", store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            engine._apply_fill(_fill())  # noqa: SLF001

            fee = _fee()
            assert fee > Decimal("0"), "no fee means the adoption flag proves less"
            positions = engine.cache.all_positions()
            assert len(positions) == 1
            assert positions[0].quantity.value == Decimal("10")
            snapshot = engine.cash_snapshot()
            assert snapshot.cash == Decimal("500") - NOTIONAL - fee
            assert snapshot.cash < Decimal("0"), (
                "the adopted venue fill must move cash into overdraft, not vanish"
            )
            assert snapshot.total_fees == fee

            logged = _logged_fills(store)
            assert len(logged) == 1, "the adopted fill must be journaled exactly once"
            assert logged[0].fill.order_id == OrderId("o1")
            assert logged[0].fee_amount == fee

            assert len(errors) == 1
            assert isinstance(errors[0].error, ValueError)
            assert "unaffordable_venue_fill=o1" in str(errors[0].error)
            assert "insufficient buying power" in str(errors[0].error)

            assert len(drifts) == 1
            drift = drifts[0]
            assert drift.kind == "unaffordable_venue_fill"
            assert drift.key == "unaffordable_venue_fill=o1"
            assert drift.severity is DriftSeverity.HIGH
        finally:
            engine.shutdown()

    def test_the_order_is_advanced_by_adoption(self) -> None:
        """The venue's fill advances the OMS order to FILLED."""
        store = InMemoryEventStore()
        engine = _engine("500", store=store)
        try:
            engine._apply_fill(_fill())  # noqa: SLF001
            order = engine.get_order(OrderId("o1"))
            assert order is not None
            assert order.status is OrderStatus.FILLED
            assert order.filled_quantity.value == Decimal("10")
        finally:
            engine.shutdown()

    def test_the_fee_is_part_of_the_requirement(self) -> None:
        """Capital equal to the notional is unaffordable by exactly the fee.

        The boundary pins the whole requirement: at ``notional`` the fill is
        adopted and flagged with cash at ``-fee``; at ``notional + fee`` it
        applies on the ordinary path with no flag and cash at exactly zero.
        """
        fee = _fee()
        assert fee > Decimal("0"), "no fee means this control proves nothing"

        bus = ReactiveBus()
        adopted_engine = _engine(str(NOTIONAL), store=InMemoryEventStore(), bus=bus)
        errors: list[ErrorOccurred] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            adopted_engine._apply_fill(_fill())  # noqa: SLF001
            assert adopted_engine.cache.all_positions()[0].quantity.value == Decimal("10")
            assert adopted_engine.cash_snapshot().cash == -fee
            assert len(errors) == 1
            assert "unaffordable_venue_fill=o1" in str(errors[0].error)
        finally:
            adopted_engine.shutdown()

        bus = ReactiveBus()
        affordable_engine = _engine(str(NOTIONAL + fee), store=InMemoryEventStore(), bus=bus)
        errors = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            affordable_engine._apply_fill(_fill())  # noqa: SLF001
            assert affordable_engine.cache.all_positions()[0].quantity.value == Decimal("10")
            assert affordable_engine.cash_snapshot().cash == Decimal("0")
            assert errors == []
        finally:
            affordable_engine.shutdown()

    def test_a_sell_is_self_funding_and_needs_no_idle_cash(self) -> None:
        """A SELL's proceeds cover its fee, so it applies from an empty account."""
        fee = _fee(side=OrderSide.SELL)
        assert fee > Decimal("0"), "no fee means this control proves nothing"

        bus = ReactiveBus()
        engine = _engine("0", store=InMemoryEventStore(), bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            engine._apply_fill(_fill(side=OrderSide.SELL))  # noqa: SLF001
            positions = engine.cache.all_positions()
            assert len(positions) == 1
            assert positions[0].quantity.value == Decimal("-10")
            assert engine.cash_snapshot().cash == NOTIONAL - fee
            assert engine.cash_snapshot().total_fees == fee
            assert errors == []
            assert drifts == []
        finally:
            engine.shutdown()

    def test_adopted_fill_is_deduped_on_redelivery(self) -> None:
        """Adoption commits the fingerprint, so a re-delivery is a no-op."""
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _engine("500", store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            fee = _fee()
            for _ in range(2):
                engine._apply_fill(_fill(fill_id="venue-1"))  # noqa: SLF001
            assert [p.quantity.value for p in engine.cache.all_positions()] == [Decimal("10")]
            assert engine.cash_snapshot().cash == Decimal("500") - NOTIONAL - fee
            assert len(_logged_fills(store)) == 1
            assert len(errors) == 1
            assert len(drifts) == 1

            # Even after new funds arrive, the same venue fill is not applied twice.
            engine.restore_cash(NOTIONAL * 2, fee)
            engine._apply_fill(_fill(fill_id="venue-1"))  # noqa: SLF001
            assert [p.quantity.value for p in engine.cache.all_positions()] == [Decimal("10")]
            assert engine.cash_snapshot().cash == NOTIONAL * 2
            assert len(_logged_fills(store)) == 1
            assert len(errors) == 1
            assert len(drifts) == 1
        finally:
            engine.shutdown()


class TestVenueAdoptionSurvivesTheBus:
    """The bus isolates subscriber errors, so adoption flags explicitly.

    ``ReactiveBus._isolate`` logs and drops an exception raised by a
    subscriber. An adopted fill must not raise into that isolation, and must
    not vanish either: the engine publishes ``ErrorOccurred`` (with the
    ``unaffordable_venue_fill`` marker) and a HIGH ``DriftItem``.
    """

    def test_a_bus_delivery_adopts_and_reports_the_error(self) -> None:
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _engine("500", store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            bus.publish(_fill())

            assert [p.quantity.value for p in engine.cache.all_positions()] == [Decimal("10")]
            assert engine.cash_snapshot().cash == Decimal("500") - NOTIONAL - _fee()
            assert engine.cash_snapshot().cash < Decimal("0")
            assert len(errors) == 1
            assert isinstance(errors[0].error, ValueError)
            assert "unaffordable_venue_fill=o1" in str(errors[0].error)
            assert "insufficient buying power" in str(errors[0].error)
            assert len(drifts) == 1
            assert drifts[0].severity is DriftSeverity.HIGH
            assert len(_logged_fills(store)) == 1
        finally:
            engine.shutdown()

    def test_an_affordable_fill_reports_no_error(self) -> None:
        bus = ReactiveBus()
        engine = _engine("5000", store=InMemoryEventStore(), bus=bus)
        errors: list[ErrorOccurred] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            bus.publish(_fill())
            assert errors == []
            assert engine.cache.all_positions()[0].quantity.value == Decimal("10")
        finally:
            engine.shutdown()


class TestNegativeControlThePreCheckIsLoadBearing:
    """Control 2: remove the proof and the half-apply returns unfixed.

    Armed, an unaffordable venue fill is adopted *atomically* and flagged:
    position, cash debit and fee move together, and the bus sees the marker.
    With ``CashLedger.require_debit`` neutered the pre-check cannot classify
    the fill, so the ledger's inner debit raises only after ``book()`` has
    booked the position: the log and position describe a fill that cash never
    paid for, and no adoption flag is published. Both arms run on one input.
    """

    def test_with_the_floor_adoption_is_flagged_without_it_the_half_apply_returns(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Arm A: the floor is in place. The fill is adopted whole and flagged.
        bus = ReactiveBus()
        armed = _engine("500", store=InMemoryEventStore(), bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            armed._apply_fill(_fill())  # noqa: SLF001
            assert [p.quantity.value for p in armed.cache.all_positions()] == [Decimal("10")]
            assert armed.cash_snapshot().cash == Decimal("500") - NOTIONAL - _fee()
            assert armed.cash_snapshot().cash < Decimal("0")
            assert len(errors) == 1
            assert "unaffordable_venue_fill=o1" in str(errors[0].error)
            assert len(drifts) == 1
        finally:
            armed.shutdown()

        # Arm B: the floor removed. The same input books a position and logs
        # the fill, then raises from the inner debit; cash never moved and no
        # adoption flag was published — the half-applied fill the proof prevents.
        monkeypatch.setattr(
            CashLedger, "require_debit", lambda self, amount, what: None,
        )
        bus = ReactiveBus()
        store = InMemoryEventStore()
        unarmed = _engine("500", store=store, bus=bus)
        errors = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            with pytest.raises(ValueError, match="insufficient buying power"):
                unarmed._apply_fill(_fill())  # noqa: SLF001

            assert [p.quantity.value for p in unarmed.cache.all_positions()] == [Decimal("10")]
            assert unarmed.cash_snapshot().cash == Decimal("500")
            assert errors == []
            assert len(_logged_fills(store)) == 1
        finally:
            unarmed.shutdown()


class TestTheSameFillStreamTwiceIsOneStream:
    """Control 3: this door is fed by a durable log, so delivery repeats.

    Every pass builds **fresh** ``OrderFilled`` and ``Fill`` objects, the way a
    log replay does. Identity is not available to a re-delivery, so only the
    fingerprint dedup can make this safe — and it has to survive the proof
    landing in front of it.
    """

    @staticmethod
    def _stream() -> list[OrderFilled]:
        """BUY 10 @ 100, then SELL 4 @ 120 — two orders, a partial close."""
        return [
            _fill(order_id="o1", fill_id="trade-1"),
            _fill(
                side=OrderSide.SELL,
                qty="4",
                price="120",
                order_id="o2",
                fill_id="trade-2",
            ),
        ]

    @classmethod
    def _replay(cls, repeats: int) -> _State:
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _engine("5000", store=store, bus=bus)
        try:
            for _ in range(repeats):
                for event in cls._stream():
                    bus.publish(event)
            return _State.of(engine, store)
        finally:
            engine.shutdown()

    def test_one_pass_equals_two_equals_three(self) -> None:
        once = self._replay(1)
        assert len(once.positions) == 1, "the stream itself did not apply"
        assert once.positions[0][1] == "6", "10 bought then 4 sold is 6"
        assert once.logged == 2
        assert once.cash < Decimal("5000"), "a BUY stream must move cash"

        assert self._replay(2) == once, "a re-delivered stream double booked"
        assert self._replay(3) == once, "a third delivery was not idempotent"

    def test_the_repeat_does_not_double_debit_or_double_book(self) -> None:
        once = self._replay(1)
        twice = self._replay(2)
        assert twice.cash == once.cash, "cash moved once per pass"
        assert twice.total_fees == once.total_fees, "fees were charged twice"
        assert len(twice.positions) == 1
        assert twice.positions[0][1] == "6", "10 bought then 4 sold is 6, not 2"
        assert twice.logged == once.logged == 2, "the log grew on re-delivery"

    def test_an_adopted_stream_delivered_twice_is_also_idempotent(self) -> None:
        """Idempotence must hold on the adopted path too, not only the happy one.

        The first delivery adopts, books, journals and flags once; the second
        is a duplicate and does none of those again.
        """
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _engine("500", store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            for _ in range(2):
                bus.publish(_fill())
            assert len(errors) == 1, "adoption is flagged once, not per delivery"
            assert len(drifts) == 1
            assert [p.quantity.value for p in engine.cache.all_positions()] == [Decimal("10")]
            assert engine.cash_snapshot().cash == Decimal("500") - NOTIONAL - _fee()
            assert engine.cash_snapshot().total_fees == _fee()
            assert len(_logged_fills(store)) == 1
        finally:
            engine.shutdown()
