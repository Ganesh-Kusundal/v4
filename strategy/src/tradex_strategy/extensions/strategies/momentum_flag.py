"""Extension strategy — momentum breakouts: bull flag and flat top on heavy volume.

Long only, intraday, on 5-minute bars built from 1-minute ones the way
``halftrend_momentum`` builds them.

    volume    the day's volume so far is at least 2x what earlier sessions had
              traded by the same 5-minute bar
    strength  the bar closes above the session's volume-weighted average price
    bull flag a surge of green bars gaining at least 1%, then one to three red
              bars that stay under its high and give back at most half of it,
              then the first green bar to trade above the last red bar's high
    flat top  three bars whose highs are within 0.1% of each other and are the
              day's high, then a green bar that closes above them
    entry     that bar's close; the order fills at the next minute's open
    stop      the low of the pullback (flag) or of the three bars (flat top)
    target    twice the distance to the stop
    refuse    a stop more than 1% away: the trade would need too large a move
    window    entries until 11:15, the first two hours
    exit      stop or target on the order, the first 5-minute bar to close red,
              or the end of the day (decided at 15:14, filled at the 15:15 open)

The source is a day trader's description of US small caps. Three things in it do
not carry over and are this module's choices: the 20-cent stop became 1% of the
price; "sell half at the target" is not done, because the order carries one stop
and one target for the whole position; and the float and news filters are not
applied, because the system holds neither. The trade cap, the daily loss stop
and the size come from ``halftrend_momentum`` unchanged.
"""

from __future__ import annotations

from datetime import time
from decimal import Decimal
from typing import Any

from tradex_domain import Signal, Timeframe
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.ohlcv import aggregate_candles
from tradex_domain.strategy import StrategyContext, StrategySpec

from tradex_strategy.extensions.strategies.halftrend_momentum import (
    _BUY,
    _MIN_BARS_TODAY,
    _SELL,
    _TIME_EXIT,
    HalfTrendMomentumStrategy,
)

MIN_RELATIVE_VOLUME = 2.0
_MIN_SURGE = 0.01
_MAX_SURGE_BARS = 6
_MAX_PULLBACK_BARS = 3
_MAX_RETRACE = 0.5
_FLAT_BARS = 3
_FLAT_TOLERANCE = 0.001
_MAX_RISK = 0.01
_REWARD = 2.0
_ENTRY_STOP = time(11, 15)
_HISTORY_DAYS = 5

Bar = dict[str, float]


def _green(bar: Bar) -> bool:
    return bar["close"] > bar["open"]


def bull_flag(bars: list[Bar]) -> float | None:
    """The stop (the pullback's low) when the last of *bars* breaks out of a flag."""
    last = bars[-1]
    end = len(bars) - 2  # last bar of the pullback
    top = end
    while top >= 0 and end - top < _MAX_PULLBACK_BARS and not _green(bars[top]):
        top -= 1
    pullback = bars[top + 1:-1]
    if not pullback or top < 0 or not _green(bars[top]) or not _green(last):
        return None
    start = top
    while start > 0 and top - start < _MAX_SURGE_BARS - 1 and _green(bars[start - 1]):
        start -= 1
    low, high = bars[start]["low"], bars[top]["high"]
    pull_low = min(bar["low"] for bar in pullback)
    if (
        high - low < _MIN_SURGE * low
        or max(bar["high"] for bar in pullback) > high
        or high - pull_low > _MAX_RETRACE * (high - low)
        or last["high"] <= pullback[-1]["high"]
    ):
        return None
    return min(pull_low, last["low"])


def flat_top(bars: list[Bar]) -> float | None:
    """The stop (the base's low) when the last of *bars*, today's, closes above a flat top."""
    if len(bars) <= _FLAT_BARS:
        return None
    base, last = bars[-_FLAT_BARS - 1:-1], bars[-1]
    highs = [bar["high"] for bar in base]
    top = max(highs)
    if (
        top - min(highs) > _FLAT_TOLERANCE * top
        or max(bar["high"] for bar in bars[:-1]) > top  # not at the day's high
        or not _green(last)
        or last["close"] <= top
    ):
        return None
    return min(bar["low"] for bar in base)


def entry_levels(bars: list[Bar]) -> tuple[float, float] | None:
    """(stop, target) when the last of *bars* is an entry; ``None`` otherwise."""
    close = bars[-1]["close"]
    for stop in (bull_flag(bars), flat_top(bars)):
        if stop is not None and 0 < close - stop <= _MAX_RISK * close:
            return stop, close + _REWARD * (close - stop)
    return None


def relative_volume(today: list[float], earlier: list[list[float]]) -> float | None:
    """Today's cumulative volume over the average of earlier days at the same bar.

    ``None`` when no earlier day reaches this bar or none of them traded.
    """
    at = len(today) - 1
    seen = [day[at] for day in earlier if len(day) > at]
    usual = sum(seen) / len(seen) if seen else 0.0
    return today[at] / usual if usual > 0 else None


