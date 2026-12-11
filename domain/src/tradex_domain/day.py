"""Trading-day and kill-switch state as pure values (W2A T1).

``DayState`` is the lifecycle of one trading day; the machine that moves it
lives in the runtime. ``KillState`` is the safety state folded from the journal's
kill-switch events, so a restart rebuilds exactly what the engine rebuilds.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from tradex_domain.events import (
    DomainEvent,
    KillSwitchReset,
    KillSwitchTripped,
    LiveOrdersArmed,
    LiveOrdersDisarmed,
)


class DayState(StrEnum):
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"
    RECONCILED = "RECONCILED"


@dataclass(frozen=True, slots=True)
class TradingDay:
    """One exchange session and where it is in its lifecycle."""

    session_date: date
    state: DayState = DayState.PRE_OPEN


@dataclass(frozen=True, slots=True)
class KillState:
    """Kill-switch and live-arming state.

    ``from_events`` mirrors the engine's boot rebuild: a trip halts and disarms,
    a reset clears the halt only (arming is a separate step), arm/disarm toggle
    admission. No safety events means untripped and disarmed.
    """

    tripped: bool = False
    reason: str = ""
    live_armed: bool = False

    @classmethod
    def from_events(cls, events: Iterable[DomainEvent]) -> KillState:
        state = cls()
        for event in events:
            if isinstance(event, KillSwitchTripped):
                state = cls(tripped=True, reason=event.reason, live_armed=False)
            elif isinstance(event, KillSwitchReset):
                state = cls(tripped=False, reason="", live_armed=state.live_armed)
            elif isinstance(event, LiveOrdersArmed):
                state = cls(state.tripped, state.reason, True)
            elif isinstance(event, LiveOrdersDisarmed):
                state = cls(state.tripped, state.reason, False)
        return state

    @property
    def orders_allowed(self) -> bool:
        return self.live_armed and not self.tripped


__all__ = ["DayState", "KillState", "TradingDay"]
