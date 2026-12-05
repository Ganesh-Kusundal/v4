"""Task 20 item 11: _merge_tail_window precedence.

Reviewer probe (T13 carry): a closed-bar REVISION for an
already-windowed timestamp was ignored — the window's earlier live
entry won via ``setdefault`` and the revised close (4242) never
reached the compute. Prescribed precedence, highest first:
tail (closed lake final) > closed-live revision > forming-live >
window (stale accumulated).
"""

from __future__ import annotations

from tradex_interfaces.routes.stream_indicators import _merge_tail_window


def _bar(t: int, close: float) -> dict:
    return {"time": t, "close": close}


def test_closed_revision_beats_window_entry() -> None:
    merged = _merge_tail_window(
        tail_bars=[],
        window_bars=[_bar(10, 100.0)],
        live_bar=_bar(10, 4242.0),
        live_closed=True,
    )
    assert merged == [_bar(10, 4242.0)]


def test_tail_beats_closed_live_revision() -> None:
    merged = _merge_tail_window(
        tail_bars=[_bar(10, 999.0)],
        window_bars=[_bar(10, 100.0)],
        live_bar=_bar(10, 4242.0),
        live_closed=True,
    )
    assert merged == [_bar(10, 999.0)]


def test_tail_beats_forming_live() -> None:
    merged = _merge_tail_window(
        tail_bars=[_bar(10, 999.0)],
        window_bars=[],
        live_bar=_bar(10, 5.0),
        live_closed=False,
    )
    assert merged == [_bar(10, 999.0)]


def test_forming_live_beats_window_and_fills_gaps() -> None:
    merged = _merge_tail_window(
        tail_bars=[_bar(9, 50.0)],
        window_bars=[_bar(10, 100.0)],
        live_bar=_bar(10, 7.0),
        live_closed=False,
    )
    assert merged == [_bar(9, 50.0), _bar(10, 7.0)]


def test_closed_live_fills_ts_absent_from_tail_and_window() -> None:
    merged = _merge_tail_window(
        tail_bars=[_bar(9, 50.0)],
        window_bars=[],
        live_bar=_bar(10, 4242.0),
        live_closed=True,
    )
    assert merged == [_bar(9, 50.0), _bar(10, 4242.0)]
