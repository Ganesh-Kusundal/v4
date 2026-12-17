"""bracket_breakout's own exit is a backstop: one bar late, and only if held."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from tradex_domain import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market_builder import make_candle
from tradex_domain.value_objects import Quantity
from tradex_strategy.extensions.strategies.bracket_breakout import (
    BracketBreakoutStrategy,
)

INSTRUMENT = Equity.of("NSE", "RELIANCE")
#: Quiet range, a breakout close, a bar through the stop, then a quiet bar.
BARS = [(100, 101, 99, 100)] * 4 + [
    (100, 106, 100, 106), (106, 106, 95, 96), (100, 100.5, 99.5, 100),
]


def _signals(held_after_stop: int) -> list[tuple[int, OrderSide, str]]:
    strategy = BracketBreakoutStrategy("bb", INSTRUMENT, lookback=3, atr_period=2)
    out = []
    for i, (o, h, lo, c) in enumerate(BARS):
        ts = datetime(2026, 1, 5) + timedelta(days=i)
        candle = make_candle(
            INSTRUMENT, Timeframe.D1, open=o, high=h, low=lo, close=c, timestamp=ts,
        )
        position = SimpleNamespace(quantity=Quantity(Decimal(held_after_stop)))
        signal = strategy.on_bar(SimpleNamespace(timestamp=ts, position=position), candle)
        if signal is not None:
            out.append((i, signal.direction, signal.reason))
            # Only the exit is reduce-only; the entry must stay an entry.
            assert bool(signal.metadata.get("reduce_only")) is (signal.reason == "stop_hit")
    return out


def test_no_exit_signal_when_the_protective_legs_closed_the_trade() -> None:
    assert _signals(held_after_stop=0) == [(4, OrderSide.BUY, "breakout_up")]


def test_exit_is_signalled_one_bar_later_when_still_held() -> None:
    assert _signals(held_after_stop=10) == [
        (4, OrderSide.BUY, "breakout_up"),
        (6, OrderSide.SELL, "stop_hit"),
    ]



#: A breakout, three bars inside its stop and target, then a second breakout.
REARM = [(100, 101, 99, 100)] * 4 + [
    (100, 106, 100, 106), (106, 107, 105, 106), (106, 107, 105, 106), (106, 107, 105, 106),
    (106, 110, 106, 110),
]


def _entries(notify) -> list[tuple[int, OrderSide]]:
    """Signals over REARM, flat throughout; ``notify(strategy, signal)`` runs on each one."""
    strategy = BracketBreakoutStrategy("bb", INSTRUMENT, lookback=3, atr_period=2)
    out = []
    for i, (o, h, lo, c) in enumerate(REARM):
        ts = datetime(2026, 1, 5) + timedelta(days=i)
        candle = make_candle(
            INSTRUMENT, Timeframe.D1, open=o, high=h, low=lo, close=c, timestamp=ts,
        )
        position = SimpleNamespace(quantity=Quantity(Decimal(0)))
        signal = strategy.on_bar(SimpleNamespace(timestamp=ts, position=position), candle)
        if signal is not None:
            out.append((i, signal.direction))
            notify(strategy, signal)
    return out


def test_an_entry_a_wrapper_dropped_does_not_block_the_next_breakout() -> None:
    def drop(strategy, signal):
        strategy.on_signal_dropped(signal)

    assert _entries(drop) == [(4, OrderSide.BUY), (8, OrderSide.BUY)]


def test_without_the_notice_a_flat_context_still_holds_off_new_entries() -> None:
    # The engine's flat position is not evidence: a latency-queued entry looks the same.
    assert _entries(lambda strategy, signal: None) == [(4, OrderSide.BUY)]


def test_a_notice_about_another_signal_changes_nothing() -> None:
    def drop_a_copy(strategy, signal):
        strategy.on_signal_dropped(copy.copy(signal))

    assert _entries(drop_a_copy) == [(4, OrderSide.BUY)]
