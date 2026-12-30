"""Long-only EMA crossover strategy with an ATR protective stop (no trail).

Rules:
    entry   BUY when EMA(fast) crosses strictly above EMA(slow) while flat.
            Declares a protective ``Bracket`` with:
              stop    max(0.05, close - stop_atr * ATR(atr_period))
              target  close * 5.0  (far target so EMA cross-down governs exits)
              trail   None
    exit    SELL (reduce-only) when EMA(fast) crosses strictly below EMA(slow)
            while holding a long position, or earlier via the engine's stop leg.

Indicator source:
    Reads ``ema`` and ``atr`` from ``context.analytics`` (the shared
    ``AnalyticsView``) in every pipeline mode (backtest, replay, paper, live).
    When ``context.analytics`` is ``None`` (standalone unit tests / parity gate
    direct-call leg), uses an exact pure-Python SMA-seeded EMA and Wilder ATR
    with zero concrete ``tradex_analytics`` imports so the strategy stays a
    pure leaf extension.
"""

from __future__ import annotations

from typing import Any

from tradex_domain import OrderSide, Signal, Timeframe
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity
from tradex_domain.strategy import StrategyContext, StrategySpec

from tradex_strategy.core.definitions import StrategyDefinition
from tradex_strategy.core.signal_builder import build_signal, register_strategy

_MIN_STOP_PRICE = 0.05
_FAR_TARGET_MULT = 5.0


class _SmaSeededEma:
    """Incremental SMA-seeded EMA matching ``tradex_analytics._sma_seeded_ema``."""

    __slots__ = ("_period", "_k", "_seed", "_value")

    def __init__(self, period: int) -> None:
        self._period = period
        self._k = 2.0 / (period + 1)
        self._seed: list[float] = []
        self._value: float | None = None

    def update(self, value: float) -> float | None:
        if self._value is None:
            self._seed.append(value)
            if len(self._seed) == self._period:
                self._value = sum(self._seed) / self._period
                self._seed.clear()
            return self._value
        self._value = value * self._k + self._value * (1.0 - self._k)
        return self._value


class _WilderAtr:
    """Incremental Wilder ATR matching ``tradex_analytics.atr``."""

    __slots__ = ("_period", "_prev_close", "_seed", "_value")

    def __init__(self, period: int) -> None:
        self._period = period
        self._prev_close: float | None = None
        self._seed: list[float] = []
        self._value: float | None = None

    def update(self, high: float, low: float, close: float) -> float | None:
        if self._prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
        self._prev_close = close
        if self._value is None:
            self._seed.append(tr)
            if len(self._seed) == self._period:
                self._value = sum(self._seed) / self._period
                self._seed.clear()
            return self._value
        self._value = (self._value * (self._period - 1) + tr) / self._period
        return self._value


