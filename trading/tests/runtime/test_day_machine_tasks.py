"""W3C T2/T3: monitors are machine-owned tasks; restart mid-day holds PRE_OPEN.

T2 (master T2): ``SessionCloseFlush``, ``InstrumentRefreshScheduler`` and
``ReconciliationMonitor`` start/stop through the machine, not ad-hoc call sites.
T3 (master T3): a restart with an open position and a failed reconcile holds
``PRE_OPEN`` with entries refused and exits/cancels legal (R13).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_domain import OrderRequest, OrderSide, OrderType, Quantity
from tradex_domain.enums import DayState
from tradex_domain.events import DayAdvanced, DayTransitionBlocked
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.day import (
    DayTransitionBlockedError,
    TradingDayMachine,
    order_allowed,
)
from tradex_runtime.startup import _recover_oms_from_events

S = DayState
D1 = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
_TS = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)


class _Clock:
    def now(self) -> datetime:
        return NOW


class _Journal:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> int:
        self.events.append(event)
        return len(self.events)


class _Task:
    """Stand-in for a monitor (SessionCloseFlush et al.): start/stop counters."""

    def __init__(self, name: str, *, fail_start: bool = False) -> None:
        self.name = name
        self.fail_start = fail_start
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1
        if self.fail_start:
            raise RuntimeError(f"{self.name} boom")

    def stop(self) -> None:
        self.stops += 1


def _machine(journal=None, **kw):
    j = journal if journal is not None else _Journal()
    return TradingDayMachine(D1, _Clock(), j, **kw), j


# -- T2: machine-owned monitor tasks ----------------------------------------


def test_registered_tasks_start_with_the_day() -> None:
    m, _ = _machine()
    a, b = _Task("session_close"), _Task("reconciliation")
    m.register_task("session_close", a)
    m.register_task("reconciliation", b)
    m.begin_day()
    assert (a.starts, b.starts) == (1, 1)


def test_tasks_stop_when_the_day_closes() -> None:
    m, _ = _machine()
    a = _Task("session_close")
    m.register_task("session_close", a)
    m.begin_day()
    m.advance(S.CLOSING)
    assert a.stops == 1


def test_blocked_open_starts_no_tasks() -> None:
    m, _ = _machine(preconditions={S.OPEN: [lambda: "reconcile failed"]})
    a = _Task("session_close")
    m.register_task("session_close", a)
    with pytest.raises(DayTransitionBlockedError):
        m.begin_day()
    assert (a.starts, a.stops) == (0, 0)
    assert m.state is S.PRE_OPEN


def test_failed_task_start_unwinds_started_tasks_and_holds_open() -> None:
    m, _ = _machine()
    a, b = _Task("a"), _Task("b", fail_start=True)
    m.register_task("a", a)
    m.register_task("b", b)
    with pytest.raises(RuntimeError, match="b boom"):
        m.begin_day()
    assert (a.starts, a.stops) == (1, 1)
    assert m.state is S.PRE_OPEN
    assert m.running_tasks() == ()


def test_stop_day_is_idempotent_and_stops_tasks_once() -> None:
    m, _ = _machine()
    a = _Task("session_close")
    m.register_task("session_close", a)
    m.begin_day()
    m.stop_day()
    m.stop_day()
    assert a.stops == 1


def test_tasks_restart_next_day() -> None:
    m, _ = _machine()
    a = _Task("session_close")
    m.register_task("session_close", a)
    m.begin_day()
    for dst in (S.CLOSING, S.CLOSED, S.RECONCILED):
        m.advance(dst)
    m.advance(S.PRE_OPEN, session_date=date(2026, 12, 14))
    m.begin_day()
    assert a.starts == 2
    assert a.stops == 1


def test_duplicate_task_name_rejected() -> None:
    m, _ = _machine()
    m.register_task("session_close", _Task("x"))
    with pytest.raises(ValueError, match="session_close"):
        m.register_task("session_close", _Task("y"))


def test_real_monitors_satisfy_the_task_shape() -> None:
    from tradex_runtime.master_lifecycle import InstrumentRefreshScheduler
    from tradex_runtime.reconciliation_monitor import ReconciliationMonitor
    from tradex_runtime.session_close import SessionCloseFlush

    for cls in (SessionCloseFlush, InstrumentRefreshScheduler, ReconciliationMonitor):
        assert callable(getattr(cls, "start"))
        assert callable(getattr(cls, "stop"))


# -- T3: restart mid-day -----------------------------------------------------


def _buy() -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("2500")),
        reference_timestamp=_TS,
    )


def _seed_filled_order(db: Path) -> tuple[str, str]:
    """One filled order (the open position) plus one still-working order."""
    store = SQLiteEventStore(db)
    cache = TradingCache()
    engine = ExecutionEngine(
        ReactiveBus(),
        SimulatedFillSource(),
        cache=cache,
        event_store=store,
    )
    try:
        receipt = engine.submit(_buy())
        assert receipt is not None
        filled_id = receipt.order_id.value
    finally:
        engine.shutdown()

    def no_volume(*_args) -> Decimal:
        return Decimal("0")

    resting_engine = ExecutionEngine(
        ReactiveBus(),
        SimulatedFillSource(volume_provider=no_volume),
        cache=TradingCache(),
        event_store=store,
    )
    try:
        resting = resting_engine.submit(_buy())
        assert resting is not None
        return filled_id, resting.order_id.value
    finally:
        resting_engine.shutdown()
        store.close()


def test_restart_mid_day_rebuilds_state(tmp_path: Path) -> None:
    """Open position survives restart; failed reconcile holds PRE_OPEN (R13)."""
    db = tmp_path / "oms-events.db"
    order_id, resting_id = _seed_filled_order(db)

    # Restart: fresh cache, rebuilt from the durable log (the boot path).
    store = SQLiteEventStore(db)
    cache = TradingCache()
    _recover_oms_from_events(store, cache)
    store.close()

    pos = cache.get_position(Equity.of("NSE", "RELIANCE"))
    assert pos is not None
    assert pos.quantity.value == Decimal("10")
    assert cache.get_order(order_id) is not None
    # The working order survived the restart still working (not filled,
    # cancelled, or dropped) — it can be cancelled while PRE_OPEN below.
    resting = cache.get_order(resting_id)
    assert resting is not None
    assert resting.status not in ("FILLED", "CANCELLED", "REJECTED")

    # Reconcile failed this boot: the day cannot open, holds PRE_OPEN.
    m, j = _machine(preconditions={S.OPEN: [lambda: "reconcile failed"]})
    task = _Task("session_close")
    m.register_task("session_close", task)
    with pytest.raises(DayTransitionBlockedError):
        m.begin_day()
    assert m.state is S.PRE_OPEN
    assert [type(e) for e in j.events] == [DayTransitionBlocked]

    # R13: entries refused, exits/cancels legal, monitors not started.
    assert not order_allowed(m.state, risk_increasing=True)
    assert order_allowed(m.state, risk_increasing=False)
    assert (task.starts, task.stops) == (0, 0)

    # Against the *recovered* book, with the day held in PRE_OPEN: a
    # risk-reducing trim fills, a fresh entry is refused, and the recovered
    # working order cancels. Exits legal during PRE_OPEN recovery (R13).
    engine = ExecutionEngine(
        ReactiveBus(), SimulatedFillSource(), cache=cache
    )
    engine.bind_day_gate(lambda: m.state)
    try:
        entry = engine.submit(_buy())
        assert entry.status.value == "REJECTED"
        assert entry.message == "day_not_open"

        trim = engine.submit(
            OrderRequest(
                instrument=Equity.of("NSE", "RELIANCE"),
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("4")),
                price=Price(value=Decimal("2500")),
                reference_timestamp=_TS,
            )
        )
        assert trim.status.value == "FILLED"

        cancelled = engine.cancel(OrderId(resting_id))
        assert cancelled.status.value == "CANCELLED"
    finally:
        engine.shutdown()

    # Reconcile fixed on retry: the same machine opens the day normally.
    m2, j2 = _machine()
    m2.register_task("session_close", task)
    ev = m2.begin_day()
    assert isinstance(ev, DayAdvanced) and ev.to_state is S.OPEN
    assert order_allowed(m2.state, risk_increasing=True)
    assert task.starts == 1
