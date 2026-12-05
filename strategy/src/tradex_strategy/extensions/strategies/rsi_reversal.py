"""RSI reversal signal strategy (study tier).

BUY when RSI crosses UP through oversold; SELL when RSI crosses DOWN
through overbought — trend-following entries on momentum recovery, the
complement of ``MeanReversionStrategy`` (which fades the extremes).
Long-only gate is the caller's responsibility.
"""
from __future__ import annotations

from typing import Any

from tradex_analytics.indicators import rsi
from tradex_domain import OrderSide, Timeframe
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity
from tradex_domain.strategy import StrategySpec

from tradex_strategy.extensions.strategies.study_base import (
    StudyStrategyBase,
)


class RsiReversalStrategy(StudyStrategyBase):
    spec = StrategySpec(
        id="rsi_reversal",
        required_indicators=("rsi",),
        warmup_bars=15,
        timeframes=(Timeframe.M1,),
    )

    def __init__(
        self,
        strategy_id: str,
        instrument,
        length: int = 14,
        overbought: float = 70.0,
        oversold: float = 30.0,
    ) -> None:
        if length < 2:
            raise ValueError("length must be >= 2")
        if not 0 < oversold < overbought < 100:
            raise ValueError("need 0 < oversold < overbought < 100")
        super().__init__(strategy_id, instrument, warmup=length + 1)
        self._length = length
        self._overbought = overbought
        self._oversold = oversold
        self._prev: float | None = None

    def _on_bar_ready(self, context, candles: list[Any]):
        view = getattr(context, "analytics", None)
        if view is not None:
            values = view.indicator("rsi", period=self._length)["value"]
        else:
            closes = [float(c.ohlc.close.value) for c in candles]
            values = rsi(closes, self._length)
        # Task 20 item 7 consequence: RSI is None while undefined (warmup
        # or a perfectly flat window — avg_gain == avg_loss == 0). The old
        # flat=100.0 pin hid this; float(None) would crash the strategy on
        # any flat tape. Undefined RSI simply emits no signal.
        cur_raw = values[-1] if values else None
        prev_raw = values[-2] if len(values) > 1 else None
        if cur_raw is None or prev_raw is None:
            self._prev = float(cur_raw) if cur_raw is not None else None
            return None
        cur = float(cur_raw)
        prev = float(prev_raw)
        ts = getattr(context, "timestamp", None)
        out = None
        if self._prev is not None:
            if prev <= self._oversold < cur:
                out = self._emit(OrderSide.BUY, "rsi_oversold_recovery", ts)
            elif prev >= self._overbought > cur:
                out = self._emit(OrderSide.SELL, "rsi_overbought_fade", ts)
        self._prev = cur
        return out


rsi_reversal_strategy = RsiReversalStrategy(
    strategy_id="rsi_reversal",
    instrument=Equity.of(ExchangeId.NSE, "RELIANCE"),
)

