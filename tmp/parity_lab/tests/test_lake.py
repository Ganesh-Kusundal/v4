"""The loader returns the session's bars and nothing else, whatever the lake holds for the day."""
from datetime import date, time

import pytest

from conftest import load_1m


@pytest.mark.parametrize("sym,day", [
    ("MRPL", date(2026, 7, 17)),       # the lake has a stray bar stamped 15:30 (the 10:00 bar, 5.5 hours late)
    ("MAHABANK", date(2026, 12, 16)),  # the lake stores this afternoon as kind "EQ", not "equity"
])
def test_day_is_the_whole_session_and_only_the_session(sym, day):
    m1 = load_1m(sym, day, days=1)
    assert len(m1) == 375
    assert m1.index[0].time() == time(9, 15) and m1.index[-1].time() == time(15, 29)
