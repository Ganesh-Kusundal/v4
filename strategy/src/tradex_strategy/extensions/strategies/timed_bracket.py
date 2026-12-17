"""Extension strategy — one long trade per session at a fixed clock time.

The intraday screener backtest replays each pick with this: buy at
``entry_time``, leave at the declared stop or target, else at ``exit_time``.

    entry   the bar whose *next* bar is at or after ``entry_time`` (the engine
            fills a signal at the next bar's open, so the fill lands on the
            first bar at or after ``entry_time``)
    stop    signal-bar close x (1 - ``stop_loss_pct``/100)
    target  signal-bar close x (1 + ``target_pct``/100)
    exit    the declared levels (the engine's protective legs), else a SELL
            signalled one bar before ``exit_time``

Long-only and one entry per instance: run one instance per symbol-day.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from tradex_domain import OrderSide, Signal, Timeframe
from tradex_domain.strategy import StrategyContext, StrategySpec

from tradex_strategy.core.signal_builder import build_signal

#: A level this far from the reference cannot trade inside one NSE session
#: (the widest circuit band is 20%).
_UNREACHABLE = 0.5


def _minute_before(clock: time) -> time:
    return (datetime.combine(datetime.min, clock) - timedelta(minutes=1)).time()


class TimedBracketStrategy:
    """Buy at ``entry_time``, exit at stop/target or ``exit_time``."""

    def __init__(
        self,
        strategy_id: str,
        instrument: Any,
        entry_time: time,
        exit_time: time,
        stop_loss_pct: float | None = None,
        target_pct: float | None = None,
    ) -> None:
        if exit_time <= entry_time:
            raise ValueError("exit_time must be after entry_time")
        for name, pct in (("stop_loss_pct", stop_loss_pct), ("target_pct", target_pct)):
            if pct is not None and pct <= 0:
                raise ValueError(f"{name} must be positive")
        self._id = strategy_id
        self._instrument = instrument
        self._signal_entry_from = _minute_before(entry_time)
        self._signal_exit_from = _minute_before(exit_time)
        self._stop_pct = stop_loss_pct
        self._target_pct = target_pct
        self._entered = False
        self._exited = False
        self._signals: list[Signal] = []

    @property
    def strategy_id(self) -> str:
        return self._id

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def instrument(self) -> Any:
        return self._instrument

    @property
    def instruments(self) -> list:
        return [self._instrument.instrument_id]

    @property
    def spec(self) -> StrategySpec:
        return StrategySpec(
            id="timed_bracket",
            required_indicators=(),
            warmup_bars=0,
            timeframes=(Timeframe.M1,),
        )

    @property
    def signals(self) -> list:
        return list(self._signals)

    def on_start(self, context: StrategyContext) -> None:
        """No-op start hook."""

    def on_stop(self, context: StrategyContext) -> None:
        """No-op stop hook."""

    def reset_after_warmup(self) -> None:
        """Warmup bars are not part of the requested session."""
        self._entered = False
        self._exited = False

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        clock = candle.timestamp.time()
        if not self._entered:
            if self._signal_entry_from <= clock < self._signal_exit_from:
                self._entered = True
                return self._entry(float(candle.ohlc.close.value), context.timestamp)
            return None
        if self._exited or clock < self._signal_exit_from:
            return None
        self._exited = True
        position = context.position
        # A protective leg may already have closed the trade; selling again
        # would open a short.
        if position is None or position.quantity.value <= 0:
            return None
        return self._emit(build_signal(
            self._instrument, OrderSide.SELL, "time_exit", context.timestamp,
            reduce_only=True,
        ))

    def on_quote(self, context: StrategyContext, quote: Any) -> Signal | None:
        return None

    def on_depth(self, context: StrategyContext, depth: Any) -> Signal | None:
        return None

    def on_fill(self, context: StrategyContext, fill: Any) -> None:
        """No-op: the open position is read from the context."""

    def on_event(self, event: object) -> None:
        """No-op event hook."""

    def _entry(self, reference: float, timestamp: Any) -> Signal:
        stop = target = None
        if self._stop_pct is not None or self._target_pct is not None:
            # shortcut: the engine carries levels only as a pair, so a lone leg
            # gets an unreachable partner; drop this if lone legs are supported.
            stop_frac = (self._stop_pct or 0) / 100.0 or _UNREACHABLE
            target_frac = (self._target_pct or 0) / 100.0 or _UNREACHABLE
            stop = reference * (1.0 - stop_frac)
            target = reference * (1.0 + target_frac)
        return self._emit(build_signal(
            self._instrument, OrderSide.BUY, "timed_entry", timestamp,
            stop=stop, target=target,
        ))

    def _emit(self, signal: Signal) -> Signal:
        self._signals.append(signal)
        return signal
