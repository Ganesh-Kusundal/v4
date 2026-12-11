"""W2A T3/T12: three clocks, SystemClock is an alias, one wall-clock home."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import tradex_domain
from tradex_domain import clocks, protocols
from tradex_domain.enums import OrderSide
from tradex_domain.events import KillSwitchReset
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.market_builder import build_depth
from tradex_domain.market_calendar import NSETradingCalendar
from tradex_domain.ports import Clock
from tradex_domain.value_objects import OrderId, Price, Quantity


def test_system_clock_is_an_alias_of_live_clock() -> None:
    assert protocols.SystemClock is clocks.LiveClock
    assert isinstance(clocks.LiveClock(), Clock)


# T12b (required timestamps on DomainEvent/Fill/Quote) is held back: ~1000 caller
# sites in execution/runtime/brokers/strategy construct these without one. The
# patch is .superpowers/sdd/W2A-T12b-required-timestamps.patch; apply it together
# with the caller fixes and delete this mark (strict, so a pass says so).
_T12B = pytest.mark.xfail(strict=True, reason="W2A T12b: required timestamps held for INT")


@_T12B
def test_live_clock_is_the_only_wall_clock_in_domain() -> None:
    src = Path(tradex_domain.__file__).parent
    offenders = {
        p.name
        for p in src.glob("*.py")
        if "datetime.now(" in p.read_text() and p.name != "clocks.py"
    }
    assert not offenders, f"wall-clock reads outside LiveClock: {sorted(offenders)}"


@_T12B
def test_event_fill_quote_timestamps_are_required() -> None:
    inst = Equity.of("NSE", "TCS")
    p = Price(value=Decimal(1))
    with pytest.raises(TypeError):
        KillSwitchReset()
    with pytest.raises(TypeError):
        Fill(OrderId("o"), inst, OrderSide.BUY, Quantity(value=Decimal(1)), p)
    with pytest.raises(TypeError):
        Quote(instrument=inst, ltp=p)


def test_calendar_replay_clock_and_depth_do_not_read_the_wall_clock() -> None:
    inst = Equity.of("NSE", "TCS")
    with pytest.raises(TypeError):
        NSETradingCalendar().is_market_open()  # type: ignore[call-arg]
    with pytest.raises(RuntimeError):
        clocks.ReplayClock().now()  # nothing to replay and no wall clock to fall back on
    assert build_depth(inst, bids_raw=[], asks_raw=[]).timestamp is None  # not stamped "now"
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    replay = clocks.ReplayClock()
    replay.feed(stamp)
    replay.advance(stamp)
    assert replay.now() == stamp
