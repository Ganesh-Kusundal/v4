"""Rule gate: apply the strategy brain's rule menu to any strategy.

``RuleGate`` wraps a strategy the way ``SquareOff`` does. The inner strategy
sees every bar (its indicators stay warm); the gate drops the inner entries
that the ``RuleSet`` switches forbid and records each one as a
``SkippedSetup``. Exits are never blocked. ``risk_fraction`` and ``params`` are
not applied here: sizing belongs to the engine, parameters to the strategy.

An entry is a signal that is not reduce-only and does not oppose the open
position (flat, or adding in the position's direction); the position on the
context is the source of truth, as in ``SquareOff``. Session VWAP and relative
volume are running sums over the bars seen so far, so a decision never reads
past the signal bar. Candle clocks are normalized with ``to_ist_naive`` (naive
IST in the lake and in backtests, aware UTC live).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from tradex_domain import OrderSide, Signal
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.regime import MarketRegimePoint
from tradex_domain.rule_set import RuleSet
from tradex_domain.strategy import StrategyContext
from tradex_domain.timeframe import TIMEFRAMES, normalize

from tradex_strategy.core.brackets import REDUCE_ONLY_KEY
from tradex_strategy.core.components import LossCooldown, RegimeFilter, TimeExit
from tradex_strategy.core.signal_builder import build_signal

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class SkippedSetup:
    """An inner entry the gate dropped; ``reason`` is the menu field that blocked it."""

    instrument_id: str
    time: datetime
    direction: int
    reason: str


@dataclass(slots=True)
class _Instrument:
    """Running state for one instrument."""

    cooldown: LossCooldown
    time_exit: TimeExit | None
    day: date | None = None
    prev_close: Decimal | None = None
    last_close: Decimal | None = None
    gap_pct: Decimal | None = None  # today's open vs the previous session's close
    price_volume: Decimal = _ZERO
    volume: Decimal = _ZERO
    bars_today: int = 0
    index: int = 0
    in_position: bool = False
    #: Signed quantity and average price rebuilt from fills (for the loss test).
    fill_qty: Decimal = _ZERO
    fill_avg: Decimal = _ZERO


def _window(raw: tuple[str, str]) -> tuple[time, time]:
    return time.fromisoformat(raw[0]), time.fromisoformat(raw[1])


class RuleGate:
    def __init__(
        self,
        inner: Any,
        rule_set: RuleSet,
        *,
        watchlist: Callable[[date], frozenset[str] | None] | None = None,
        scan_time: time | None = None,
        regime_at: Callable[[datetime], MarketRegimePoint | None] | None = None,
    ) -> None:
        self._inner = inner
        self._rules = rule_set
        self._window = _window(rule_set.entry_window)
        self._watchlist = watchlist
        self._scan_time = scan_time
        self._regime_at = regime_at
        self._state: dict[str, _Instrument] = {}
        self.skipped: list[SkippedSetup] = []
        #: Dropped signals by id (the reference keeps the id from being reused).
        self._dropped: dict[int, Signal] = {}

    @property
    def signals(self) -> list[Signal]:
        """The inner strategy's recorded signals minus the entries the gate dropped.

        The backtest recording bridge turns any unclaimed entry in
        ``strategy.signals`` into an order; delegating the inner list would let
        a dropped entry trade anyway.
        """
        return [s for s in getattr(self._inner, "signals", []) or [] if id(s) not in self._dropped]

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # unset during copy/unpickle: avoid recursion
            raise AttributeError(name)
        return getattr(self._inner, name)

    def reset_after_warmup(self) -> None:
        """Warmup bars were not part of the requested window; the price history stays."""
        self.skipped.clear()
        for st in self._state.values():
            st.cooldown = LossCooldown(self._rules.loss_cooldown_bars)
            st.time_exit = self._new_time_exit()
            st.in_position, st.fill_qty, st.fill_avg = False, _ZERO, _ZERO
        reset = getattr(self._inner, "reset_after_warmup", None)
        if callable(reset):
            reset()

    def _new_time_exit(self) -> TimeExit | None:
        return TimeExit(self._rules.time_exit_bars) if self._rules.time_exit_bars > 0 else None

    def _instrument(self, instrument_id: str) -> _Instrument:
        st = self._state.get(instrument_id)
        if st is None:
            st = _Instrument(LossCooldown(self._rules.loss_cooldown_bars), self._new_time_exit())
            self._state[instrument_id] = st
        return st

    def on_fill(self, context: StrategyContext, fill: Any) -> None:
        """Track the round trip from fills; a closing fill below entry arms the cooldown."""
        st = self._instrument(str(fill.instrument.instrument_id))
        qty, price = fill.quantity.value, fill.price.value
        signed = qty if fill.side == OrderSide.BUY else -qty
        if st.fill_qty == 0 or (st.fill_qty > 0) == (signed > 0):
            total = abs(st.fill_qty) + qty
            st.fill_avg = (st.fill_avg * abs(st.fill_qty) + price * qty) / total
        else:
            closed = min(qty, abs(st.fill_qty))
            direction = 1 if st.fill_qty > 0 else -1
            st.cooldown.record_fill((price - st.fill_avg) * closed * direction)
            if qty > abs(st.fill_qty):  # reversed through flat: the rest opens at `price`
                st.fill_avg = price
        st.fill_qty += signed
        if st.fill_qty == 0:
            st.fill_avg = _ZERO
        inner = getattr(self._inner, "on_fill", None)
        if callable(inner):
            inner(context, fill)

    def on_bar(self, context: StrategyContext, candle: Any) -> Signal | None:
        # Feed the inner strategy every bar so its indicators stay warm.
        signal = self._inner.on_bar(context, candle)
        instrument_id = str(candle.instrument.instrument_id)
        st = self._instrument(instrument_id)
        now = to_ist_naive(candle.timestamp)
        rel_volume = self._advance(st, now, candle)
        cooling = not st.cooldown.allows()
        st.cooldown.record_bar()
        st.index += 1

        position = context.position
        quantity = position.quantity.value if position is not None else 0
        if position is None or quantity == 0:
            st.in_position = False
            if st.time_exit is not None:
                st.time_exit.clear()
        else:
            if not st.in_position:
                st.in_position = True
                if st.time_exit is not None:
                    st.time_exit.record_entry(st.index - 1)  # open for N bars at bar N-1
            if st.time_exit is not None and st.time_exit.should_exit(st.index):
                side = OrderSide.SELL if quantity > 0 else OrderSide.BUY
                return build_signal(
                    position.instrument, side, "time_exit", context.timestamp, reduce_only=True
                )
        if signal is None:
            return None
        direction = 1 if signal.direction == OrderSide.BUY else -1
        opposes = quantity != 0 and (quantity > 0) != (direction > 0)
        if signal.metadata.get(REDUCE_ONLY_KEY) or opposes:
            return signal  # exits are never blocked
        reason = self._block_reason(context, candle, now, st, direction, rel_volume, cooling)
        if reason is None:
            return signal
        self.skipped.append(SkippedSetup(instrument_id, candle.timestamp, direction, reason))
        self._dropped[id(signal)] = signal
        dropped = getattr(self._inner, "on_signal_dropped", None)
        if callable(dropped):
            dropped(signal)
        return None

    @staticmethod
    def _advance(st: _Instrument, now: datetime, candle: Any) -> Decimal | None:
        """Roll the session, fold this bar into the sums, return its relative volume.

        The ratio is taken against the PRIOR bars of the session only; ``None``
        when there is none (or they traded nothing), so the caller blocks.
        """
        ohlc = candle.ohlc
        volume = candle.volume.value
        close = ohlc.close.value
        if st.day != now.date():
            st.prev_close, st.day = st.last_close, now.date()
            st.price_volume, st.volume, st.bars_today = _ZERO, _ZERO, 0
            st.gap_pct = abs(ohlc.open.value / st.prev_close - 1) * 100 if st.prev_close else None
        prior_mean = st.volume / st.bars_today if st.bars_today else None
        rel = volume / prior_mean if prior_mean else None
        st.price_volume += (ohlc.high.value + ohlc.low.value + close) / 3 * volume
        st.volume += volume
        st.bars_today += 1
        st.last_close = close
        return rel

    def _block_reason(
        self,
        context: StrategyContext,
        candle: Any,
        now: datetime,
        st: _Instrument,
        direction: int,
        rel_volume: Decimal | None,
        cooling: bool,
    ) -> str | None:
        r = self._rules
        if self._scan_time is not None and now.time() <= self._scan_time:
            return "pre_scan"
        if self._watchlist is not None:
            picks = self._watchlist(now.date())
            if picks is None or str(candle.instrument.instrument_id) not in picks:
                return "not_in_watchlist"
        if (r.side == "long" and direction < 0) or (r.side == "short" and direction > 0):
            return "side"
        if r.regime_filter == "supertrend" and (
            context.analytics is None or not RegimeFilter(context.analytics).allows(direction)
        ):
            return "regime_filter"
        if r.vwap_side == "with":
            close = candle.ohlc.close.value
            vwap = st.price_volume / st.volume if st.volume else None
            if vwap is None or not (close > vwap if direction > 0 else close < vwap):
                return "vwap_side"
        tf = getattr(candle, "timeframe", None)
        is_intraday = True
        if tf is not None:
            try:
                raw_tf, _ = normalize(tf)
                is_intraday = bool(TIMEFRAMES[raw_tf]["intraday"])
            except ValueError:
                is_intraday = True
        if is_intraday and not self._window[0] <= now.time() <= self._window[1]:
            return "entry_window"
        if r.gap_max_pct is not None and st.gap_pct is not None and st.gap_pct > r.gap_max_pct:
            return "gap_max_pct"
        if r.min_rel_volume is not None and (rel_volume is None or rel_volume < r.min_rel_volume):
            return "min_rel_volume"
        if cooling:
            return "loss_cooldown_bars"
        return self._regime_block_reason(candle, direction)

    def _regime_block_reason(self, candle: Any, direction: int) -> str | None:
        """Evaluate causal market-regime switches; fail-closed if regime data is missing."""
        r = self._rules
        if (
            r.vix_max is None
            and r.index_trend_filter == "off"
            and r.min_breadth_pct is None
        ):
            return None
        if self._regime_at is None:
            return "regime_data_unavailable"
        regime = self._regime_at(candle.timestamp)
        if regime is None:
            return "regime_data_unavailable"
        if r.vix_max is not None:
            if regime.vix_level is None:
                return "regime_data_unavailable"
            if regime.vix_level > r.vix_max:
                return "vix_max"
        if r.index_trend_filter == "with":
            if regime.index_trend is None:
                return "regime_data_unavailable"
            expected = "up" if direction > 0 else "down"
            if regime.index_trend != expected:
                return "index_trend_filter"
        if r.min_breadth_pct is not None:
            if regime.breadth_pct is None:
                return "regime_data_unavailable"
            if regime.breadth_pct < r.min_breadth_pct:
                return "min_breadth_pct"
        return None
