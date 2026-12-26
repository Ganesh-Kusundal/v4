"""Single-source market session calendar.

Owns the only copy of ``09:15`` / ``15:30`` and MCX ``09:00``/``23:30``
wall-clock bounds.  Previously this literal was triplicated in
``trading/runtime/calendar.py``, ``trading/datalake/parquet_storage.py`` and
``brokers/dhan/_marketdata.py`` — a textbook shotgun-surgery literal.

Ponytail: one file, stdlib only, no broker/trading import.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

# NSE/BSE cash session (IST wall time)
MARKET_OPEN: time = time(9, 15)
MARKET_CLOSE: time = time(15, 30)

# Canonical Indian market timezone (moved here from ``tradex_domain.constants``
# so the calendar owns the one copy its session bounds are read in).
#
# A fixed +05:30 offset, deliberately not ``ZoneInfo("Asia/Kolkata")``. The two
# agree on every instant after 1945 (India has observed no DST since), but a
# ``ZoneInfo`` answers ``utcoffset(None)`` with ``None`` because its offset is
# date-dependent, and callers that ask the zone for its offset without a
# datetime get nothing back. A fixed offset answers, which is what the session
# grid arithmetic relies on.
IST = timezone(timedelta(hours=5, minutes=30))


def to_ist_naive(dt: datetime) -> datetime:
    """Normalize a timestamp to tz-naive IST (the datalake storage contract).

    Naive input passes through untouched (assumed already IST); aware input is
    converted from its source zone to IST and stripped of tzinfo.
    """
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(IST).replace(tzinfo=None)

MARKET_OPEN_STR: str = "09:15:00"
MARKET_CLOSE_STR: str = "15:30:00"

# Per-exchange Dhan intraday session bounds (v2 parity).  Unknown exchange
# falls back to the cash defaults above.
DHAN_SEGMENT_OPEN: dict[str, str] = {"MCX_COMM": "09:00:00", "NSE_COMM": "09:00:00"}
DHAN_SEGMENT_CLOSE: dict[str, str] = {"MCX_COMM": "23:30:00", "NSE_COMM": "23:30:00"}

#: NSE cash-market trading holidays for 2026 (weekday sessions with no
#: trading across the exchange).  Sources: the official NSE 2026 holiday
#: circular (Maharashtra Day, Ganesh Chaturthi, Gandhi Jayanti, Dussehra)
#: plus empirical datalake confirmations (Bakri Id, Muharram).  Extend as
#: new closures are confirmed — do not guess.
#: The nine dates before May and in November were added 2026-12-14 on lake
#: evidence: no bar for any of the 500 universe symbols, and 10/24 Nov came
#: back empty from both Dhan and Upstox. Without them every sync over those
#: days asked for sessions no venue can serve and never converged. They, and
#: 25 Dec, match the 16-date list published for circular NSE/CMTR/71775
#: (amended by NSE/CMTR/72260 for 15 Jan), read from third-party copies.
NSE_HOLIDAYS_2026: frozenset = frozenset({
    date(2026, 1, 15),
    date(2026, 1, 26),
    date(2026, 3, 3),
    date(2026, 3, 26),
    date(2026, 3, 31),
    date(2026, 4, 3),
    date(2026, 4, 14),
    date(2026, 5, 1),
    date(2026, 5, 28),
    date(2026, 6, 26),
    date(2026, 9, 14),
    date(2026, 10, 2),
    date(2026, 10, 20),
    date(2026, 11, 10),
    date(2026, 11, 24),
    date(2026, 12, 25),
})

#: NSE cash-market trading holidays for 2027, all 10 weekday closures in NSE's
#: own circular NSE/CMTR/78111 (22 December 2026, "Trading holidays for the
#: calendar year 2027"):
#: https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf
#: The nine holidays it lists on a Saturday or Sunday are not repeated here.
#: Extend or amend only from a later NSE circular — do not guess.
NSE_HOLIDAYS_2027: frozenset = frozenset({
    date(2027, 1, 26),  # Republic Day
    date(2027, 3, 10),  # Id-Ul-Fitr (Ramadan Eid)
    date(2027, 3, 22),  # Holi
    date(2027, 3, 26),  # Good Friday
    date(2027, 4, 14),  # Dr. Baba Saheb Ambedkar Jayanti
    date(2027, 4, 15),  # Shri Ram Navami
    date(2027, 4, 19),  # Shri Mahavir Jayanti
    date(2027, 5, 17),  # Bakri Id
    date(2027, 6, 16),  # Muharram
    date(2027, 10, 29),  # Diwali Laxmi Pujan (Muhurat session, see SPECIAL_SESSIONS)
})

#: Every year on record. Callers use this, not one year's set, so a window or a
#: running session that crosses a year end keeps its holidays.
NSE_HOLIDAYS: frozenset = NSE_HOLIDAYS_2026 | NSE_HOLIDAYS_2027

#: Calendar years ``NSE_HOLIDAYS`` speaks for. A sync over any other year
#: would read every exchange holiday as a missing session, so callers refuse it.
NSE_HOLIDAY_YEARS: frozenset = frozenset({2026, 2027})

#: Holiday sets by calendar year, with how much each is trusted. A year marked
#: ``unverified`` is declared (so a lookup does not KeyError) but its set is
#: empty because no circular is on record in this repo: dates are never guessed.
#: Add a year's dates and flip its status together, with the evidence.
HOLIDAYS_BY_YEAR: dict[int, frozenset] = {
    2026: NSE_HOLIDAYS_2026,
    2027: NSE_HOLIDAYS_2027,
}
HOLIDAY_STATUS: dict[int, str] = {2026: "verified", 2027: "verified"}

#: Special (e.g. Muhurat) sessions by date -> (open, close) IST. They override the
#: weekday/holiday rule for that date. None are verified yet, so none are listed.
#: NSE/CMTR/78111 puts 2027's Muhurat session on Friday 29 October, with timings
#: "notified subsequently". That day is also a listed holiday, and callers that
#: test ``NSE_HOLIDAYS`` directly will still skip it once it is added here.
SPECIAL_SESSIONS: dict[date, tuple[time, time]] = {}


def is_trading_day(d: date) -> bool:
    """Weekday that is not a known holiday, or a listed special session."""
    if d in SPECIAL_SESSIONS:
        return True
    return d.weekday() < 5 and d not in HOLIDAYS_BY_YEAR.get(d.year, frozenset())


def is_session(ts: datetime) -> bool:
    """The one session predicate: is *ts* inside a cash-market session?

    Naive input is IST wall clock (the datalake contract); aware input is
    converted. Bounds are inclusive, as in ``NSETradingCalendar.is_market_open``.
    """
    ist = to_ist_naive(ts)
    if not is_trading_day(ist.date()):
        return False
    open_, close = SPECIAL_SESSIONS.get(ist.date(), (MARKET_OPEN, MARKET_CLOSE))
    return open_ <= ist.time() <= close


class NSETradingCalendar:
    """NSE/BSE trading calendar utilities.

    Moved here from the deleted ``trading_calendar`` module so the session
    bounds and the calendar that reads them share one owner.

    Standard market hours: 09:15 to 15:30 IST, Monday to Friday. Exchange
    holidays are passed as a set of ``date`` values (e.g. from an annual
    NSE holiday list); a holiday is not a trading day even on a weekday,
    so ``is_trading_day``/``next_trading_day``/``is_market_open`` all
    respect it.
    """

    # Standard market hours (IST) — single-sourced from this module.
    _MARKET_OPEN = MARKET_OPEN
    _MARKET_CLOSE = MARKET_CLOSE

    def __init__(self, holidays: set[date] | None = None) -> None:
        """Create a calendar.

        Parameters
        ----------
        holidays : set[date] | None
            Exchange holiday dates (weekdays on which the market is closed).
            Defaults to no holidays — weekday-only behavior.
        """
        self._holidays = frozenset(holidays) if holidays else frozenset()

    def is_trading_day(self, dt: date) -> bool:
        """Check if the given date is a trading day (weekday, not a holiday)."""
        # Monday=0, Sunday=6
        return dt.weekday() < 5 and dt not in self._holidays

    def next_trading_day(self, dt: date) -> date:
        """Get the next trading day after the given date."""
        next_day = dt + timedelta(days=1)
        while not self.is_trading_day(next_day):
            next_day += timedelta(days=1)
        return next_day

    def market_open_time(self) -> time:
        """Get the market open time (09:15 IST)."""
        return self._MARKET_OPEN

    def market_close_time(self) -> time:
        """Get the market close time (15:30 IST)."""
        return self._MARKET_CLOSE

    def is_market_open(self, dt: datetime) -> bool:
        """Check if the market is open at *dt* (weekday + 09:15-15:30 IST).

        *dt* is required: asking "now" is the caller's clock, not this module's.
        """
        if not self.is_trading_day(dt.date()):
            return False

        current_time = dt.time()
        return self._MARKET_OPEN <= current_time <= self._MARKET_CLOSE


__all__ = [
    "DHAN_SEGMENT_CLOSE",
    "DHAN_SEGMENT_OPEN",
    "IST",
    "MARKET_CLOSE",
    "MARKET_CLOSE_STR",
    "MARKET_OPEN",
    "MARKET_OPEN_STR",
    "NSETradingCalendar",
    "HOLIDAYS_BY_YEAR",
    "HOLIDAY_STATUS",
    "NSE_HOLIDAYS",
    "NSE_HOLIDAYS_2026",
    "NSE_HOLIDAYS_2027",
    "NSE_HOLIDAY_YEARS",
    "SPECIAL_SESSIONS",
    "is_session",
    "is_trading_day",
    "to_ist_naive",
]
