"""Roll a session's closed 1-minute bars up to the timeframe a rule set was validated on.

``BarRollup`` wraps a strategy and feeds it only complete 5m/15m bars, built by
the same rule as the lake reader's ``_qualified_candles`` (same grid, same
aggregate, same bucket-start stamp), so a live run sees the bars a backtest saw.
A bucket is emitted on its last expected minute and only when every expected
minute arrived; a partial bucket is dropped, never padded.

The wrapper owns its analytics runtime: the engine's own view is built on the
1-minute bar it publishes, so the inner strategy is handed a context whose
``analytics`` is computed on the rolled bars only (as in a backtest on 5m data).
``Timeframe.M1`` is a one-slot bucket: the bar passes through, re-stamped to
naive IST, which is what makes a wall-clock rule (square-off) mean IST.
Live, a 1m rule set never sees 15:15-15:29 (the session grid ends at 15:14), while a
backtest on lake days that hold those minutes does.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from tradex_analytics.runtime import AnalyticsRuntime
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

log = logging.getLogger(__name__)


class BarRollup:
    def __init__(self, inner: Any, timeframe: Timeframe) -> None:
        self._inner = inner
        self._timeframe = timeframe
        self._seconds = bucket_seconds(timeframe)
        #: Current bucket only, per instrument: ``(bucket_start, {slot: candle})``.
        self._analytics = AnalyticsRuntime()
        #: Rolled bars emitted so far, across instruments (the engine's ``bar_count`` semantics).
        self._bar_count = 0
        self._open: dict[str, tuple[int, dict[int, Candle]]] = {}
        #: Start of the last bucket emitted, per instrument: nothing at or before it re-emits.
        self._emitted: dict[str, int] = {}
        #: Bars dropped for arriving after their bucket was emitted, per instrument.
        self._dropped: dict[str, int] = {}

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # unset during copy/unpickle: avoid recursion
            raise AttributeError(name)
        return getattr(self._inner, name)

    def on_quote(self, context: Any, quote: Any) -> None:
        return None  # the engine calls this per quote; the inner rule set sees bars only

    def on_bar(self, context: Any, candle: Candle) -> Any:
        wall = to_wall_seconds(candle.timestamp)
        start = bucket_wall_seconds(wall, self._seconds)
        key = str(candle.instrument.instrument_id)
        if start <= self._emitted.get(key, -1):
            # A late or revised bar of an emitted bucket is dropped — counted
            # and logged once per instrument, because a feed that revises
            # history makes live behaviour diverge from the validated window.
            dropped = self._dropped.get(key, 0) + 1
            self._dropped[key] = dropped
            if dropped == 1:
                log.warning(
                    "dropping late/revised %s bar for %s: bucket already emitted "
                    "(%d dropped total)",
                    self._timeframe, key, dropped,
                )
            return None
        held = self._open.get(key)
        if held is not None and start < held[0]:
            return None  # a late bar of a closed bucket must not evict the current one
        # shortcut: out-of-order within a bucket and revisions after emit are not handled.
        if held is None or held[0] != start:
            held = (start, {})
            self._open[key] = held
        held[1][wall] = candle
        expected = bucket_slots(start, self._timeframe)
        if not expected or wall != expected[-1] or not set(expected) <= held[1].keys():
            return None  # the inner strategy's "no signal"
        del self._open[key]
        self._emitted[key] = start
        aggregate = aggregate_candles([held[1][slot] for slot in sorted(held[1])])
        rolled = Candle(
            instrument=candle.instrument,
            timeframe=self._timeframe,
            ohlc=aggregate.ohlc,
            volume=aggregate.volume,
            timestamp=from_wall_seconds(start),
        )
        self._analytics.ingest(rolled)
        self._bar_count += 1
        view = self._analytics.view(rolled.instrument.instrument_id, self._timeframe)
        context = replace(
            context, analytics=view, bar_count=self._bar_count, timestamp=rolled.timestamp
        )
        return self._inner.on_bar(context, rolled)
