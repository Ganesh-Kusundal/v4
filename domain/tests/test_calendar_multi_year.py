"""W2A T4: multi-year calendar and the one session predicate."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

from tradex_domain import market_calendar as mc


def test_calendar_covers_2027() -> None:
    assert 2027 in mc.HOLIDAYS_BY_YEAR
    # No 2027 holiday circular is on record in this repo, so none is invented:
    # the year is declared, empty, and marked unverified rather than "clean".
    assert mc.HOLIDAY_STATUS[2027] == "unverified"
    assert mc.HOLIDAYS_BY_YEAR[2027] == frozenset()
    assert mc.HOLIDAY_STATUS[2026] == "verified"
    # A verified-only guard (sync) must still refuse 2027 until evidence lands.
    assert 2027 not in mc.NSE_HOLIDAY_YEARS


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
