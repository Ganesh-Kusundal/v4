"""Extension strategy — liquidity sweep, then a pullback to the impulse's point of control.

Intraday, on 5-minute bars built from 1-minute ones the way ``halftrend_momentum``
builds them. The long rules are below; the short side is their mirror image.

    pools     a swing low (lowest low of 3 bars each side) is resting sell-side
              liquidity until a bar trades below it; a swing high is buy-side
              liquidity until a bar trades above it. Pools are kept two sessions.
    sweep     a bar trades below a swing low and closes back above it, while the
              last swing high is above the one before it (the structure is up)
    impulse   the next swing high after the sweep, at least 0.5% above its low
    profile   volume by price of the 1-minute bars from the sweep to that high,
              in 24 rows; the row with the most volume is the point of control,
              and that whole row is the entry zone
    entry     a bar that trades into the zone and closes green at or above it;
              the order fills at the next minute's open
    stop      0.05% below the sweep's low
    target    the nearest untouched swing high at or above the impulse high, or
              the impulse high itself
    cancel    a close below the sweep's low; a new high before the pullback moves
              the profile to the next swing high
    exit      stop or target on the order, or the end of the day (decided at
              15:14, filled at the 15:15 open)

The source (a short video) gives no stop, no session filter and no minimum
impulse; those three numbers are this module's choices. Entries, the trade cap,
the daily loss stop and the size come from ``halftrend_momentum`` unchanged, so
the two strategies can be compared on the same picks.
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
    _ENTRY_END,
    _MIN_BARS_TODAY,
    _SELL,
    _TIME_EXIT,
    HalfTrendMomentumStrategy,
)

_PIVOT = 3  # 5-minute bars each side of a swing
_POOL_BARS = 150  # two sessions; an older swing is no longer a pool
_ROWS = 24  # rows of the fixed-range volume profile
_MIN_IMPULSE = 0.005
_STOP_BUFFER = 0.0005

Bar = dict[str, float]
Minute = tuple[float, float, float]  # low, high, volume


def point_of_control(minutes: list[Minute]) -> tuple[float, float] | None:
    """The price row of *minutes* that traded the most volume, as (low, high).

    A minute's volume is spread evenly over the rows its range touches. ``None``
    when nothing traded or the range has no height.
    """
    low = min(m[0] for m in minutes)
    high = max(m[1] for m in minutes)
    height = (high - low) / _ROWS
    if height <= 0:
        return None
    rows = [0.0] * _ROWS
    for lo, hi, volume in minutes:
        first = min(int((lo - low) / height), _ROWS - 1)
        last = min(int((hi - low) / height), _ROWS - 1)
        for row in range(first, last + 1):
            rows[row] += volume / (last - first + 1)
    if max(rows) <= 0:
        return None
    row = rows.index(max(rows))
    return low + row * height, low + (row + 1) * height


class _Side:
    """One direction. Prices are multiplied by ``sign``, so every rule reads as the long one."""

    def __init__(self, sign: int) -> None:
        self.sign = sign
        self.lows: list[tuple[int, float]] = []  # untouched swing lows: (bar index, level)
        self.highs: list[tuple[int, float]] = []
        self.last_highs: list[float] = []  # the two latest swing highs, touched or not
        self.setup: dict[str, Any] | None = None

    def _view(self, bar: Bar) -> tuple[float, float, float, float]:
        """(low, high, open, close) of *bar* as this side sees it."""
        s = self.sign
        if s > 0:
            return bar["low"], bar["high"], bar["open"], bar["close"]
        return -bar["high"], -bar["low"], -bar["open"], -bar["close"]

    def update(self, bars: list[Bar], minutes: list[list[Minute]]) -> tuple[float, float] | None:
        """Take in the last of *bars*; (stop, target) in real prices when it is an entry."""
        last = len(bars) - 1
        lo, hi, opened, close = self._view(bars[-1])
        pivot = last - _PIVOT
        new_high = None
        if pivot >= _PIVOT:
            window = [self._view(b) for b in bars[pivot - _PIVOT:]]
            p_lo, p_hi = window[_PIVOT][0], window[_PIVOT][1]
            before, after = window[:_PIVOT], window[_PIVOT + 1:]
            # Of bars with the same extreme only the first is the swing.
            if p_hi > max(w[1] for w in before) and p_hi >= max(w[1] for w in after):
                new_high = p_hi
                self.highs.append((pivot, p_hi))
                self.last_highs = [*self.last_highs[-1:], p_hi]
            if p_lo < min(w[0] for w in before) and p_lo <= min(w[0] for w in after):
                self.lows.append((pivot, p_lo))
        oldest = last - _POOL_BARS
        swept = [level for i, level in self.lows if i >= oldest and lo < level]
        self.lows = [(i, level) for i, level in self.lows if i >= oldest and lo >= level]
        self.highs = [(i, level) for i, level in self.highs if i >= oldest and hi <= level]

        entry = None
        setup = self.setup
        if setup is not None and close < setup["low"]:
            setup = self.setup = None
        if setup is not None:
            if setup["high"] is not None and hi > setup["high"]:
                setup["high"] = None  # the impulse is still running: wait for its next swing high
            if setup["high"] is None:
                setup["low"] = min(setup["low"], lo)
                if (
                    new_high is not None
                    and pivot >= setup["start"]
                    and new_high - setup["low"] >= _MIN_IMPULSE * abs(setup["low"])
                ):
                    zone = point_of_control(
                        [m for chunk in minutes[setup["start"]:pivot + 1] for m in chunk]
                    )
                    if zone is None:
                        setup = self.setup = None
                    else:
                        a, b = zone[0] * self.sign, zone[1] * self.sign
                        setup["high"], setup["zone"] = new_high, (min(a, b), max(a, b))
            if setup is not None and setup["high"] is not None:
                zone_lo, zone_hi = setup["zone"]
                if lo <= zone_hi and close > opened and close >= zone_lo:
                    above = [level for _, level in self.highs if level >= setup["high"]]
                    stop = setup["low"] - _STOP_BUFFER * abs(setup["low"])
                    target = min(above, default=setup["high"])
                    if stop < close < target:
                        entry = (stop * self.sign, target * self.sign)
                    self.setup = None
        elif (
            swept
            and close > min(swept)
            and len(self.last_highs) == 2
            and self.last_highs[1] > self.last_highs[0]
        ):
            self.setup = {"low": lo, "start": last, "high": None, "zone": None}
        return entry


class SweepPocStrategy(HalfTrendMomentumStrategy):
    """Trade one instrument on liquidity sweeps and pullbacks to the point of control.

    Takes the arguments of :class:`HalfTrendMomentumStrategy`. ``flip``,
    ``stop_pct`` and ``target_pct`` are accepted and ignored: this strategy never
    reverses, and its stop and target come from the sweep and the liquidity above.

    shortcut: bars are kept for the life of the instance (75 a session), which
    suits a day run and a one-day paper session; trim them with an index offset
    if an instance ever runs for months.
    """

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
            entry_start=entry_start,
            max_trades=max_trades,
            max_daily_loss_pct=max_daily_loss_pct,
        )
        self._bar_minutes: list[list[Minute]] = []
        self._sides = (_Side(1), _Side(-1))
        self._trigger: tuple[int, float, float] | None = None  # sign, stop, target
        self._levels: tuple[int, float, float] | None = None  # of the open trade

    @property
    def spec(self) -> StrategySpec:
        """Declared requirements; the warm-up is in 1-minute bars."""
        return _SPEC

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        """Collect minutes; decide on the last minute of a 5-minute bar."""
        if candle.timeframe is not Timeframe.M1:
            raise ValueError("sweep_poc needs 1-minute bars")
        return super().on_bar(context, candle)

    def _close_bar(self, context: StrategyContext, *, decide: bool) -> Signal | None:
        minutes, self._minutes = self._minutes, []
        bar = aggregate_candles(minutes)
        stamp = to_ist_naive(bar.timestamp)
        if stamp.date() != self._bar_day:
            self._bar_day = stamp.date()
            self._bars_today = 0
            self._reset_day()
            for side in self._sides:
                side.setup = None  # a setup does not carry over the night
        self._bars_today += 1
        self._bars.append({
            name: float(getattr(bar.ohlc, name).value) for name in ("open", "high", "low", "close")
        })
        self._bar_minutes.append([
            (float(m.ohlc.low.value), float(m.ohlc.high.value), float(m.volume.value))
            for m in minutes
        ])
        self._trigger = None
        for side in self._sides:
            levels = side.update(self._bars, self._bar_minutes)
            if levels is not None and self._trigger is None:
                self._trigger = (side.sign, *levels)
        return self._decide(context, stamp.time()) if decide else None

    def _decide(self, context: StrategyContext, label: time) -> Signal | None:
        position = context.position
        held = position.quantity.value if position is not None else 0
        close = self._bars[-1]["close"]
        if held:
            closing = _SELL if held > 0 else _BUY
            timed = label >= _TIME_EXIT and self._bars_today >= _MIN_BARS_TODAY
            # The order carries the stop and the target. This closes a trade whose
            # levels the engine dropped because the fill landed outside them.
            broke = False
            if self._levels is not None:
                sign, stop, target = self._levels
                broke = (close - stop) * sign <= 0 or (close - target) * sign >= 0
            if not (timed or broke or self._exiting is closing):
                return None
            self._exiting = closing
            return self._emit(
                context, closing, "time_exit" if timed else "level_exit", reduce_only=True
            )
        self._exiting = None
        self._levels = None
        self._reset_trade()
        if (
            self._trigger is None
            or not self._entry_start <= label < _ENTRY_END
            or not self._may_trade()
        ):
            return None
        sign, stop, target = self._trigger
        quantity = Decimal(int(self._notional / Decimal(str(close))))
        if quantity < 1:
            return None
        self._levels = self._trigger
        return self._emit(
            context,
            _BUY if sign > 0 else _SELL,
            "entry",
            quantity=quantity,
            stop=Decimal(str(round(stop, 2))),
            target=Decimal(str(round(target, 2))),
        )


_SPEC = StrategySpec(
    id="sweep_poc",
    version="1.0.0",
    scope="INSTRUMENT",
    timeframes=(Timeframe.M1,),
    warmup_bars=2 * 375,
    required_indicators=(),
)
