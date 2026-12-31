"""Extension strategy — multi-timeframe: buy a 5-minute bounce inside a 1-hour zone.

Long only, intraday. The higher timeframes say where to trade, the 5-minute bar when.

    bias      not decided here: the stocks it is given are already above their
              20-day average and up on the day (tick lab's momentum pick rule)
    zone      a 1-hour fair value gap: three hourly bars where the third's low is
              above the first's high. The space between is the zone, until a later
              hour trades below its bottom
    entry     a green 5-minute bar whose low is inside a zone, on at least 1.5x
              the average volume of today's last ten bars; it fills at the next
              minute's open
    stop      that bar's low
    target    twice the distance to the stop
    refuse    a stop more than 1% away, and a buy with an hourly swing high closer
              above it than the stop is below: that is buying into resistance
    window    entries until 14:30
    exit      stop or target on the order, or the end of the day. A red bar does
              not close the trade

The source names the layers and leaves the rest open. The gap as the zone, the
bar's low as the stop, 2:1, the 1.5x volume and the swing high as resistance are
this module's choices. A 4-hour bar is not used: an NSE session is six hours, so
the daily bias and the hourly zones are the two higher layers. The 5-minute bars,
the trade cap, the daily loss stop and the size come from ``momentum_flag``.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from tradex_domain import Signal, Timeframe
from tradex_domain.market_calendar import MARKET_OPEN, to_ist_naive
from tradex_domain.ohlcv import aggregate_candles
from tradex_domain.strategy import StrategyContext, StrategySpec

from tradex_strategy.extensions.strategies.momentum_flag import Bar, MomentumFlagStrategy

MIN_BAR_VOLUME = 1.5
_VOLUME_BARS = 10
_MIN_VOLUME_BARS = 3
_MAX_RISK = 0.01
_REWARD = 2.0
#: About nine sessions of hourly bars: older zones are forgotten.
_MAX_HOURS = 63

Zone = tuple[float, float]


def fair_value_gaps(hours: list[Bar]) -> list[Zone]:
    """(bottom, top) of every bullish gap in *hours* that no later bar traded below."""
    zones = []
    for i in range(len(hours) - 2):
        bottom, top = hours[i]["high"], hours[i + 2]["low"]
        if top > bottom and all(bar["low"] > bottom for bar in hours[i + 3:]):
            zones.append((bottom, top))
    return zones


def resistances(hours: list[Bar]) -> list[float]:
    """Hourly highs with a lower high on both sides."""
    return [
        bar["high"]
        for before, bar, after in zip(hours, hours[1:], hours[2:], strict=False)
        if bar["high"] > before["high"] and bar["high"] > after["high"]
    ]


def zone_entry(
    bars: list[Bar], volumes: list[float], zones: list[Zone], levels: list[float]
) -> tuple[float, float] | None:
    """(stop, target) when the last of today's 5-minute *bars* bounces in a zone.

    *volumes* are those bars' own; *levels* are resistance prices.
    """
    last, before = bars[-1], volumes[-_VOLUME_BARS - 1:-1]
    close, stop = last["close"], last["low"]
    risk = close - stop
    if (
        len(before) < _MIN_VOLUME_BARS
        or volumes[-1] < MIN_BAR_VOLUME * sum(before) / len(before)
        or close <= last["open"]
        or not 0 < risk <= _MAX_RISK * close
        or not any(bottom <= stop <= top for bottom, top in zones)
        or any(close < level < close + risk for level in levels)
    ):
        return None
    return stop, close + _REWARD * risk


class MtfZoneStrategy(MomentumFlagStrategy):
    """Buy a 5-minute bounce inside a 1-hour fair value gap; see the module."""

    entry_stop = time(14, 30)
    exit_on_red = False

    def __init__(self, strategy_id: str, instrument: Any, **settings: Any) -> None:
        super().__init__(strategy_id, instrument, **settings)
        self._hours: list[Bar] = []  # finished ones
        self._hour: tuple[Any, Bar] | None = None  # the open one, with its (day, hour)
        self._zones: list[Zone] = []
        self._resistances: list[float] = []

    @property
    def spec(self) -> StrategySpec:
        """Declared requirements; the warm-up is in 1-minute bars."""
        return _SPEC

    def _close_bar(self, context: StrategyContext, *, decide: bool) -> Signal | None:
        stamp = to_ist_naive(aggregate_candles(self._minutes).timestamp)
        super()._close_bar(context, decide=False)
        self._add_to_hour(stamp, self._today[-1])
        totals = [0.0, *self._volume]
        volumes = [after - before for before, after in zip(totals, self._volume, strict=False)]
        self._trigger = zone_entry(self._today, volumes, self._zones, self._resistances)
        return self._decide(context, stamp.time()) if decide else None

    def _add_to_hour(self, stamp: datetime, bar: Bar) -> None:
        opened = datetime.combine(stamp.date(), MARKET_OPEN)
        key = (stamp.date(), (stamp - opened).seconds // 3600)
        if self._hour is not None and self._hour[0] == key:
            hour = self._hour[1]
            hour["high"] = max(hour["high"], bar["high"])
            hour["low"] = min(hour["low"], bar["low"])
            hour["close"] = bar["close"]
            return
        if self._hour is not None:
            self._hours = [*self._hours, self._hour[1]][-_MAX_HOURS:]
            self._zones = fair_value_gaps(self._hours)
            self._resistances = resistances(self._hours)
        self._hour = (key, dict(bar))


_SPEC = StrategySpec(
    id="mtf_zone",
    version="1.0.0",
    scope="INSTRUMENT",
    timeframes=(Timeframe.M1,),
    warmup_bars=2 * 375,
    required_indicators=(),
)
