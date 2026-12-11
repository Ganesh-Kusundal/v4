"""One published candle is ingested into the shared BarStore once (R04)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # tests/ is not a package

from test_next_open_bookkeeping import _candle, _Idle, _Recorder
from tradex_analytics.views import AnalyticsRuntime
from tradex_domain import Timeframe
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine


def test_two_strategies_one_symbol_series_length_equals_bars_published() -> None:
    bus = ReactiveBus()
    rt = AnalyticsRuntime()
    engine = ReactiveStrategyEngine(bus, _Recorder(), analytics=rt)
    engine.register(_Idle("a"))
    engine.register(_Idle("b"))
    bars = [_candle("AAA", 100.0 + i, i) for i in range(5)]
    for c in bars:
        bus.publish(c)
    series = rt._store.series(bars[0].instrument.instrument_id, Timeframe.M1)
    assert len(series.candles) == len(bars)
    engine.dispose_all()
