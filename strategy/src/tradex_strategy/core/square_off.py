"""Intraday square-off: flatten an open position before the session closes.

``SquareOff`` wraps any strategy. From ``square_off_time`` minus one bar it
drops the inner strategy's signals (still feeding it bars so its indicators
stay warm) and emits reduce-only exits whenever ``context.position`` still
shows an open position. The position is the source of truth: an exit signal
is retried on later bars until a fill actually leaves the position flat, and
at most one exit attempt is emitted per instrument per bar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from tradex_domain import OrderSide, Signal
from tradex_domain.market_calendar import to_ist_naive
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


@dataclass(slots=True)
class _DayState:
    """What one instrument did on the current calendar day."""

    last_open: bool = False
    trigger_bar_seen: bool = False
    last_attempt_at: datetime | None = None


class SquareOff:
    def __init__(self, inner: Any, square_off_time: time, interval_seconds: int) -> None:
        self._inner = inner
        self._trigger = (
            datetime.combine(datetime.min, square_off_time) - timedelta(seconds=interval_seconds)
        ).time()
        self._current_day: date | None = None
        #: Per-instrument state for the current day only; cleared on a date
        #: roll (or after ``finalize``), so a long multi-day run is bounded.
        self._day_state: dict[str, _DayState] = {}
        self._open_at_day_end: int = 0
        #: Day counts keyed by failure reason (fixed key set, bounded).
        self._failure_days: dict[str, int] = {}

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # unset during copy/unpickle: avoid recursion
            raise AttributeError(name)
        return getattr(self._inner, name)

    def reset_after_warmup(self) -> None:
        """Warmup bars were not part of the requested window."""
        self._current_day = None
        self._day_state.clear()
        self._open_at_day_end = 0
        self._failure_days.clear()
        reset = getattr(self._inner, "reset_after_warmup", None)
        if callable(reset):
            reset()

    @property
    def trigger_time(self) -> time:
        """First bar time at which entries are dropped and exits are due."""
        return self._trigger

    @property
    def open_at_day_end(self) -> int:
        """Trading days whose last observed bar still had an open position."""
        return self._open_at_day_end

    @property
    def square_off_reasons(self) -> dict[str, int]:
        """Failure-day counts by reason (``square_off_unfilled``/``missing_trigger_bar``)."""
        return dict(self._failure_days)

    @property
    def square_off_unfilled(self) -> int:
        """Days where a trigger bar was seen but the position stayed open."""
        return self._failure_days.get("square_off_unfilled", 0)

    @property
    def square_off_missing_bar(self) -> int:
        """Days with an open position and no bar at/after the trigger (gap/half day)."""
        return self._failure_days.get("missing_trigger_bar", 0)

    @property
    def square_off_failed(self) -> int:
        """Days left open at the close despite square-off being configured."""
        return self._open_at_day_end

    @property
    def square_off_reason(self) -> str | None:
        unfilled = self._failure_days.get("square_off_unfilled", 0)
        missing = self._failure_days.get("missing_trigger_bar", 0)
        if unfilled and missing:
            return "square_off_unfilled,missing_trigger_bar"
        if unfilled:
            return "square_off_unfilled"
        if missing:
            return "missing_trigger_bar"
        return None

    def finalize(self) -> None:
        """Close the current day's diagnostics (called at run end)."""
        self._finalize_day()
        self._current_day = None

    def _finalize_day(self) -> None:
        if not self._day_state:
            return
        any_open = False
        reasons: set[str] = set()
        for state in self._day_state.values():
            if not state.last_open:
                continue
            any_open = True
            reasons.add(
                "square_off_unfilled" if state.trigger_bar_seen else "missing_trigger_bar"
            )
        if any_open:
            self._open_at_day_end += 1
            for reason in reasons:
                self._failure_days[reason] = self._failure_days.get(reason, 0) + 1
        self._day_state.clear()

    def _roll_day(self, day: date) -> None:
        if self._current_day is None:
            self._current_day = day
            return
        if day != self._current_day:
            self._finalize_day()
            self._current_day = day

    @staticmethod
    def _instrument_key(candle: Any, position: Any) -> str | None:
        instrument = getattr(position, "instrument", None) if position is not None else None
        if instrument is None:
            instrument = getattr(candle, "instrument", None)
        if instrument is None:
            return None
        raw = getattr(instrument, "instrument_id", instrument)
        return str(raw)

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        # Feed the inner strategy every bar so its indicators stay warm.
        signal = self._inner.on_bar(context, candle)
        # Session clocks are IST wall time; an aware-UTC candle must be
        # normalized first or the trigger compares against the wrong clock.
        timestamp = to_ist_naive(candle.timestamp)
        day = timestamp.date()
        self._roll_day(day)
        clock = timestamp.time()
        position = context.position
        quantity = position.quantity.value if position is not None else 0
        is_open = quantity != 0
        key = self._instrument_key(candle, position)
        state: _DayState | None = None
        if key is not None:
            state = self._day_state.get(key)
            if state is None:
                state = _DayState()
                self._day_state[key] = state
            state.last_open = is_open
            if clock >= self._trigger:
                state.trigger_bar_seen = True

        if clock < self._trigger:
            return signal

        # At or after the trigger the inner strategy's entries are dropped.
        if not is_open:
            return None
        if state is not None:
            # Never emit two exit attempts for the same instrument on one bar;
            # the next bar retries if the position is still open.
            if state.last_attempt_at == timestamp:
                return None
            state.last_attempt_at = timestamp
        side = OrderSide.SELL if quantity > 0 else OrderSide.BUY
        return build_signal(
            position.instrument, side, "square_off", context.timestamp, reduce_only=True
        )
