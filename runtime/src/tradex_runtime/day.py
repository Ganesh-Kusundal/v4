"""The trading-day machine (W3C T1).

Moves one ``TradingDay`` through PRE_OPEN -> OPEN -> CLOSING -> CLOSED ->
RECONCILED -> (next day) PRE_OPEN. Every advance is a journalled ``DayAdvanced``;
a refusal is a journalled ``DayTransitionBlocked`` plus ``DayTransitionBlockedError``
and the state holds. Time comes only from the injected clock.

R13: the machine gates *entries* only. ``order_allowed`` is the one place the day
state meets an order, and cancels and risk-reducing orders pass in every state.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Protocol, runtime_checkable

from tradex_domain.day import TradingDay
from tradex_domain.enums import DayState
from tradex_domain.events import DayAdvanced, DayTransitionBlocked
from tradex_domain.ports import Clock, JournalPort

log = logging.getLogger(__name__)

S = DayState


@runtime_checkable
class DayTask(Protocol):
    """A monitor the machine starts and stops with the day (W3C T2).

    ``SessionCloseFlush``, ``InstrumentRefreshScheduler`` and
    ``ReconciliationMonitor`` all satisfy this shape today; ``stop`` may
    take a timeout argument, which is called with none here.
    """

    def start(self) -> None: ...

    def stop(self) -> None: ...


LEGAL_EDGES: frozenset[tuple[DayState, DayState]] = frozenset(
    {
        (S.PRE_OPEN, S.OPEN),
        (S.OPEN, S.CLOSING),
        (S.CLOSING, S.CLOSED),
        (S.CLOSED, S.RECONCILED),
        (S.RECONCILED, S.PRE_OPEN),
    }
)

# A precondition returns None when satisfied, else the reason it failed.
Precondition = Callable[[], str | None]


class DayTransitionBlockedError(Exception):
    """A day transition was refused; ``event`` is the journalled payload."""

    def __init__(self, event: DayTransitionBlocked) -> None:
        super().__init__(f"{event.from_state}->{event.to_state}: {event.reason}")
        self.event = event


def order_allowed(state: DayState, *, risk_increasing: bool) -> bool:
    """Only a risk-increasing entry needs OPEN; exits and cancels always pass."""
    return state is S.OPEN or not risk_increasing


class TradingDayMachine:
    def __init__(
        self,
        session_date: date,
        clock: Clock,
        journal: JournalPort,
        *,
        state: DayState = S.PRE_OPEN,
        preconditions: Mapping[DayState, Sequence[Precondition]] | None = None,
    ) -> None:
        self._day = TradingDay(session_date, state)
        self._clock = clock
        self._journal = journal
        self._pre = preconditions or {}
        self._tasks: dict[str, DayTask] = {}
        self._running: list[str] = []

    @property
    def state(self) -> DayState:
        return self._day.state

    @property
    def day(self) -> TradingDay:
        return self._day

    # -- machine-owned tasks (W3C T2) --------------------------------------

    def register_task(self, name: str, task: DayTask) -> None:
        """Own a monitor: the machine starts/stops it with the day."""
        if name in self._tasks:
            raise ValueError(f"day task {name!r} already registered")
        if not isinstance(task, DayTask):
            raise TypeError(f"day task {name!r} needs start()/stop(): {task!r}")
        self._tasks[name] = task

    def running_tasks(self) -> tuple[str, ...]:
        return tuple(self._running)

    def begin_day(self) -> DayAdvanced:
        """Open the day, then start every registered task.

        A task that fails to start unwinds the ones already started and the
        machine is put back to PRE_OPEN: a day whose monitors are not all
        running is not an open day. Preconditions still gate the edge first
        (a blocked open starts nothing).
        """
        event = self.advance(S.OPEN)
        started: list[str] = []
        try:
            for name, task in self._tasks.items():
                task.start()
                started.append(name)
        except Exception:
            for name in reversed(started):
                self._stop_one(name)
            self._day = TradingDay(self._day.session_date, S.PRE_OPEN)
            raise
        self._running = started
        return event

    def stop_day(self) -> None:
        """Stop every running task, reverse order. Idempotent."""
        running, self._running = self._running, []
        for name in reversed(running):
            self._stop_one(name)

    def _stop_one(self, name: str) -> None:
        try:
            self._tasks[name].stop()
        except Exception:  # pragma: no cover - defensive teardown
            log.warning("day task %s stop failed", name, exc_info=True)

    # -- transitions ---------------------------------------------------------

    def advance(
        self, to: DayState, *, session_date: date | None = None, reason: str = ""
    ) -> DayAdvanced:
        src = self._day.state
        why = self._refusal(src, to, session_date)
        if why is not None:
            blocked = DayTransitionBlocked(
                timestamp=self._clock.now(), from_state=src, to_state=to, reason=why
            )
            self._journal.append(blocked)
            raise DayTransitionBlockedError(blocked)
        new_date = session_date if to is S.PRE_OPEN else self._day.session_date
        assert new_date is not None
        event = DayAdvanced(
            timestamp=self._clock.now(),
            from_state=src,
            to_state=to,
            trading_day=new_date,
            reason=reason,
        )
        self._journal.append(event)  # journal first: a failed append holds the state
        self._day = TradingDay(new_date, to)
        if to is S.CLOSING:
            self.stop_day()
        return event

    def _refusal(self, src: DayState, to: DayState, session_date: date | None) -> str | None:
        if (src, to) not in LEGAL_EDGES:
            return f"illegal transition {src}->{to}"
        if session_date is not None and to is not S.PRE_OPEN:
            return "session_date applies only to the next-day PRE_OPEN advance"
        if to is S.PRE_OPEN and (session_date is None or session_date <= self._day.session_date):
            return "next day needs a later session_date"
        for check in self._pre.get(to, ()):
            if (why := check()) is not None:
                return why
        return None


__all__ = [
    "LEGAL_EDGES",
    "DayTask",
    "DayTransitionBlockedError",
    "TradingDayMachine",
    "order_allowed",
]
