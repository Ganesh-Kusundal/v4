"""The live seeded ledger enforces the cash floor on local placement (AC-2).

``ExecutionEngine.restore_cash`` is the one door a live or paper session gets a
cash ledger through. ``boot()`` constructs the engine with **no** ``cash=`` (so
the ledger does not exist yet), and only then seeds an opening balance read
from broker funds — ``startup.py`` calls ``engine.restore_cash(opening_cash,
re_anchor=True)``, and the recovery fold calls it with the folded balance. That
call *creates* the ledger.

It was created with ``allow_negative=True``, which made both the affordability
floor and the debit guard in ``CashLedger`` no-ops. So the engine's cash gate —
the one ``_require_cash_for_fill`` drives on the synchronous placement door —
was armed in the backtest (which passes ``cash=`` and therefore takes the
constructor's ``allow_negative_cash``) and disarmed in production. The
evidence for the fix looked strong and the production behaviour was unchanged,
which is the one arrangement in which a test suite is worse than no test suite
at all.

The two facts this file now pins separately:

* **Local placement refuses.** ``engine.submit(other)`` on a seeded account
  refuses an order whose notional plus fee exceeds the seeded balance: the
  order is rejected, nothing books, no ``OrderFilled`` reaches the log, and
  the refusal is visible both to the caller (``ValueError``) and on the bus.
* **A venue-confirmed fill is adopted (MP-4).** An ``OrderFilled`` for the same
  account is history even when the ledger deems it unaffordable: it books, the
  cash ledger moves into overdraft, it is journaled once, and the engine
  publishes ``ErrorOccurred`` and a HIGH ``DriftItem``. It must not be expected
  to leave the book unchanged.

What ``restore_cash`` is, and why that matters here: it is an absolute
**setter**, on every production call site. The cold-boot seed and the recovery
fold are seeds; the corporate-action path in ``BacktestEngine`` is a setter
being *used* as a delta by a caller that reads the snapshot, adds, and writes
the sum back (``_apply_cash_delta``). So the seed is not a debit and the delta
is not this method's argument — the floor belongs in the ledger's policy, and
the only thing to fix is which policy the seeded ledger is born with. The seed
itself must not consult the floor, because an opening balance is not something
an account has to be able to afford.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.events import ErrorOccurred, OrderFilled
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import (
    CorrelationId,
    OrderId,
    Price,
    Quantity,
)
from tradex_execution.cash_ledger import CashLedger
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.idempotency import MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.reconciliation import DriftItem, DriftSeverity
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")

#: Notional of the standard 10-share fill, so a test can set capital to
#: "exactly the trade" without repeating the multiplication.
NOTIONAL = Decimal("1000")

#: Capital for every refusal control: half the notional, so the fill is
#: unaffordable on the notional alone and never needs the fee to prove it.
CAPITAL = Decimal("500")

#: Deterministic submit timestamp so SimulatedFillSource fills without a clock.
_REFERENCE_TS = datetime(2026, 1, 5, 4, 0, tzinfo=UTC)


def _fill(
    side: OrderSide = OrderSide.BUY,
    qty: str = "10",
    price: str = "100",
    order_id: str = "o1",
    fill_id: str | None = None,
) -> OrderFilled:
    """One ``OrderFilled`` event, as a live fill stream publishes it."""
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


def _placement(
    cid: str = "live-1",
    *,
    side: OrderSide = OrderSide.BUY,
    qty: str = "10",
    price: str = "100",
) -> OrderRequest:
    """A valid local submission for the seeded ledger."""
    return OrderRequest(
        instrument=INSTRUMENT,
        side=side,
        quantity=Quantity(value=Decimal(qty)),
        order_type=OrderType.MARKET,
        price=Price(value=Decimal(price)),
        correlation_id=CorrelationId(cid),
        reference_timestamp=_REFERENCE_TS,
    )


def _live_seeded_engine(
    opening_cash: Decimal = CAPITAL,
    *,
    store: InMemoryEventStore | None = None,
    bus: ReactiveBus | None = None,
) -> ExecutionEngine:
    """An engine shaped exactly as ``boot()`` builds one, then seeded.

    No ``cash=`` — the constructor therefore holds no ledger at all — and the
    seed goes in through ``restore_cash`` with ``re_anchor=True``, which is the
    live/paper cold-boot sequence (``startup.py``). Building it this way rather
    than with a helper is the point: the test has to exercise the door
    production uses, and a helper that passed ``cash=`` would exercise the
    constructor and prove nothing about the seed.
    """
    engine = ExecutionEngine(
        bus=bus if bus is not None else ReactiveBus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        fee_calculator=FeeCalculator(),
        idempotency_guard=MemoryIdempotencyGuard(),
    )
    assert engine.cash_snapshot().cash == Decimal(0), (
        "the unseeded live engine already holds a ledger; the control below "
        "would then be testing the constructor rather than the seed"
    )
    engine.restore_cash(opening_cash, re_anchor=True)
    return engine


def _backtest_shaped_engine(
    cash: Decimal,
    *,
    allow_negative: bool = False,
    store: InMemoryEventStore | None = None,
    bus: ReactiveBus | None = None,
) -> ExecutionEngine:
    """An engine built as ``BacktestEngine.run`` builds one: floor armed."""
    return ExecutionEngine(
        bus=bus if bus is not None else ReactiveBus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        cash=cash,
        allow_negative_cash=allow_negative,
        fee_calculator=FeeCalculator(),
    )


def _logged_fills(store: InMemoryEventStore) -> list[OrderFilled]:
    return [e for e in store.replay("orders") if isinstance(e, OrderFilled)]


def _positions(engine: ExecutionEngine) -> list[Decimal]:
    return [p.quantity.value for p in engine.cache.all_positions()]


def engine_fee(side: OrderSide = OrderSide.BUY) -> Decimal:
    """The fee the engine charges for the standard 10-share fill, not a literal."""
    return FeeCalculator().calculate(
        Fill(
            order_id=OrderId("o1"),
            instrument=INSTRUMENT,
            side=side,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("100")),
        ),
    ).amount


class TestALiveSeededSessionRefusesAnUnaffordableLocalPlacement:
    """Control 1: the live ledger enforces the floor on local placement.

    The numbers below are what the engine actually did with the floor disarmed:
    the position booked, cash landed at ``-500.42``, and ``ErrorOccurred`` was
    never published — so a live session had nothing at all to notice.
    """

    def test_a_submitted_order_is_refused_books_nothing_and_reports_the_error(
        self,
    ) -> None:
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _live_seeded_engine(store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement())

            assert _positions(engine) == [], (
                "a live seeded session booked a position it cannot pay for"
            )
            assert engine.cash_snapshot().cash == CAPITAL
            assert engine.cash_snapshot().total_fees == Decimal("0")
            assert _logged_fills(store) == [], (
                "a refused placement must not put a fill in the durable log"
            )
            assert len(errors) == 1
            assert isinstance(errors[0].error, ValueError)
            assert "insufficient buying power" in str(errors[0].error)
        finally:
            engine.shutdown()

    def test_the_refused_placement_is_not_an_idempotency_dead_end(self) -> None:
        """A refusal releases its correlation id, so a topped-up retry lands."""
        engine = _live_seeded_engine()
        try:
            for _ in range(2):
                with pytest.raises(ValueError, match="insufficient buying power"):
                    engine.submit(_placement("retry-1"))
            assert _positions(engine) == []

            engine.restore_cash(NOTIONAL * 2)
            receipt = engine.submit(_placement("retry-1"))
            assert _positions(engine) == [Decimal("10")], (
                f"the retry did not fill after the top-up (receipt={receipt})"
            )
        finally:
            engine.shutdown()


class TestVenueConfirmedFillIsAdoptedOnSeededLedger:
    """MP-4: the bus fill is history and is booked, flagged, never dropped."""

    def test_a_bus_delivery_adopts_and_reports_the_overdraft(self) -> None:
        bus = ReactiveBus()
        store = InMemoryEventStore()
        engine = _live_seeded_engine(store=store, bus=bus)
        errors: list[ErrorOccurred] = []
        drifts: list[DriftItem] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        bus.of_type(DriftItem).subscribe(drifts.append)
        try:
            fee = engine_fee()
            assert fee > Decimal("0"), "no fee means the flag proves less"
            bus.publish(_fill())

            assert _positions(engine) == [Decimal("10")], (
                "the venue-confirmed fill is history and must be booked"
            )
            assert engine.cash_snapshot().cash == CAPITAL - NOTIONAL - fee
            assert engine.cash_snapshot().cash < Decimal("0"), (
                "an adopted fill must move cash into overdraft, not vanish"
            )
            assert engine.cash_snapshot().total_fees == fee
            assert len(_logged_fills(store)) == 1

            assert len(errors) == 1
            assert isinstance(errors[0].error, ValueError)
            assert "unaffordable_venue_fill=o1" in str(errors[0].error)
            assert "insufficient buying power" in str(errors[0].error)
            assert len(drifts) == 1
            assert drifts[0].kind == "unaffordable_venue_fill"
            assert drifts[0].severity is DriftSeverity.HIGH
        finally:
            engine.shutdown()


class TestTheSeedIsASetterNotADebit:
    """Control 2: a legitimate opening balance must not trip its own floor.

    This is the control that catches the classic wrong fix. Implementing the
    seed as a debit — a real ``_debit(opening_cash)``, or seeding into a ledger
    whose floor is checked — takes the balance to ``0 - opening_cash`` and
    refuses every opening balance, including a perfectly ordinary one. It fails
    at boot, loudly, so it is the safe direction to fail; what it must not do is
    pass by accident, which is why every property below is asserted on the same
    seeded ledger rather than inferred.
    """

    def test_the_opening_balance_lands_at_its_face_value(self) -> None:
        engine = _live_seeded_engine()
        try:
            assert engine.cash_snapshot().cash == CAPITAL, (
                "the seed did not set the opening balance to its face value — "
                "a seed implemented as a debit lands at 0 and refuses everything"
            )
        finally:
            engine.shutdown()

    def test_the_floor_is_armed_on_that_same_balance(self) -> None:
        """Face value *and* armed, on one ledger — the pair that separates the two.

        A seed that is a setter leaves 500 in place; the floor is then what
        refuses a 600 order. A seed that is a debit leaves 0 and refuses
        everything, including the opening balance. A seed that is a setter on a
        permissive ledger leaves 500 and refuses nothing. Only one of the three
        passes both halves.
        """
        engine = _live_seeded_engine()
        try:
            assert engine.cash_snapshot().cash == CAPITAL

            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement("too-big", qty="6"))
            assert _positions(engine) == [], "a 600 order booked against 500"
            assert engine.cash_snapshot().cash == CAPITAL

            # And an order the account can pay for is not refused: the floor is
            # a floor, not a gate that is stuck shut.
            engine.submit(_placement("affordable", qty="4"))
            assert _positions(engine) == [Decimal("4")]
        finally:
            engine.shutdown()

    def test_a_zero_opening_balance_is_a_valid_seed(self) -> None:
        """Zero is a figure a broker can legitimately report.

        So it must be accepted as a balance, and then refuse a buy — which is
        the fail-closed "cash unknown" shape the live gate already relies on.
        """
        engine = _live_seeded_engine(Decimal(0))
        try:
            assert engine.cash_snapshot().cash == Decimal(0)
            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement())
            assert _positions(engine) == []
        finally:
            engine.shutdown()

    def test_the_seed_preserves_an_existing_ledger_policy(self) -> None:
        """Re-seeding a held ledger is a setter, so the floor is untouched.

        ``restore_cash`` on an engine that already holds a ledger has always
        gone through ``CashLedger.restore``, which assigns and never consults the
        floor. A top-up or a fold must keep working exactly as it did.
        """
        engine = _backtest_shaped_engine(CAPITAL)
        try:
            engine.restore_cash(NOTIONAL * 2)
            assert engine.cash_snapshot().cash == NOTIONAL * 2
            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement(qty="30"))
            assert _positions(engine) == []
        finally:
            engine.shutdown()


class TestTheBacktestBehaviourIsUnchanged:
    """Control 3: lane c2's result, and the no-gate mode, both still hold.

    The backtest builds its engine with ``cash=`` and
    ``allow_negative_cash=(risk_manager is None)``, so it never reaches the
    seeded branch. Both arms are asserted here anyway: "the backtest still
    refuses local placement" and "the historical no-gate mode still overdraws"
    are two different claims, and a fix to the live path that armed the floor
    everywhere would fail the second one.
    """

    def test_the_backtest_shape_still_refuses_local_placement(self) -> None:
        engine = _backtest_shaped_engine(CAPITAL)
        try:
            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement())
            assert _positions(engine) == []
            assert engine.cash_snapshot().cash == CAPITAL
        finally:
            engine.shutdown()

    def test_the_no_gate_mode_still_overdraws(self) -> None:
        """``allow_negative_cash=True`` keeps unlimited buying power, by design.

        That is the backtest-with-no-risk-manager mode, and turning it into a
        refusal would be a different lane's decision to make. It is a normal
        placement, not MP-4 adoption, so no ``ErrorOccurred`` is published.
        """
        bus = ReactiveBus()
        engine = _backtest_shaped_engine(CAPITAL, allow_negative=True, bus=bus)
        errors: list[ErrorOccurred] = []
        bus.of_type(ErrorOccurred).subscribe(errors.append)
        try:
            engine.submit(_placement())
            assert _positions(engine) == [Decimal("10")]
            assert engine.cash_snapshot().cash == CAPITAL - NOTIONAL - engine_fee()
            assert engine.cash_snapshot().cash < Decimal("0")
            assert errors == []
        finally:
            engine.shutdown()


class TestAWholesaleRestoreIsStillWholesale:
    """A fold or a corporate-action delta adopts a figure; it is not a spend.

    ``restore_cash`` is an absolute setter on every production call site. The
    recovery fold adopts a balance computed by folding the event log, and
    ``BacktestEngine``'s ``_apply_cash_delta`` reads the snapshot, adds, and
    writes the sum back. Neither is a debit, so neither may be refused by the
    floor — including the negative ones. Refusing them would refuse every
    legitimate opening balance and every split restatement.

    That leaves a real hole, stated here rather than hidden: a corporate action
    can drive a run's balance below zero with nothing raised. Closing it means
    a *delta* door on the engine with its own refusal, which is ``CashLedger``'s
    to own (lane 2h) and not this lane's — the setter cannot distinguish a
    corporate action from a fold, and guessing would break the seed.
    """

    def test_a_negative_delta_still_applies_and_keeps_the_fee_total(self) -> None:
        engine = _backtest_shaped_engine(NOTIONAL * 2)
        try:
            engine.submit(_placement())
            fees = engine.cash_snapshot().total_fees
            assert fees > Decimal("0"), "no fee means this control proves nothing"

            # Exactly ``BacktestEngine._apply_cash_delta``'s read-modify-write.
            snapshot = engine.cash_snapshot()
            engine.restore_cash(snapshot.cash - NOTIONAL, snapshot.total_fees)

            assert engine.cash_snapshot().cash < Decimal("0"), (
                "a negative corporate-action delta was refused or clamped — the "
                "setter must adopt the figure it is given"
            )
            assert engine.cash_snapshot().total_fees == fees, (
                "the fee total must survive a cash restore, or recovery reports "
                "a different fee bill than the run charged"
            )
        finally:
            engine.shutdown()

    def test_a_recovered_fold_that_is_overdrawn_is_adopted_then_guarded(
        self,
    ) -> None:
        """The fail-closed direction is spending, not reading a balance.

        A log written by a permissive ledger can fold to a negative balance —
        that is precisely the state the pre-fix live path left behind, and a
        restarted process reading such a log is how one meets this lane's fix.
        The restore has to accept it: the fold is authoritative, and unknown is
        not zero. The floor then refuses local placement the overdrawn account
        cannot afford.
        """
        engine = _live_seeded_engine(Decimal("-500"))
        try:
            assert engine.cash_snapshot().cash == Decimal("-500"), (
                "the restore refused a balance the log is authoritative for"
            )

            with pytest.raises(ValueError, match="insufficient buying power"):
                engine.submit(_placement())
            assert _positions(engine) == []
            assert engine.cash_snapshot().cash == Decimal("-500")
        finally:
            engine.shutdown()

    def test_an_overdrawn_account_can_still_self_fund_a_sell(self) -> None:
        """A SELL's proceeds cover its fee, so it is not gated on idle cash.

        The earlier formula held a SELL to its fee against the pre-credit
        balance, which refused every sell on an overdrawn account. Net
        proceeds are what the ledger actually needs; an overdrawn account can
        still exit.
        """
        engine = _live_seeded_engine(Decimal("-500"))
        try:
            engine.submit(_placement("sell-1", side=OrderSide.SELL))
            assert _positions(engine) == [Decimal("-10")]
            assert engine.cash_snapshot().cash == (
                Decimal("-500") + NOTIONAL - engine_fee(side=OrderSide.SELL)
            )
            assert engine.cash_snapshot().cash > Decimal("0")
        finally:
            engine.shutdown()


class TestNegativeControlTheSeededFloorIsLoadBearing:
    """Remove the floor and local placement is back to overdrawing silently.

    Both arms run in one test on one input, so the control cannot rot into
    passing vacuously. The floor is disarmed at ``CashLedger``'s constructor —
    the enforcement point itself, not the engine's wiring of it — so the control
    does not depend on how the fix is factored. Arm B's state *is* the defect,
    pinned: a full silent overdraft, with no refusal and no error published.
    """

    def test_armed_placement_is_refused_disarmed_it_is_applied_at_a_loss(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        armed_bus = ReactiveBus()
        armed = _live_seeded_engine(store=InMemoryEventStore(), bus=armed_bus)
        armed_errors: list[ErrorOccurred] = []
        armed_bus.of_type(ErrorOccurred).subscribe(armed_errors.append)
        try:
            with pytest.raises(ValueError, match="insufficient buying power"):
                armed.submit(_placement())
            assert _positions(armed) == []
            assert armed.cash_snapshot().cash == CAPITAL
            assert len(armed_errors) == 1
        finally:
            armed.shutdown()

        # Disarm: a ledger constructed the way the live seed used to build one.
        real_init = CashLedger.__init__

        def permissive_init(
            self: CashLedger,
            initial: Decimal | float | str = Decimal(100000),
            allow_negative: bool = False,
        ) -> None:
            real_init(self, initial, True)

        monkeypatch.setattr(CashLedger, "__init__", permissive_init)

        disarmed_bus = ReactiveBus()
        disarmed = _live_seeded_engine(
            store=InMemoryEventStore(), bus=disarmed_bus,
        )
        disarmed_errors: list[ErrorOccurred] = []
        disarmed_bus.of_type(ErrorOccurred).subscribe(disarmed_errors.append)
        try:
            disarmed.submit(_placement())

            assert _positions(disarmed) == [Decimal("10")], (
                "with the floor removed the live seeded engine books the "
                "unaffordable position anyway"
            )
            assert disarmed.cash_snapshot().cash == CAPITAL - NOTIONAL - engine_fee(), (
                "the balance did not land where the pre-fix live path landed it"
            )
            assert disarmed.cash_snapshot().cash < Decimal("0"), (
                "a live session overdraws with no refusal and no error"
            )
            assert disarmed_errors == [], (
                "the pre-fix live path published nothing, so the overdraft was "
                "invisible to the session"
            )
        finally:
            disarmed.shutdown()
