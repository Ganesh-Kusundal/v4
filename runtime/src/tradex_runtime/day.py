"""The trading-day machine (W3C T1).

Moves one ``TradingDay`` through PRE_OPEN -> OPEN -> CLOSING -> CLOSED ->
RECONCILED -> (next day) PRE_OPEN. Every advance is a journalled ``DayAdvanced``;
a refusal is a journalled ``DayTransitionBlocked`` plus ``DayTransitionBlockedError``
and the state holds. Time comes only from the injected clock.

R13: the machine gates *entries* only. ``order_allowed`` is the one place the day
state meets an order, and cancels and risk-reducing orders pass in every state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date

from tradex_domain.day import TradingDay
from tradex_domain.enums import DayState
from tradex_domain.events import DayAdvanced, DayTransitionBlocked
from tradex_domain.ports import Clock, JournalPort

S = DayState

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

    @property
    def state(self) -> DayState:
        return self._day.state

    @property
    def day(self) -> TradingDay:
        return self._day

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
        return event

    def _refusal(self, src: DayState, to: DayState, session_date: date | None) -> str | None:
        if (src, to) not in LEGAL_EDGES:
            return f"illegal transition {src}->{to}"
        if to is S.PRE_OPEN and (session_date is None or session_date <= self._day.session_date):
            return "next day needs a later session_date"
        for check in self._pre.get(to, ()):
            if (why := check()) is not None:
                return why
        return None


__all__ = [
    "LEGAL_EDGES",
    "DayTransitionBlockedError",
    "TradingDayMachine",
    "order_allowed",
]
