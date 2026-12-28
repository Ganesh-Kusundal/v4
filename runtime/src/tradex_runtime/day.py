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
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Protocol, runtime_checkable

from tradex_domain.day import TradingDay
from tradex_domain.enums import DayState
from tradex_domain.events import DayAdvanced, DayTransitionBlocked
from tradex_domain.market_calendar import IST, MARKET_CLOSE, MARKET_OPEN, is_trading_day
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


class DayRollover:
    """Walk the machine through the close and into the next trading day.

    Without it nothing ever advances past OPEN, so a process that stays up
    keeps admitting entries after the close and stamps later days with the
    boot date. Not a machine task: CLOSING stops those, and this must outlive
    the close to reopen the day.

    Each step is retried on the next poll if it raises, and the walk resumes
    from whatever state the machine is in. The hooks cover what CLOSING takes
    away: *before_close* flushes the last bar before its poller is stopped,
    *final_reconcile* is the one reconciliation RECONCILED claims, and
    *before_open* refreshes the instrument master, whose own daemon waits a
    full interval after a restart.
    """

    # shortcut: fixed cash-session hours; SPECIAL_SESSIONS is empty today.
    # Read the session's own bounds here when the first special session lands.
    def __init__(
        self,
        machine: TradingDayMachine,
        *,
        before_close: Callable[[], object] | None = None,
        final_reconcile: Callable[[], object] | None = None,
        before_open: Callable[[], object] | None = None,
        open_at: time = MARKET_OPEN,
        close_at: time = MARKET_CLOSE,
        pre_open_lead: timedelta = timedelta(minutes=15),
        trading_day: Callable[[date], bool] = is_trading_day,
        poll_seconds: float = 30.0,
    ) -> None:
        self._machine = machine
        self._before_close = before_close
        self._final_reconcile = final_reconcile
        self._before_open = before_open
        self._open = open_at
        self._close = close_at
        self._lead = pre_open_lead
        self._trading_day = trading_day
        self._poll = float(poll_seconds)
        self._tried_open: date | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def roll_if_due(self) -> None:
        """One step of the walk. Public so it can be driven without a thread."""
        m = self._machine
        now = m._clock.now()
        if now.tzinfo is not None:
            now = now.astimezone(IST)
        today, clock_time = now.date(), now.time()

        if m.state is S.OPEN and (
            today > m.day.session_date
            or clock_time >= self._close
            or not self._trading_day(today)  # booted on a weekend or holiday
        ):
            if self._before_close is not None:
                self._before_close()
            m.advance(S.CLOSING, reason="session close")
        if m.state is S.CLOSING:
            m.advance(S.CLOSED)
        if m.state is S.CLOSED:
            if self._final_reconcile is not None:
                self._final_reconcile()
            m.advance(S.RECONCILED)

        if not self._trading_day(today) or clock_time >= self._close:
            return
        pre_open = (datetime.combine(today, self._open) - self._lead).time()
        if m.state is S.RECONCILED and today > m.day.session_date and clock_time >= pre_open:
            m.advance(S.PRE_OPEN, session_date=today)
            if self._before_open is not None:
                self._before_open()
        if (
            m.state is S.PRE_OPEN
            and m.day.session_date == today
            and clock_time >= self._open
            and self._tried_open != today
            and not self._stop.is_set()
        ):
            # One attempt a day: a blocked open journals its refusal, and a
            # retry every poll would fill the journal with the same line.
            self._tried_open = today
            m.begin_day()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="day-rollover", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=10.0)

    def _run(self) -> None:
        while not self._stop.wait(self._poll):
            try:
                self.roll_if_due()
            except Exception:  # retried next poll, from the state it reached
                log.warning("day rollover step failed", exc_info=True)


__all__ = [
    "LEGAL_EDGES",
    "DayRollover",
    "DayTask",
    "DayTransitionBlockedError",
    "TradingDayMachine",
    "order_allowed",
]
