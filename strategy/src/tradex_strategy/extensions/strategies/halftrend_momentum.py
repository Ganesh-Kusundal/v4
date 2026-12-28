"""Extension strategy — HalfTrend flips and pullbacks on 5-minute bars, intraday.

The native form of tick lab's HalfTrend profile without a trailing stop. It
reads 1-minute bars, builds 5-minute bars from 09:15 itself, and decides only on
the last minute of a 5-minute bar, so a ``next_open`` order fills at the first
minute of the next one.

    entry    trend flip, or a small pullback to the HalfTrend line, from
             ``entry_start`` until 14:00
    first    the day's first entry never goes against its own candle: a long on
             a red candle waits for a green one while the trend still agrees
    exit     the opposite flip, or the end of the day: decided at 15:14, filled at the 15:15 open
    reverse  after a flip exit, unless the closed trade lost money
    caps     four trades a day, three once one has lost; none after the day's
             loss reaches ``max_daily_loss_pct`` of the capital

The HalfTrend is computed here: ``context.analytics`` holds the pipeline's
1-minute bars, and this strategy reads 5-minute ones. A test pins it to the native
``halftrend`` indicator.

By default there is no stop and no target. With ``stop_pct`` and ``target_pct``
every entry declares both, measured from the price it was decided on, and the
engine carries them onto the order. It is long and short: the run must allow
shorts (``allow_short``) or every short is refused.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, time
from decimal import Decimal
from typing import Any

from tradex_domain import OrderSide, Signal, Timeframe
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.ohlcv import aggregate_candles
from tradex_domain.strategy import StrategyContext, StrategySpec
from tradex_domain.value_objects import Quantity

from tradex_strategy.core.definitions import StrategyDefinition
from tradex_strategy.core.signal_builder import build_signal, register_strategy

_BUY, _SELL = OrderSide.BUY, OrderSide.SELL
_BUCKET_MINUTES = 5
_SESSION_START = time(9, 15)
_LAST_MINUTE = time(15, 29)
_ENTRY_END = time(14, 0)
_TIME_EXIT = time(15, 10)  # the 15:10 bar closes at 15:14, so the exit fills at the 15:15 open
_MIN_BARS = 100  # 5-minute bars before the first entry, earlier days included
_MIN_BARS_TODAY = 10  # before a time exit
#: Bounds the work per decision; 20 sessions, twice what the day run feeds.
_MAX_BARS = 1500
_PULLBACK = 0.005
#: shortcut: fees do not reach ``on_fill``, so the "did it lose" test charges
#: 2.5 bps a side; read the real fee when ``Fill.fees`` is populated.
_COST_PER_SIDE = Decimal("0.00025")


class HalfTrendMomentumStrategy:
    """Trade one instrument on the HalfTrend of its 5-minute bars."""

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
        """Initialize the strategy.

        Args:
            strategy_id: Unique identifier for this strategy.
            instrument: Instrument to trade.
            capital_per_stock: Cash this instrument may use; no leverage.
            size_pct: Share of that cash put into each trade.
            entry_start: ``HH:MM``, no entries before it; ``None`` is 09:50.
            max_trades: Trades a day; ``None`` is four, three after a loss.
            flip: Reverse on every opposite flip, also after a losing trade.
            max_daily_loss_pct: Day loss, as a share of the capital, that stops
                new entries.
            stop_pct: Stop distance in percent of the entry price (1.0 is 1%).
            target_pct: Target distance in percent. Give both or neither: the
                engine and the venue only carry the pair.
        """
        if capital_per_stock <= 0:
            raise ValueError("capital_per_stock must be positive")
        if not 0 < size_pct <= 1:
            raise ValueError("size_pct must be above 0 and at most 1")
        if max_trades is not None and max_trades < 1:
            raise ValueError("max_trades must be at least 1")
        if max_daily_loss_pct <= 0:
            raise ValueError("max_daily_loss_pct must be positive")
        if (stop_pct is None) != (target_pct is None):
            raise ValueError("stop_pct and target_pct must be given together")
        for name, value in (("stop_pct", stop_pct), ("target_pct", target_pct)):
            if value is not None and not 0 < value < 100:
                raise ValueError(f"{name} must be above 0 and below 100")
        self._id = strategy_id
        self._instrument = instrument
        self._capital = Decimal(str(capital_per_stock))
        self._notional = self._capital * Decimal(str(size_pct))
        self._entry_start = time.fromisoformat(entry_start or "09:50")
        self._max_trades = max_trades
        self._flip = flip
        self._loss_limit = self._capital * Decimal(str(max_daily_loss_pct))
        self._stop_share = None if stop_pct is None else Decimal(str(stop_pct)) / 100
        self._target_share = None if target_pct is None else Decimal(str(target_pct)) / 100
        self._minutes: list[Any] = []  # 1-minute bars of the open 5-minute bar
        self._bars: list[dict[str, float]] = []
        self._bar_day: date | None = None
        self._bars_today = 0
        self._signals: list[Signal] = []
        self._reset_day()
        self._reset_trade()

    def _reset_day(self) -> None:
        self._had_entry = False
        self._waiting: OrderSide | None = None  # deferred first entry
        self._reverse_due: OrderSide | None = None
        self._exiting: OrderSide | None = None
        self._closed = 0
        self._lost = False
        self._day_pnl = Decimal(0)
        self._last_pnl = Decimal(0)

    def _reset_trade(self) -> None:
        self._held = Decimal(0)
        self._cash = Decimal(0)
        self._turnover = Decimal(0)

    @property
    def strategy_id(self) -> str:
        """Return strategy ID."""
        return self._id

    @property
    def version(self) -> str:
        """Version of this strategy's logic (stamped on orders/signals)."""
        return "1.0.0"

    @property
    def instrument(self) -> Any:
        """Return the traded instrument."""
        return self._instrument

    @property
    def instruments(self) -> list:
        """Instrument ids this strategy is bound to (routing)."""
        return [self._instrument.instrument_id]

    @property
    def spec(self) -> StrategySpec:
        """Declared requirements; the warm-up is in 1-minute bars."""
        return _SPEC

    def on_start(self, context: StrategyContext) -> None:
        """No-op start hook."""

    def on_stop(self, context: StrategyContext) -> None:
        """No-op stop hook."""

    def reset_after_warmup(self) -> None:
        """Forget the decisions made on warm-up bars, keep the bars."""
        self._reset_day()
        self._reset_trade()

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        """Collect minutes; decide on the last minute of a 5-minute bar."""
        if candle.timeframe is not Timeframe.M1:
            raise ValueError("halftrend_momentum needs 1-minute bars")
        stamp = to_ist_naive(candle.timestamp)
        if not _SESSION_START <= stamp.time() <= _LAST_MINUTE:
            return None
        signal = self._reverse(context, candle)
        slot = _slot(stamp)
        if self._minutes:
            opened = to_ist_naive(self._minutes[-1].timestamp)
            if _slot(opened) != slot:
                # Its last minute never traded: this bar is the first proof it ended.
                signal = self._close_bar(
                    context, decide=signal is None and opened.date() == stamp.date()
                ) or signal
        self._minutes.append(candle)
        if stamp.minute % _BUCKET_MINUTES == _BUCKET_MINUTES - 1:
            signal = self._close_bar(context, decide=signal is None) or signal
        return signal

    def on_quote(self, context: StrategyContext, quote: Any) -> Signal | None:
        """No quote-driven signals."""
        return None

    def on_depth(self, context: StrategyContext, depth: Any) -> Signal | None:
        """No depth-driven signals."""
        return None

    def on_fill(self, context: StrategyContext, fill: Any) -> None:
        """Keep the day's trade count and result, which gate later entries."""
        quantity = fill.quantity.value
        signed = quantity if fill.side is _BUY else -quantity
        self._held += signed
        self._cash -= signed * fill.price.value
        self._turnover += quantity * fill.price.value
        self._had_entry = True
        if self._held == 0:
            pnl = self._last_pnl = self._cash - self._turnover * _COST_PER_SIDE
            self._closed += 1
            self._lost = self._lost or pnl < 0
            self._day_pnl += pnl
            self._reset_trade()

    def on_event(self, event: object) -> None:
        """No-op event hook."""

    @property
    def signals(self) -> list:
        """Return emitted signals."""
        return list(self._signals)

    # -- internals ---------------------------------------------------------------

    def _close_bar(self, context: StrategyContext, *, decide: bool) -> Signal | None:
        bar = aggregate_candles(self._minutes)
        self._minutes = []
        stamp = to_ist_naive(bar.timestamp)
        if stamp.date() != self._bar_day:
            self._bar_day = stamp.date()
            self._bars_today = 0
            self._reset_day()
        self._bars_today += 1
        # In paise: whole numbers keep the indicator's running averages exact, so
        # its "is the average at or below the line" ties fall the same way every time.
        self._bars.append({
            name: float(getattr(bar.ohlc, name).value * 100)
            for name in ("open", "high", "low", "close")
        } | {"volume": 0.0})
        del self._bars[:-_MAX_BARS]
        return self._decide(context, stamp.time()) if decide else None

    def _decide(self, context: StrategyContext, label: time) -> Signal | None:
        position = context.position
        held = position.quantity.value if position is not None else 0
        enter = self._entry_start <= label < _ENTRY_END and len(self._bars) >= _MIN_BARS
        if held:
            return self._exit(context, held, label, enter)
        self._exiting = None
        self._reset_trade()
        if not enter or not self._may_trade():
            return None
        side = self._entry_side()
        if side is None:
            return None
        return self._enter(context, side, "entry", Decimal(str(self._bars[-1]["close"])) / 100)

    def _exit(
        self, context: StrategyContext, held: Any, label: time, enter: bool
    ) -> Signal | None:
        closing = _SELL if held > 0 else _BUY
        flipped = self._trend()[1] is closing
        timed = label >= _TIME_EXIT and self._bars_today >= _MIN_BARS_TODAY
        # ``_exiting``: an exit sent five minutes ago that did not close it.
        if not (flipped or timed or self._exiting is closing):
            return None
        self._exiting = closing
        self._reverse_due = closing if flipped and enter else None
        return self._emit(
            context, closing, "flip_exit" if flipped else "time_exit", reduce_only=True
        )

    def _reverse(self, context: StrategyContext, candle: Any) -> Signal | None:
        """Open the other side one minute after a flip exit.

        One order cannot both close and open, and the exit fills at this bar's
        open. That open also gives the trade's result, whether or not a live
        fill has been reported yet.
        """
        side, self._reverse_due = self._reverse_due, None
        if side is None or to_ist_naive(candle.timestamp).date() != self._bar_day:
            return None
        price = candle.ohlc.open.value
        closed, lost, day_pnl = self._closed, self._lost, self._day_pnl
        if self._held == 0:  # the exit fill is already booked
            pnl = self._last_pnl
        else:
            value = self._held * price
            pnl = self._cash + value - (self._turnover + abs(value)) * _COST_PER_SIDE
            closed, lost, day_pnl = closed + 1, lost or pnl < 0, day_pnl + pnl
        if pnl < 0 and not self._flip:
            return None
        # A reversal is a new trade: the day's cap and loss stop apply to it.
        if not self._may_trade(closed, lost, day_pnl):
            return None
        return self._enter(context, side, "reverse", candle.ohlc.close.value)

    def _may_trade(self, closed: int | None = None, lost: bool | None = None,
                   day_pnl: Decimal | None = None) -> bool:
        closed = self._closed if closed is None else closed
        lost = self._lost if lost is None else lost
        day_pnl = self._day_pnl if day_pnl is None else day_pnl
        cap = self._max_trades or (3 if lost else 4)
        return closed < cap and day_pnl > -self._loss_limit

    def _trend(self) -> tuple[OrderSide, OrderSide | None, float]:
        """(trend side, side of a flip on the last bar, HalfTrend level)."""
        lines = halftrend(self._bars)
        up = lines["up"]
        side = _SELL if up[-1] is None else _BUY
        before = side if len(up) < 2 else _SELL if up[-2] is None else _BUY
        level = lines["down"][-1] if up[-1] is None else up[-1]
        return side, side if side is not before else None, level

    def _entry_side(self) -> OrderSide | None:
        """The side to open now, noting a first entry that must wait."""
        trend, flipped, level = self._trend()
        bar = self._bars[-1]
        body = bar["close"] - bar["open"]
        with_trend = body if trend is _BUY else -body
        first = not self._had_entry
        if self._waiting not in (None, trend):
            self._waiting = None
        if first and self._waiting is trend and with_trend > 0:
            self._waiting = None
            return trend
        if not flipped and not _pullback(self._bars[-2], bar, trend, level):
            return None
        if first and with_trend < 0:
            self._waiting = trend
            return None
        return trend

    def _enter(
        self, context: StrategyContext, side: OrderSide, reason: str, price: Decimal
    ) -> Signal | None:
        quantity = Decimal(int(self._notional / price))
        if quantity < 1:
            return None
        self._exiting = None
        stop = target = None
        if self._stop_share is not None and self._target_share is not None:
            away = 1 if side is _BUY else -1
            stop = price * (1 - away * self._stop_share)
            target = price * (1 + away * self._target_share)
        return self._emit(context, side, reason, quantity=quantity, stop=stop, target=target)

    def _emit(
        self,
        context: StrategyContext,
        side: OrderSide,
        reason: str,
        *,
        quantity: Decimal | None = None,
        stop: Decimal | None = None,
        target: Decimal | None = None,
        reduce_only: bool = False,
    ) -> Signal:
        signal = build_signal(
            self._instrument,
            side,
            reason,
            context.timestamp,
            stop=stop,
            target=target,
            reduce_only=reduce_only,
        )
        if quantity is not None:
            signal = replace(signal, quantity=Quantity(value=quantity))
        self._signals.append(signal)
        return signal


