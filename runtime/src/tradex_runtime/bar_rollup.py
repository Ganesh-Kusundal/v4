"""Roll a session's closed 1-minute bars up to the timeframe a rule set was validated on.

``BarRollup`` wraps a strategy and feeds it only complete 5m/15m bars, built by
the same rule as the lake reader's ``_qualified_candles`` (same grid, same
aggregate, same bucket-start stamp), so a live run sees the bars a backtest saw.
A bucket is emitted on its last expected minute and only when every expected
minute arrived; a partial bucket is dropped, never padded.
"""

from __future__ import annotations

from typing import Any

from tradex_domain.enums import Timeframe
from tradex_domain.market import Candle
from tradex_domain.ohlcv import aggregate_candles
from tradex_domain.timeframe import (
    bucket_seconds,
    bucket_wall_seconds,
    from_wall_seconds,
    to_wall_seconds,
)
from tradex_market_data.market_provider import bucket_slots


class BarRollup:
    def __init__(self, inner: Any, timeframe: Timeframe) -> None:
        self._inner = inner
        self._timeframe = timeframe
        self._seconds = bucket_seconds(timeframe)
        #: Current bucket only, per instrument: ``(bucket_start, {slot: candle})``.
        self._open: dict[str, tuple[int, dict[int, Candle]]] = {}

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # unset during copy/unpickle: avoid recursion
            raise AttributeError(name)
        return getattr(self._inner, name)

    def on_bar(self, context: Any, candle: Candle) -> Any:
        wall = to_wall_seconds(candle.timestamp)
        start = bucket_wall_seconds(wall, self._seconds)
        key = str(candle.instrument.instrument_id)
        held = self._open.get(key)
        if held is None or held[0] != start:
            held = (start, {})
            self._open[key] = held
        held[1][wall] = candle
        expected = bucket_slots(start, self._timeframe)
        if not expected or wall != expected[-1] or not set(expected) <= held[1].keys():
            return None  # the inner strategy's "no signal"
        del self._open[key]
        aggregate = aggregate_candles([held[1][slot] for slot in sorted(held[1])])
        return self._inner.on_bar(
            context,
            Candle(
                instrument=candle.instrument,
                timeframe=self._timeframe,
                ohlc=aggregate.ohlc,
                volume=aggregate.volume,
                timestamp=from_wall_seconds(start),
            ),
        )
