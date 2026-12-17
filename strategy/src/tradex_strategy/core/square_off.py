"""Intraday square-off: flatten an open position before the session closes.

``SquareOff`` wraps any strategy. From ``square_off_time`` minus one bar it
drops the inner strategy's signals (still feeding it bars so its indicators
stay warm) and emits one reduce-only exit per calendar day.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any

from tradex_domain import OrderSide, Signal
from tradex_domain.strategy import StrategyContext

from tradex_strategy.core.signal_builder import build_signal

_EARLIEST, _LATEST = time(9, 20), time(15, 25)


def parse_square_off(raw: str) -> time:
    """``HH:MM`` between 09:20 and 15:25, else ``ValueError``."""
    if not re.fullmatch(r"\d{2}:\d{2}", raw):
        raise ValueError(f"square-off time must be HH:MM, got {raw!r}")
    clock = time(int(raw[:2]), int(raw[3:]))  # ValueError on 25:00
    if not _EARLIEST <= clock <= _LATEST:
        raise ValueError(f"square-off time must be within 09:20-15:25, got {raw!r}")
    return clock


class SquareOff:
    def __init__(self, inner: Any, square_off_time: time, interval_seconds: int) -> None:
        self._inner = inner
        self._trigger = (
            datetime.combine(datetime.min, square_off_time) - timedelta(seconds=interval_seconds)
        ).time()
        self._exited: set[tuple[Any, Any]] = set()

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # unset during copy/unpickle: avoid recursion
            raise AttributeError(name)
        return getattr(self._inner, name)

    def reset_after_warmup(self) -> None:
        """Warmup bars were not part of the requested window."""
        self._exited.clear()
        reset = getattr(self._inner, "reset_after_warmup", None)
        if callable(reset):
            reset()

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        signal = self._inner.on_bar(context, candle)
        if candle.timestamp.time() < self._trigger:
            return signal
        day = candle.timestamp.date()
        position = context.position
        if position is None or position.quantity.value == 0:
            return None
        key = (position.instrument.instrument_id, day)
        if key in self._exited:
            return None
        self._exited.add(key)
        side = OrderSide.SELL if position.quantity.value > 0 else OrderSide.BUY
        return build_signal(
            position.instrument, side, "square_off", context.timestamp, reduce_only=True
        )