class EmaCrossLongStrategy:
    """Long-only EMA crossover with a declared ATR protective stop."""

    def __init__(
        self,
        strategy_id: str,
        instrument: Any,
        fast: int = 20,
        slow: int = 50,
        atr_period: int = 14,
        stop_atr: float = 2.5,
    ) -> None:
        if fast < 1 or slow < 2 or fast >= slow:
            raise ValueError("need 1 <= fast < slow")
        if atr_period < 1:
            raise ValueError("atr_period must be >= 1")
        if stop_atr <= 0:
            raise ValueError("stop_atr must be > 0")
        self._id = strategy_id
        self._instrument = instrument
        self._fast = int(fast)
        self._slow = int(slow)
        self._atr_period = int(atr_period)
        self._stop_atr = float(stop_atr)
        self._fast_ema = _SmaSeededEma(self._fast)
        self._slow_ema = _SmaSeededEma(self._slow)
        self._atr = _WilderAtr(self._atr_period)
        self._prev_diff: float | None = None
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
            id="ema_cross_long",
            version=self.version,
            scope="INSTRUMENT",
            timeframes=(Timeframe.D1,),
            warmup_bars=max(self._slow, self._atr_period) + 1,
            required_indicators=("ema", "atr"),
        )

    @property
    def signals(self) -> list[Signal]:
        return list(self._signals)

    def on_start(self, context: StrategyContext) -> None:
        """No-op start hook."""

    def on_stop(self, context: StrategyContext) -> None:
        """No-op stop hook."""

    def reset_after_warmup(self) -> None:
        """Keep indicator state warm across the warmup boundary."""

    def on_quote(self, context: StrategyContext, quote: Any) -> Signal | None:
        return None

    def on_depth(self, context: StrategyContext, depth: Any) -> Signal | None:
        return None

    def on_fill(self, context: StrategyContext, fill: Any) -> None:
        """Position state is read directly from ``context.position``."""

    def on_event(self, event: object) -> None:
        """No-op event hook."""

    def _indicators(
        self, context: StrategyContext, candle: Any
    ) -> tuple[float | None, float | None, float | None]:
        high = float(candle.ohlc.high.value)
        low = float(candle.ohlc.low.value)
        close = float(candle.ohlc.close.value)
        # Always advance local fallback state only if no view is supplied;
        # in pipeline modes context.analytics is always wired and single-sourced.
        view = getattr(context, "analytics", None)
        if view is not None:
            fast_val = view.indicator("ema", period=self._fast)["value"][-1]
            slow_val = view.indicator("ema", period=self._slow)["value"][-1]
            atr_val = view.indicator("atr", period=self._atr_period)["value"][-1]
            return fast_val, slow_val, atr_val
        return (
            self._fast_ema.update(close),
            self._slow_ema.update(close),
            self._atr.update(high, low, close),
        )

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        fast_val, slow_val, atr_val = self._indicators(context, candle)
        if fast_val is None or slow_val is None:
            return None
        diff = fast_val - slow_val
        prev, self._prev_diff = self._prev_diff, diff
        if prev is None:
            return None

        pos = getattr(context, "position", None)
        has_long = pos is not None and pos.quantity.value > 0
        ts = getattr(context, "timestamp", None) or getattr(candle, "timestamp", None)

        if not has_long and prev <= 0 < diff:
            if atr_val is None or atr_val <= 0:
                return None
            close = float(candle.ohlc.close.value)
            stop = round(max(_MIN_STOP_PRICE, close - self._stop_atr * atr_val), 2)
            target = round(close * _FAR_TARGET_MULT, 2)
            return self._emit(OrderSide.BUY, "ema_cross_up", ts, stop=stop, target=target)

        if has_long and prev >= 0 > diff:
            return self._emit(OrderSide.SELL, "ema_cross_down", ts, reduce_only=True)

        return None

    def _emit(
        self,
        direction: OrderSide,
        reason: str,
        timestamp: Any,
        *,
        stop: float | None = None,
        target: float | None = None,
        reduce_only: bool = False,
    ) -> Signal:
        signal = build_signal(
            self._instrument,
            direction,
            reason,
            timestamp,
            stop=stop,
            target=target,
            reduce_only=reduce_only,
        )
        self._signals.append(signal)
        return signal


ema_cross_long_strategy = EmaCrossLongStrategy(
    strategy_id="ema_cross_long",
    instrument=Equity.of(ExchangeId.NSE, "RELIANCE"),
)
register_strategy("ema_cross_long", ema_cross_long_strategy)


ema_cross_long_definition = StrategyDefinition(
    spec=StrategySpec(
        id="ema_cross_long",
        version="1.0.0",
        scope="INSTRUMENT",
        timeframes=(Timeframe.D1,),
        warmup_bars=51,
        required_indicators=("ema", "atr"),
    ),
    create=lambda instrument, strategy_id="ema_cross_long", **config: EmaCrossLongStrategy(
        strategy_id=strategy_id, instrument=instrument, **config
    ),
)
