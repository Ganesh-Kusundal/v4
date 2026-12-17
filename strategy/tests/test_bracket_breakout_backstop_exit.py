"""bracket_breakout's own exit is a backstop: one bar late, and only if held."""

from __future__ import annotations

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


def _entries(held: int | None) -> list[tuple[int, OrderSide]]:
    """Signals over REARM; the engine shows *held* from the bar after the first entry.

    ``held=None`` is a context with no ``position`` attribute at all.
    """
    strategy = BracketBreakoutStrategy("bb", INSTRUMENT, lookback=3, atr_period=2)
    out = []
    for i, (o, h, lo, c) in enumerate(REARM):
        ts = datetime(2026, 1, 5) + timedelta(days=i)
        candle = make_candle(
            INSTRUMENT, Timeframe.D1, open=o, high=h, low=lo, close=c, timestamp=ts,
        )
        context = SimpleNamespace(timestamp=ts)
        if held is not None:
            context.position = SimpleNamespace(quantity=Quantity(Decimal(held if i > 4 else 0)))
        signal = strategy.on_bar(context, candle)
        if signal is not None:
            out.append((i, signal.direction))
    return out


def test_an_entry_that_never_filled_does_not_block_the_next_breakout() -> None:
    # Dropped by a gate or rejected: the engine never shows the position.
    assert _entries(held=0) == [(4, OrderSide.BUY), (8, OrderSide.BUY)]


def test_a_filled_entry_still_holds_off_new_entries() -> None:
    assert _entries(held=10) == [(4, OrderSide.BUY)]


def test_a_context_without_position_information_behaves_as_before() -> None:
    # No ``position`` attribute is unknown, not flat: the marked position stays.
    assert _entries(held=None) == [(4, OrderSide.BUY)]
