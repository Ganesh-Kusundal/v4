"""Tests for KillSwitch — the extracted halt gate.

Candidate 1 of the 2026-09-17 architecture review asked for the kill switch to
leave ``engine.py``. These tests cover the module directly: the gate state, the
metrics/risk propagation, and the cancel-all behaviour that used to be an
inline method on ExecutionEngine.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

from tradex_domain import Order
from tradex_domain.enums import OrderSide, OrderStatus, OrderType
from tradex_domain.events import KillSwitchTripped as _Tripped
from tradex_domain.events import LiveOrdersArmed as _Armed
from tradex_domain.value_objects import OrderId, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.kill_switch import TERMINAL_STATUSES, KillSwitch
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus


def _order(oid: str, status: OrderStatus) -> Order:
    """A minimal Order with the fields the kill switch actually reads."""
    return Order(
        order_id=OrderId(value=oid),
        instrument=MagicMock(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=None,
        time_in_force=MagicMock(),
        status=status,
    )


class TestKillSwitchState:
    """Gate state — set, clear, and the active view."""

    def test_starts_inactive(self) -> None:
        switch = KillSwitch()
        assert switch.is_set() is False
        assert switch.active is False

    def test_set_activates(self) -> None:
        switch = KillSwitch()
        switch.set()
        assert switch.is_set() is True
        assert switch.active is True

    def test_clear_deactivates(self) -> None:
        switch = KillSwitch()
        switch.set()
        switch.clear()
        assert switch.is_set() is False
        assert switch.active is False

    def test_set_is_idempotent(self) -> None:
        switch = KillSwitch()
        switch.set()
        switch.set()
        assert switch.active is True

    def test_active_setter_activates_and_clears(self) -> None:
        switch = KillSwitch()
        switch.active = True
        assert switch.is_set() is True
        switch.active = False
        assert switch.is_set() is False

    def test_active_property_reads_is_set(self) -> None:
        """``active`` delegates to ``is_set`` so a patched method is seen."""
        switch = KillSwitch()
        switch.is_set = lambda: True  # type: ignore[method-assign]
        assert switch.active is True

    def test_active_setter_disables_risk_like_trip(self) -> None:
        """Setter-halt must disable the risk master gate, as trip does.

        Boot arms the switch through the setter (``kill_switch_default``);
        a setter-halted engine whose risk gate stayed enabled was the
        production shape of the modify-under-halt defect.
        """
        risk = MagicMock()
        risk.live_orders_enabled = True
        switch = KillSwitch(risk=risk)

        switch.active = True

        assert risk.live_orders_enabled is False

    def test_clearing_setter_does_not_reenable_risk(self) -> None:
        """Reactivation stays a deliberate, separate step (runbook).

        Clearing the switch clears the event only; re-enabling risk's
        master gate remains the operator's explicit action, exactly as
        after a trip. One assignment must not silently re-arm live orders.
        """
        risk = MagicMock()
        risk.live_orders_enabled = True
        switch = KillSwitch(risk=risk)
        switch.active = True

        switch.active = False

        assert switch.is_set() is False
        assert risk.live_orders_enabled is False


class TestKillSwitchTrip:
    """trip — metrics, risk gate, and cancel-all."""

    def test_trip_increments_metrics_counter(self) -> None:
        metrics = MagicMock()
        counter = MagicMock()
        metrics.counter.return_value = counter
        switch = KillSwitch(metrics=metrics)

        switch.trip("manual halt")

        metrics.counter.assert_called_once_with("kill_switch.tripped")
        counter.inc.assert_called_once()

    def test_trip_disables_risk_live_orders(self) -> None:
        risk = MagicMock()
        risk.live_orders_enabled = True
        switch = KillSwitch(risk=risk)

        switch.trip("risk breach")

        assert risk.live_orders_enabled is False

    def test_trip_activates_gate(self) -> None:
        switch = KillSwitch()
        switch.trip("halt")
        assert switch.active is True

    def test_trip_cancels_non_terminal_orders(self) -> None:
        cache = TradingCache()
        cache.set_order(_order("A", OrderStatus.NEW))
        cache.set_order(_order("B", OrderStatus.PARTIALLY_FILLED))
        switch = KillSwitch(cache=cache)
        cancelled: list[str] = []

        failures = switch.trip("halt", cancel=lambda oid: cancelled.append(oid.value))

        assert failures == []
        assert cancelled == ["A", "B"]

    def test_trip_skips_terminal_orders(self) -> None:
        """A filled or cancelled order is done; the switch leaves it alone."""
        cache = TradingCache()
        cache.set_order(_order("A", OrderStatus.FILLED))
        cache.set_order(_order("B", OrderStatus.CANCELLED))
        cache.set_order(_order("C", OrderStatus.REJECTED))
        switch = KillSwitch(cache=cache)
        cancelled: list[str] = []

        switch.trip("halt", cancel=lambda oid: cancelled.append(oid.value))

        assert cancelled == []

    def test_trip_collects_cancel_failures(self) -> None:
        """One failed cancel must not stop the rest."""

        def _cancel(oid: OrderId) -> None:
            if oid.value == "A":
                raise RuntimeError("venue down")

        cache = TradingCache()
        cache.set_order(_order("A", OrderStatus.NEW))
        cache.set_order(_order("B", OrderStatus.NEW))
        switch = KillSwitch(cache=cache)

        failures = switch.trip("halt", cancel=_cancel)

        assert failures == ["A"]

    def test_trip_without_cancel_is_halt_only(self) -> None:
        """No cancel callable → the gate still trips, nothing is cancelled."""
        cache = TradingCache()
        cache.set_order(_order("A", OrderStatus.NEW))
        switch = KillSwitch(cache=cache)

        failures = switch.trip("halt")

        assert failures == []
        assert switch.active is True

    def test_trip_without_cache_returns_no_failures(self) -> None:
        switch = KillSwitch()
        assert switch.trip("halt", cancel=MagicMock()) == []


class TestTerminalStatuses:
    """The statuses the switch treats as done."""

    def test_contains_the_three_settled_states(self) -> None:
        """UNKNOWN is absent on purpose: the venue may still hold that order.

        Treating it as settled made the kill switch skip the one order most
        likely to be live, so halting left it running.
        """
        assert OrderStatus.FILLED in TERMINAL_STATUSES
        assert OrderStatus.CANCELLED in TERMINAL_STATUSES
        assert OrderStatus.REJECTED in TERMINAL_STATUSES
        assert OrderStatus.UNKNOWN not in TERMINAL_STATUSES

    def test_excludes_live_states(self) -> None:
        assert OrderStatus.NEW not in TERMINAL_STATUSES
        assert OrderStatus.PARTIALLY_FILLED not in TERMINAL_STATUSES


# ---------------------------------------------------------------------------
# W1A T2/T4/T8 — durable safety state on the engine
# ---------------------------------------------------------------------------


def _safety_engine(store):
    return ExecutionEngine(
        bus=ReactiveBus(), fill_source=SimulatedFillSource(),
        event_store=store, risk_manager=MagicMock(live_orders_enabled=True),
    )


def test_kill_switch_survives_restart(tmp_path) -> None:
    path = str(tmp_path / "journal.db")
    first = _safety_engine(SQLiteEventStore(path))
    first.trip("operator halt")
    first.shutdown()
    second = _safety_engine(SQLiteEventStore(path))
    try:
        assert second.kill_switch is True
        assert second.orders_allowed().allowed is False
        assert "operator halt" in second.kill_switch_reason
    finally:
        second.shutdown()


def test_orders_allowed_is_false_when_disarmed_or_tripped() -> None:
    engine = _safety_engine(InMemoryEventStore())
    try:
        assert engine.orders_allowed().allowed is True
        engine.disarm_live()
        gate = engine.orders_allowed()
        assert gate.allowed is False and gate.reason
        engine.arm_live()
        assert engine.orders_allowed().allowed is True
        engine.trip("halt")
        gate = engine.orders_allowed()
        assert gate.allowed is False and gate.reason
    finally:
        engine.shutdown()


def test_shutdown_is_not_a_trip() -> None:
    store = InMemoryEventStore()
    engine = _safety_engine(store)
    engine.shutdown()
    assert engine.kill_switch is True  # entry stops locally...
    assert not [e for e in store.replay("*") if isinstance(e, _Tripped)]  # ...but no trip journaled
    # A restarted engine over the same journal boots untripped.
    restarted = _safety_engine(store)
    try:
        assert restarted.kill_switch is False
    finally:
        restarted.shutdown()


def test_reset_requires_explicit_command_after_restart(tmp_path) -> None:
    path = str(tmp_path / "journal.db")
    first = _safety_engine(SQLiteEventStore(path))
    first.trip("halt")
    first.shutdown()
    second = _safety_engine(SQLiteEventStore(path))
    try:
        assert second.kill_switch is True  # restart alone does not clear it
        second.reset()
        assert second.kill_switch is False
    finally:
        second.shutdown()


def test_arm_while_tripped_rejected() -> None:
    """Blocking fix: arm_live() while tripped raises, changes nothing, and
    journals nothing — trip→arm→reset must not reopen admission."""
    store = InMemoryEventStore()
    engine = _safety_engine(store)
    try:
        engine.trip("halt")
        before = list(store.replay("*"))
        try:
            engine.arm_live()
        except RuntimeError:
            pass
        else:
            raise AssertionError("arm_live() while tripped must raise")
        assert list(store.replay("*")) == before, "refused arm must journal nothing"
        assert engine.kill_switch is True
        assert engine.orders_allowed().allowed is False
        assert engine.orders_allowed().reason == "kill_switch_active"
    finally:
        engine.shutdown()


def test_trip_arm_reset_does_not_reopen_but_trip_reset_arm_does(tmp_path) -> None:
    """The only path back is trip→reset→arm. trip→arm(refused)→reset stays
    disarmed, in-process and after a journal rebuild."""
    path = str(tmp_path / "journal.db")
    engine = _safety_engine(SQLiteEventStore(path))
    engine.trip("halt")
    try:
        engine.arm_live()
    except RuntimeError:
        pass
    else:
        raise AssertionError("arm_live() while tripped must raise")
    engine.reset()
    try:
        # Reset alone does not arm (arm attempt was refused before reset).
        assert engine.orders_allowed().allowed is False
        assert engine.orders_allowed().reason == "live_orders_disarmed"
    finally:
        engine.shutdown()
    # Rebuild: journal holds Tripped, Reset — no Armed. Must boot
    # untripped but disarmed, never armed+untripped.
    rebuilt = _safety_engine(SQLiteEventStore(path))
    try:
        assert rebuilt.kill_switch is False
        assert rebuilt.orders_allowed().allowed is False
        # trip→reset→arm is the one working path.
        rebuilt.arm_live()
        assert rebuilt.orders_allowed().allowed is True
    finally:
        rebuilt.shutdown()


def test_replay_typeerror_boots_halted_not_on_orders_fallback() -> None:
    """Minor fix: replay("*") raising TypeError must take the halted path,
    not fall back to replay("orders") (which would boot untripped, since
    safety events live on the "system" stream)."""

    class _TypeErrorStore:
        def append(self, event) -> None:
            pass

        def replay(self, stream):
            if stream == "*":
                raise TypeError("stream argument unsupported")
            return []  # the "orders" fallback would boot untripped

    engine = _safety_engine(_TypeErrorStore())  # type: ignore[arg-type]
    try:
        assert engine.kill_switch is True
        assert engine.orders_allowed().allowed is False
        assert "journal_unreadable" in engine.kill_switch_reason
    finally:
        engine.shutdown()


def test_reset_and_arm_are_two_steps() -> None:
    store = InMemoryEventStore()
    engine = _safety_engine(store)
    try:
        engine.trip("halt")
        engine.reset()
        # Reset alone must not re-arm live orders.
        assert engine.orders_allowed().allowed is False
        engine.arm_live()
        assert engine.orders_allowed().allowed is True
        assert [e for e in store.replay("*") if isinstance(e, _Armed)]
    finally:
        engine.shutdown()
