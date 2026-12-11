"""W2A T3: three clocks, SystemClock is an alias, one wall-clock home."""

from __future__ import annotations

from pathlib import Path

import tradex_domain
from tradex_domain import clocks, protocols
from tradex_domain.ports import Clock


def test_system_clock_is_an_alias_of_live_clock() -> None:
    assert protocols.SystemClock is clocks.LiveClock
    assert isinstance(clocks.LiveClock(), Clock)



def test_live_clock_is_the_only_wall_clock_in_domain() -> None:
    src = Path(tradex_domain.__file__).parent
    offenders = {
        p.name for p in src.glob("*.py")
        if "datetime.now(" in p.read_text() and p.name != "clocks.py"
    }
    assert not offenders, f"wall-clock reads outside LiveClock: {sorted(offenders)}"


def test_timestamps_are_required_not_defaulted() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    import pytest

    from tradex_domain.enums import OrderSide
    from tradex_domain.events import KillSwitchReset
    from tradex_domain.execution import Fill
    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.market_builder import build_depth
    from tradex_domain.market_calendar import NSETradingCalendar
    from tradex_domain.value_objects import OrderId, Price, Quantity

    inst = Equity.of("NSE", "TCS")
    p = Price(value=Decimal(1))
    with pytest.raises(TypeError):
        KillSwitchReset()
    with pytest.raises(TypeError):
        Fill(OrderId("o"), inst, OrderSide.BUY, Quantity(value=Decimal(1)), p)
    with pytest.raises(TypeError):
        Quote(instrument=inst, ltp=p)
    with pytest.raises(TypeError):
        NSETradingCalendar().is_market_open()
    with pytest.raises(RuntimeError):
        clocks.ReplayClock().now()  # nothing to replay and no wall clock to fall back on
    assert build_depth(inst, bids_raw=[], asks_raw=[]).timestamp is None  # not stamped with "now"
    assert KillSwitchReset(timestamp=datetime(2026, 1, 1, tzinfo=UTC)).timestamp.year == 2026