class MomentumFlagStrategy(HalfTrendMomentumStrategy):
    """Buy bull flags and flat-top breakouts on at least twice the usual volume.

    Takes the arguments of :class:`HalfTrendMomentumStrategy`. ``flip``,
    ``stop_pct`` and ``target_pct`` are accepted and ignored: this strategy is
    long only, and its stop and target come from the pattern.
    """

    #: No entry from this time on; and whether a red 5-minute bar closes a trade.
    entry_stop = _ENTRY_STOP
    exit_on_red = True

    def __init__(
        self,
        strategy_id: str,
        instrument: Any,
        capital_per_stock: float = 100_000,
        size_pct: float = 0.95,
        entry_start: str | None = None,
        max_trades: int | None = None,
        flip: bool = False,
        max_daily_loss_pct: float = 0.05,
        stop_pct: float | None = None,
        target_pct: float | None = None,
    ) -> None:
        super().__init__(
            strategy_id,
            instrument,
            capital_per_stock=capital_per_stock,
            size_pct=size_pct,
            entry_start=entry_start or "09:20",
            max_trades=max_trades,
            max_daily_loss_pct=max_daily_loss_pct,
        )
        self._today: list[Bar] = []
        self._volume: list[float] = []  # cumulative, per 5-minute bar of today
        self._earlier: list[list[float]] = []
        self._traded = 0.0  # sum of price x volume today, for the VWAP
        self._trigger: tuple[float, float] | None = None
        self._levels: tuple[float, float] | None = None  # of the open trade

    @property
    def spec(self) -> StrategySpec:
        """Declared requirements; the warm-up is in 1-minute bars."""
        return _SPEC

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        """Collect minutes; decide on the last minute of a 5-minute bar."""
        if candle.timeframe is not Timeframe.M1:
            raise ValueError("momentum_flag needs 1-minute bars")
        return super().on_bar(context, candle)

    def _close_bar(self, context: StrategyContext, *, decide: bool) -> Signal | None:
        minutes, self._minutes = self._minutes, []
        candle = aggregate_candles(minutes)
        stamp = to_ist_naive(candle.timestamp)
        if stamp.date() != self._bar_day:
            if self._volume:
                self._earlier = [*self._earlier, self._volume][-_HISTORY_DAYS:]
            self._bar_day = stamp.date()
            self._bars_today = 0
            self._today, self._volume, self._traded = [], [], 0.0
            self._reset_day()
        self._bars_today += 1
        bar = {
            name: float(getattr(candle.ohlc, name).value)
            for name in ("open", "high", "low", "close")
        }
        volume = float(candle.volume.value)
        self._today.append(bar)
        self._bars.append(bar)  # the base class reads the last close from here
        del self._bars[:-2]
        self._volume.append((self._volume[-1] if self._volume else 0.0) + volume)
        self._traded += (bar["high"] + bar["low"] + bar["close"]) / 3 * volume
        self._trigger = None
        heavy = relative_volume(self._volume, self._earlier)
        vwap = self._traded / self._volume[-1] if self._volume[-1] > 0 else None
        if heavy is not None and heavy >= MIN_RELATIVE_VOLUME and vwap and bar["close"] > vwap:
            self._trigger = entry_levels(self._today)
        return self._decide(context, stamp.time()) if decide else None

    def _decide(self, context: StrategyContext, label: time) -> Signal | None:
        position = context.position
        held = position.quantity.value if position is not None else 0
        bar = self._today[-1]
        close = bar["close"]
        if held:
            closing = _SELL if held > 0 else _BUY
            timed = label >= _TIME_EXIT and self._bars_today >= _MIN_BARS_TODAY
            # The order carries the stop and the target. This also closes a trade
            # whose levels the engine dropped because the fill landed outside them.
            broke = self._levels is not None and not self._levels[0] < close < self._levels[1]
            red = self.exit_on_red and bar["close"] < bar["open"]
            if not (timed or broke or red or self._exiting is closing):
                return None
            self._exiting = closing
            reason = "time_exit" if timed else "level_exit" if broke else "red_close"
            return self._emit(context, closing, reason, reduce_only=True)
        self._exiting = None
        self._levels = None
        self._reset_trade()
        if (
            self._trigger is None
            or not self._entry_start <= label < self.entry_stop
            or not self._may_trade()
        ):
            return None
        stop, target = self._trigger
        quantity = Decimal(int(self._notional / Decimal(str(close))))
        if quantity < 1:
            return None
        self._levels = self._trigger
        return self._emit(
            context,
            _BUY,
            "entry",
            quantity=quantity,
            stop=Decimal(str(round(stop, 2))),
            target=Decimal(str(round(target, 2))),
        )


_SPEC = StrategySpec(
    id="momentum_flag",
    version="1.0.0",
    scope="INSTRUMENT",
    timeframes=(Timeframe.M1,),
    warmup_bars=2 * 375,
    required_indicators=(),
)
