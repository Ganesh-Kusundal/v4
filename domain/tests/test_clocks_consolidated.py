"""W2A T3: three clocks, SystemClock is an alias, one wall-clock home."""

from __future__ import annotations

from tradex_domain import clocks, protocols
from tradex_domain.ports import Clock


def test_system_clock_is_an_alias_of_live_clock() -> None:
    assert protocols.SystemClock is clocks.LiveClock
    assert isinstance(clocks.LiveClock(), Clock)

