"""DayRollover: the day closes after the session and reopens on the next one."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from tradex_domain.enums import DayState
from tradex_domain.events import DayTransitionBlocked
from tradex_domain.market_calendar import IST
from tradex_runtime.day import DayRollover, TradingDayMachine

S = DayState
FRI, SAT, MON = date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 14)


class _Clock:
    def __init__(self) -> None:
        self.at(FRI, 10, 0)

    def at(self, day: date, hour: int, minute: int) -> None:
        self._now = datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)

    def now(self) -> datetime:
        return self._now


class _Journal:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> int:
        self.events.append(event)
        return len(self.events)


class _Task:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    def start(self) -> None:
        self._log.append("task.start")

    def stop(self) -> None:
        self._log.append("task.stop")


def _open_day(**machine_kw):
    clock, journal, log = _Clock(), _Journal(), []
    machine = TradingDayMachine(FRI, clock, journal, **machine_kw)
    machine.register_task("t", _Task(log))
    rollover = DayRollover(
        machine,
        before_close=lambda: log.append("flush"),
        final_reconcile=lambda: log.append("reconcile"),
        before_open=lambda: log.append("refresh"),
    )
    return clock, journal, log, machine, rollover


def test_the_day_stays_open_during_the_session() -> None:
    clock, _, log, machine, rollover = _open_day()
    machine.begin_day()
    clock.at(FRI, 15, 29)
    rollover.roll_if_due()
    assert machine.state is S.OPEN
    assert log == ["task.start"]


def test_the_close_flushes_then_stops_tasks_then_reconciles() -> None:
    clock, _, log, machine, rollover = _open_day()
    machine.begin_day()
    clock.at(FRI, 15, 30)
    rollover.roll_if_due()
    assert machine.state is S.RECONCILED
    assert log == ["task.start", "flush", "task.stop", "reconcile"]
    rollover.roll_if_due()  # nothing more to do the same evening
    assert log == ["task.start", "flush", "task.stop", "reconcile"]


def test_a_non_trading_day_does_not_reopen() -> None:
    clock, _, _, machine, rollover = _open_day()
    machine.begin_day()
    clock.at(FRI, 16, 0)
    rollover.roll_if_due()
    clock.at(SAT, 10, 0)
    rollover.roll_if_due()
    assert machine.state is S.RECONCILED
    assert machine.day.session_date == FRI


def test_the_next_trading_day_prepares_then_opens_under_its_own_date() -> None:
    clock, _, log, machine, rollover = _open_day()
    machine.begin_day()
    clock.at(FRI, 16, 0)
    rollover.roll_if_due()
    del log[:]

    clock.at(MON, 8, 59)
    rollover.roll_if_due()
    assert machine.state is S.RECONCILED

    clock.at(MON, 9, 0)
    rollover.roll_if_due()
    assert (machine.state, machine.day.session_date) == (S.PRE_OPEN, MON)
    assert log == ["refresh"]

    clock.at(MON, 9, 15)
    rollover.roll_if_due()
    assert (machine.state, machine.day.session_date) == (S.OPEN, MON)
    assert log == ["refresh", "task.start"]


def test_a_day_left_open_overnight_is_closed_before_the_next_one_opens() -> None:
    clock, _, _, machine, rollover = _open_day()
    machine.begin_day()
    clock.at(MON, 10, 0)  # the process slept through Friday's close
    rollover.roll_if_due()
    assert (machine.state, machine.day.session_date) == (S.OPEN, MON)


def test_a_blocked_open_is_tried_once_a_day() -> None:
    blockers: list[str] = []
    clock, journal, _, machine, rollover = _open_day(
        preconditions={S.OPEN: [lambda: blockers[0] if blockers else None]}
    )
    machine.begin_day()
    clock.at(FRI, 16, 0)
    rollover.roll_if_due()
    blockers.append("startup reconciliation failed")
    clock.at(MON, 9, 15)
    with pytest.raises(Exception, match="startup reconciliation failed"):
        rollover.roll_if_due()
    rollover.roll_if_due()
    assert machine.state is S.PRE_OPEN
    assert sum(isinstance(e, DayTransitionBlocked) for e in journal.events) == 1


def test_a_failed_step_resumes_where_it_stopped() -> None:
    clock, _, _, machine, _ = _open_day()
    calls: list[int] = []

    def _flaky() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("venue down")

    rollover = DayRollover(machine, final_reconcile=_flaky)
    machine.begin_day()
    clock.at(FRI, 15, 31)
    with pytest.raises(RuntimeError):
        rollover.roll_if_due()
    assert machine.state is S.CLOSED
    rollover.roll_if_due()
    assert machine.state is S.RECONCILED


def test_a_day_opened_on_a_holiday_is_closed() -> None:
    clock, journal = _Clock(), _Journal()
    clock.at(SAT, 10, 0)
    machine = TradingDayMachine(SAT, clock, journal)
    machine.begin_day()  # boot opens the day whatever the calendar says
    DayRollover(machine).roll_if_due()
    assert machine.state is S.RECONCILED
