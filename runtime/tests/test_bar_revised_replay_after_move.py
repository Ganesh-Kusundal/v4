"""W3B C2: a BarRevised stored before BarFrame moved still replays."""

from __future__ import annotations

import pickle

from tradex_domain.events import BarRevised
from tradex_execution.sqlite_event_store import (
    ALLOWED_PICKLE_CLASSES,
    UnpickleSecurityError,
    _restricted_unpickle,
)
from tradex_market_data.aggregator import BarFrame


def _frame() -> BarFrame:
    return BarFrame(instrument="NSE:RELIANCE", timeframe="1m", time=1789946400,
                    open=1.0, high=2.0, low=0.5, close=1.5, volume=3.0, closed=True)


def test_bar_revised_written_before_move_replays_after(monkeypatch) -> None:
    # Pickle while the class still claims its pre-move home, as an old journal row does.
    monkeypatch.setattr(BarFrame, "__module__", "tradex_market_data.aggregator")
    raw = pickle.dumps(BarRevised(frame=_frame(), reason="late_tick"), protocol=4)
    assert b"tradex_market_data.aggregator" in raw
    monkeypatch.undo()
    event = _restricted_unpickle(raw, ALLOWED_PICKLE_CLASSES)
    assert event.frame == _frame()


def test_unlisted_module_is_still_refused(monkeypatch) -> None:
    import pytest

    monkeypatch.setattr(BarFrame, "__module__", "tradex_runtime.elsewhere")
    monkeypatch.setitem(__import__("sys").modules, "tradex_runtime.elsewhere",
                        __import__("tradex_market_data.aggregator", fromlist=["x"]))
    raw = pickle.dumps(_frame(), protocol=4)
    monkeypatch.undo()
    with pytest.raises(UnpickleSecurityError):
        _restricted_unpickle(raw, ALLOWED_PICKLE_CLASSES)
