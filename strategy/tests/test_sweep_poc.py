"""The sweep + point-of-control rules, on hand-made 5-minute bars."""

from __future__ import annotations

import pytest
from tradex_strategy.extensions.strategies.sweep_poc import _STOP_BUFFER, _Side, point_of_control

# Closes: up to a swing high, down to a swing low, up to a higher high (the
# structure is up), back down, then bar 16 dips under the swing low and closes
# back above it. The impulse runs to 108; most of its volume traded near 100.3,
# and the last bar is the green one after price came back there.
CLOSES = [100, 101, 102, 103, 102, 101, 100, 101, 102, 103, 104, 105, 104, 103, 102, 101,
          100.5, 102, 104, 106, 108, 107, 106, 105, 104, 103, 102, 101, 100.6, 101.5]
SWEEP = 16
SWEEP_LOW = 99.0


def _bars(mirror: bool = False) -> list[dict[str, float]]:
    bars, before = [], 100.0
    for i, close in enumerate(CLOSES):
        low = SWEEP_LOW if i == SWEEP else min(before, close) - 0.2
        bar = {"open": before, "high": max(before, close) + 0.2, "low": low, "close": close}
        if mirror:  # the same tape upside down, around 200
            bar = {"open": 200 - bar["open"], "high": 200 - bar["low"],
                   "low": 200 - bar["high"], "close": 200 - bar["close"]}
        bars.append(bar)
        before = close
    return bars


def _entries(sign: int, bars: list[dict[str, float]]) -> list[tuple[int, float, float]]:
    side, found = _Side(sign), []
    minutes = [[(b["low"], b["high"], 100.0)] for b in bars]
    for n in range(1, len(bars) + 1):
        levels = side.update(bars[:n], minutes[:n])
        if levels:
            found.append((n - 1, *levels))
    return found


def test_point_of_control_is_the_row_with_the_most_volume():
    quiet = [(100.0, 124.0, 24.0)]  # one unit in each of 24 rows
    assert point_of_control([*quiet, (110.0, 110.5, 50.0)]) == pytest.approx((110.0, 111.0))
    assert point_of_control([(100.0, 100.0, 5.0)]) is None  # no height
    assert point_of_control([(100.0, 124.0, 0.0)]) is None  # no volume


def test_long_after_a_swept_low_enters_on_the_pullback_with_levels_from_the_structure():
    bars = _bars()
    (at, stop, target), = _entries(1, bars)
    assert at > SWEEP + 4  # after the impulse high was confirmed, not on the way up
    assert bars[at]["close"] > bars[at]["open"]  # a green reaction bar
    assert stop == pytest.approx(SWEEP_LOW * (1 - _STOP_BUFFER))
    assert target == pytest.approx(108.2)  # the impulse high: no older swing high above it
    assert stop < bars[at]["close"] < target
    assert _entries(-1, bars) == []  # nothing to short on this tape


def test_the_short_side_is_the_mirror_image():
    (at, stop, target), = _entries(1, _bars())
    (m_at, m_stop, m_target), = _entries(-1, _bars(mirror=True))
    assert m_at == at
    assert m_target == pytest.approx(200 - target)
    assert m_stop == pytest.approx((200 - SWEEP_LOW) * (1 + _STOP_BUFFER))


def test_an_entry_does_not_depend_on_later_bars():
    bars = _bars()
    (at, *_), = _entries(1, bars)
    assert _entries(1, bars[:at + 1]) == _entries(1, bars)
    assert _entries(1, bars[:at]) == []


def test_a_close_under_the_swept_low_cancels_the_setup():
    bars = _bars()
    bars[SWEEP + 1] = {"open": 100.5, "high": 100.7, "low": 98.0, "close": 98.5}
    assert _entries(1, bars[:SWEEP + 2]) == []
    side = _Side(1)
    for n in range(1, SWEEP + 3):
        side.update(bars[:n], [[(b["low"], b["high"], 100.0)] for b in bars[:n]])
    assert side.setup is None
