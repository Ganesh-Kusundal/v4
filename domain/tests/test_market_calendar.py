"""Pinning tests for the canonical IST/session vocabulary [REF-2]."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from tradex_domain.market_calendar import (
    IST,
    MARKET_CLOSE,
    MARKET_OPEN,
    NSE_HOLIDAYS_2026,
    NSE_HOLIDAYS_2027,
    to_ist_naive,
)


def test_ist_offset() -> None:
    assert IST.utcoffset(datetime(2026, 1, 1, tzinfo=UTC)) == timedelta(hours=5, minutes=30)


def test_to_ist_naive_converts_utc() -> None:
    utc_noon = datetime(2026, 8, 22, 6, 30, tzinfo=UTC)  # 12:00 IST
    assert to_ist_naive(utc_noon) == datetime(2026, 8, 22, 12, 0)


def test_to_ist_naive_passthrough_naive() -> None:
    naive = datetime(2026, 8, 22, 12, 0)
    assert to_ist_naive(naive) == naive


def test_market_hours_pinned() -> None:
    assert (MARKET_OPEN, MARKET_CLOSE) == (time(9, 15), time(15, 30))


def test_normalize_symbol_flag() -> None:
    from tradex_domain.value_objects import normalize_symbol

    # public default preserves wire behavior (strip suffixes)
    assert normalize_symbol(" reliance-eq ") == "RELIANCE"
    # InstrumentId path opts out: raw underlying preserved
    assert normalize_symbol("reliance-eq", strip_provider_suffixes=False) == "RELIANCE-EQ"


def test_nse_holidays_2026_are_dates() -> None:
    # Every entry must be a weekday (weekend closures are unreachable here).
    for d in NSE_HOLIDAYS_2026:
        assert isinstance(d, date)
        assert d.weekday() < 5


def test_nse_holidays_2026_seeded_from_store_evidence() -> None:
    # Empirically confirmed market-wide closures: zero bars across every
    # tracked symbol even after a clean Dhan backfill.
    assert date(2026, 5, 28) in NSE_HOLIDAYS_2026
    assert date(2026, 6, 26) in NSE_HOLIDAYS_2026
    # Same evidence, found 2026-12-14: a sync over 9-30 Nov could not converge
    # while these two were read as missing sessions for all 500 symbols.
    assert {date(2026, 11, 10), date(2026, 11, 24)} <= NSE_HOLIDAYS_2026
    # 16 weekday closures in the published 2026 list, Christmas included.
    assert date(2026, 12, 25) in NSE_HOLIDAYS_2026
    assert len(NSE_HOLIDAYS_2026) == 16


def test_nse_holidays_2027_match_the_circular() -> None:
    """The 10 weekday closures in NSE/CMTR/78111 (22 Dec 2026), with NSE's own weekdays."""
    published = {
        date(2027, 1, 26): "Tuesday",
        date(2027, 3, 10): "Wednesday",
        date(2027, 3, 22): "Monday",
        date(2027, 3, 26): "Friday",
        date(2027, 4, 14): "Wednesday",
        date(2027, 4, 15): "Thursday",
        date(2027, 4, 19): "Monday",
        date(2027, 5, 17): "Monday",
        date(2027, 6, 16): "Wednesday",
        date(2027, 10, 29): "Friday",
    }
    assert NSE_HOLIDAYS_2027 == set(published)
    assert {d: d.strftime("%A") for d in NSE_HOLIDAYS_2027} == published


def test_is_market_open_takes_an_explicit_instant() -> None:
    """The calendar no longer reads a clock; aware input is judged on IST wall time."""
    from tradex_domain.market_calendar import NSETradingCalendar

    cal = NSETradingCalendar()
    # 04:30 UTC == 10:00 IST: open. Judged on UTC wall time (04:30) it would not be.
    assert cal.is_market_open(datetime(2026, 8, 6, 4, 30, tzinfo=UTC).astimezone(IST)) is True
    assert cal.is_market_open(datetime(2026, 8, 6, 16, 0, tzinfo=IST)) is False


def test_is_session_includes_both_edges() -> None:
    from tradex_domain.market_calendar import is_session
    assert is_session(datetime(2026, 8, 6, 9, 15)) is True
    assert is_session(datetime(2026, 8, 6, 15, 30)) is True
    assert is_session(datetime(2026, 8, 6, 9, 14)) is False
    assert is_session(datetime(2026, 8, 6, 15, 31)) is False
