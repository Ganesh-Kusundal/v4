"""W2A T4: multi-year calendar and the one session predicate."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from pathlib import Path

from tradex_domain import market_calendar as mc


def test_calendar_covers_2026_and_2027() -> None:
    assert mc.HOLIDAY_STATUS == {2026: "verified", 2027: "verified"}
    # The sync guard accepts exactly the years with a verified list.
    assert mc.NSE_HOLIDAY_YEARS == {2026, 2027}
    assert mc.NSE_HOLIDAYS == mc.HOLIDAYS_BY_YEAR[2026] | mc.HOLIDAYS_BY_YEAR[2027]


def test_callers_use_every_year_not_one() -> None:
    """A caller holding one year's set trades straight through the next year's holidays."""
    root = Path(__file__).resolve().parents[2]
    files = [*root.glob("*/src/**/*.py"), *root.glob("trading/scripts/*.py")]
    assert len(files) > 100
    assert [
        str(f.relative_to(root))
        for f in files
        if f.name != "market_calendar.py" and re.search(r"NSE_HOLIDAYS_\d", f.read_text())
    ] == []


def test_2027_holiday_is_not_a_trading_day() -> None:
    assert not mc.is_trading_day(date(2027, 3, 10))  # Wednesday, Id-Ul-Fitr
    assert not mc.is_session(datetime(2027, 3, 10, 10, 0))
    assert mc.is_trading_day(date(2027, 3, 9)) and mc.is_trading_day(date(2027, 3, 11))


def test_2027_muhurat_day_has_no_session_until_nse_notifies_the_timings() -> None:
    muhurat = date(2027, 10, 29)  # Friday, Diwali Laxmi Pujan
    assert muhurat not in mc.SPECIAL_SESSIONS
    assert not mc.is_trading_day(muhurat)


def test_is_session_is_the_one_predicate() -> None:
    assert mc.is_session(datetime(2027, 3, 2, 10, 0))  # Tuesday, naive IST
    assert mc.is_session(datetime(2027, 3, 2, 4, 30, tzinfo=UTC))  # 10:00 IST
    assert not mc.is_session(datetime(2027, 3, 2, 9, 14))
    assert not mc.is_session(datetime(2027, 3, 2, 15, 31))
    assert not mc.is_session(datetime(2027, 3, 6, 10, 0))  # Saturday
    assert not mc.is_session(datetime(2026, 5, 28, 10, 0))  # confirmed 2026 holiday
    assert mc.is_trading_day(date(2027, 3, 2)) and not mc.is_trading_day(date(2026, 5, 28))


def test_special_session_overrides_weekend_hours(monkeypatch) -> None:
    sunday = date(2027, 11, 7)
    monkeypatch.setitem(mc.SPECIAL_SESSIONS, sunday, (time(18, 15), time(19, 15)))
    assert mc.is_session(datetime(2027, 11, 7, 18, 30))
    assert not mc.is_session(datetime(2027, 11, 7, 10, 0))
    assert mc.is_trading_day(sunday)
