"""W3C T2/T4 wiring: TradingSession start/stop route through the day machine.

The composition root (``startup.boot``) registers the three monitors as
machine tasks and hands the machine to the session. These tests pin the
session half of that contract: ``start()`` opens the day through the machine
(never a bare monitor start), ``stop()`` stops the tasks through it, a
blocked open starts nothing, and constructing the session binds the engine
day gate to the machine (R13).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from tradex_domain import BrokerId, OrderRequest, OrderSide, OrderType, Quantity
from tradex_domain.enums import DayState, OrderStatus
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.day import DayTransitionBlockedError, TradingDayMachine
from tradex_runtime.session_impl import SessionState, TradingSession

S = DayState
D1 = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
INST = Equity.of("NSE", "RELIANCE")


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
    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1

    def stop(self) -> None:
        self.stops += 1


def _machine(**kw) -> TradingDayMachine:
    return TradingDayMachine(D1, _Clock(), _Journal(), **kw)


def _session(**kwargs) -> TradingSession:
    defaults: dict[str, object] = dict(
        broker=MagicMock(),
        bus=ReactiveBus(),
        engine=MagicMock(),
        cache=MagicMock(),
        broker_id=BrokerId.PAPER,
    )
    defaults.update(kwargs)
    return TradingSession(**defaults)  # type: ignore[arg-type]


def test_session_start_and_stop_route_through_the_machine() -> None:
    machine = _machine()
    recon, master, close = _Task(), _Task(), _Task()
    feed = _Task()
    # Registration is the composition root's job (startup.boot); the session
    # must never start these monitors itself.
    machine.register_task("reconciliation_monitor", recon)
    machine.register_task("master_scheduler", master)
    machine.register_task("session_close", close)
    session = _session(
        day_machine=machine,
        reconciliation_monitor=recon,
        master_scheduler=master,
        feed_monitor=feed,
    )

    session.start()

    assert machine.state is S.OPEN
    assert machine.running_tasks() == (
        "reconciliation_monitor",
        "master_scheduler",
        "session_close",
    )
    assert (recon.starts, master.starts, close.starts, feed.starts) == (1, 1, 1, 1)
    assert session.order_allowed(risk_increasing=True)
    assert session.day_machine is machine

    session.stop()

    assert (recon.stops, master.stops, close.stops, feed.stops) == (1, 1, 1, 1)
    assert machine.running_tasks() == ()
    assert session.state is SessionState.STOPPED


def test_blocked_open_starts_no_machine_task_and_session_not_ready() -> None:
    machine = _machine(preconditions={S.OPEN: [lambda: "reconcile failed"]})
    recon = _Task()
    feed = _Task()
    machine.register_task("reconciliation_monitor", recon)
    session = _session(
        day_machine=machine, reconciliation_monitor=recon, feed_monitor=feed
    )

    with pytest.raises(DayTransitionBlockedError):
        session.start()

    assert machine.state is S.PRE_OPEN
    assert recon.starts == 0
    # The session-owned feed monitor was started, then unwound on failure.
    assert (feed.starts, feed.stops) == (1, 1)
    assert session.state is not SessionState.READY
    # R13: exits remain allowed while held in PRE_OPEN.
    assert session.order_allowed(risk_increasing=False)
    assert not session.order_allowed(risk_increasing=True)


def _request(side: OrderSide, qty: str) -> OrderRequest:
    return OrderRequest(
        instrument=INST,
        side=side,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal("2500")),
        reference_timestamp=NOW,
    )


def test_session_construction_binds_the_engine_day_gate() -> None:
    """Entries need OPEN once the session binds its machine to the engine."""
    machine = _machine()
    cache = TradingCache()
    engine = ExecutionEngine(ReactiveBus(), SimulatedFillSource(), cache=cache)
    session = _session(engine=engine, cache=cache, day_machine=machine)
    try:
        # Machine still PRE_OPEN: a fresh entry is refused at engine intake,
        # before the day ever opens.
        entry = engine.submit(_request(OrderSide.BUY, "1"))
        assert entry.status is OrderStatus.REJECTED
        assert entry.message == "day_not_open"

        machine.begin_day()
        opened = engine.submit(_request(OrderSide.BUY, "10"))
        assert opened.status is OrderStatus.FILLED

        machine.advance(S.CLOSING)
        trimmed = engine.submit(_request(OrderSide.SELL, "1"))
        assert trimmed.status is OrderStatus.FILLED
        assert session.order_allowed(risk_increasing=False)
    finally:
        engine.shutdown()