def halftrend(bars: list[dict[str, float]]) -> dict[str, list[float | None]]:
    """The ``up`` and ``down`` lines of the native indicator at its default amplitude, 2."""
    up: list[float | None] = []
    down: list[float | None] = []
    falling = armed = False
    max_low, min_high = bars[0]["low"], bars[0]["high"]
    level = max_low
    for i, bar in enumerate(bars):
        if i:
            before = bars[i - 1]
            high, low = max(before["high"], bar["high"]), min(before["low"], bar["low"])
            was_falling = falling
            if armed:
                max_low = max(low, max_low)
                if (before["high"] + bar["high"]) / 2 < max_low and bar["close"] < before["low"]:
                    falling, armed, min_high = True, False, high
            else:
                min_high = min(high, min_high)
                if (before["low"] + bar["low"]) / 2 > min_high and bar["close"] > before["high"]:
                    falling, armed, max_low = False, True, low
            if falling is was_falling:  # a flip bar keeps the level it came from
                level = min(min_high, level) if falling else max(max_low, level)
        up.append(None if falling else level)
        down.append(level if falling else None)
    return {"up": up, "down": down}


def _pullback(
    before: dict[str, float], bar: dict[str, float], trend: OrderSide, level: float
) -> bool:
    """A small move against the trend that comes within 0.5% of its line."""
    close = bar["close"]
    if trend is _BUY:
        return (
            level < close < before["close"]
            and (before["close"] - bar["low"]) / close <= _PULLBACK
            and bar["low"] <= level * (1 + _PULLBACK)
        )
    return (
        before["close"] < close < level
        and (bar["high"] - before["close"]) / close <= _PULLBACK
        and bar["high"] >= level * (1 - _PULLBACK)
    )


def _slot(stamp: Any) -> tuple[date, int, int]:
    return stamp.date(), stamp.hour, stamp.minute // _BUCKET_MINUTES


_SPEC = StrategySpec(
    id="halftrend_momentum",
    version="1.0.0",
    scope="INSTRUMENT",
    timeframes=(Timeframe.M1,),
    warmup_bars=_MIN_BARS * _BUCKET_MINUTES,
    required_indicators=(),
)

halftrend_momentum_strategy = HalfTrendMomentumStrategy(
    strategy_id="halftrend_momentum",
    instrument=Equity.of(ExchangeId.NSE, "RELIANCE"),
)
register_strategy("halftrend_momentum", halftrend_momentum_strategy)


halftrend_momentum_definition = StrategyDefinition(
    spec=_SPEC,
    create=lambda instrument, strategy_id="halftrend_momentum", **config: (
        HalfTrendMomentumStrategy(strategy_id=strategy_id, instrument=instrument, **config)
    ),
)
