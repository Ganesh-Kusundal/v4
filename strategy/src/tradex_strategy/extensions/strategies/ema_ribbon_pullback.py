"""EMA ribbon pullback signal strategy (study tier).

BUY when price pulls back to touch the fastest EMA while the ribbon
(4 EMAs, fast to slow) stays bullish (each above the next); SELL mirrored
for the bearish ribbon (touch from below, each EMA below the next). Uses
the same ``sma_seeded_ema`` compute as the indicator path. Long-only gate
is the caller's responsibility.
"""
from __future__ import annotations

from typing import Any, cast

from tradex_domain import OrderSide, Timeframe
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity
from tradex_domain.strategy import StrategySpec

from tradex_strategy.extensions.strategies.study_base import (
    StudyStrategyBase,
)


class EmaRibbonPullbackStrategy(StudyStrategyBase):
    spec = StrategySpec(
        id="ema_ribbon_pullback",
        required_indicators=("ema",),
        warmup_bars=101,
        timeframes=(Timeframe.M1,),
    )

    def __init__(
        self,
        strategy_id: str,
        instrument,
        lengths: tuple[int, int, int, int] = (9, 21, 50, 100),
    ) -> None:
        if len(lengths) != 4 or any(length <= 0 for length in lengths):
            raise ValueError("need exactly 4 positive lengths")
        if not all(lengths[i] < lengths[i + 1] for i in range(3)):
            raise ValueError("lengths must be strictly increasing")
        super().__init__(strategy_id, instrument, warmup=max(lengths) + 1)
        for i, length in enumerate(lengths):
            self._track(f"e{i}", "ema", period=length)
        self._lengths = tuple(int(length) for length in lengths)

    def _on_bar_ready(self, context, candles: list[Any]):
        closes = [float(c.ohlc.close.value) for c in candles]
        view = getattr(context, "analytics", None)
        if view is not None:
            emas = [
                view.indicator("ema", period=length)["value"]
                for length in self._lengths
            ]
        else:
            emas = [self._tail(f"e{i}")["value"] for i in range(len(self._lengths))]
        fast = emas[0]
        if any(e[-1] is None for e in emas):
            return None
        close = closes[-1]
        bullish = all(
            cast(float, emas[i][-1]) > cast(float, emas[i + 1][-1]) for i in range(3)
        )
        bearish = all(
            cast(float, emas[i][-1]) < cast(float, emas[i + 1][-1]) for i in range(3)
        )
        ts = getattr(context, "timestamp", None)
        if bullish and close <= cast(float, fast[-1]):
            return self._emit(OrderSide.BUY, "ema_ribbon_pullback", ts)
        if bearish and close >= cast(float, fast[-1]):
            return self._emit(OrderSide.SELL, "ema_ribbon_rip", ts)
        return None


ema_ribbon_pullback_strategy = EmaRibbonPullbackStrategy(
    strategy_id="ema_ribbon_pullback",
    instrument=Equity.of(ExchangeId.NSE, "RELIANCE"),
)

