"""Protective trigger checks against a single candle."""

from tradex_domain.enums import OrderSide
from tradex_domain.market import Candle
from tradex_domain.value_objects import Price


def stop_hit(candle: Candle, stop: Price, side: OrderSide) -> bool:
    if side is OrderSide.BUY:
        return candle.ohlc.low.value <= stop.value
    return candle.ohlc.high.value >= stop.value


def target_hit(candle: Candle, target: Price, side: OrderSide) -> bool:
    if side is OrderSide.BUY:
        return candle.ohlc.high.value >= target.value
    return candle.ohlc.low.value <= target.value


def is_valid_stop(side: OrderSide, entry: Price, stop: Price) -> bool:
    """Whether a lone *stop* is on the losing side of *entry*."""
    if side is OrderSide.BUY:
        return stop.value < entry.value
    return stop.value > entry.value


def is_valid_bracket(side: OrderSide, entry: Price, stop: Price, target: Price) -> bool:
    """Whether the pair protects *entry* on the side being traded.

    The one definition every reader shares (strategy declaration, execution
    fill model, replay): BUY requires ``stop < entry < target``; SELL the
    mirror. ``BracketOrderRequest`` enforces the same rule at construction —
    this predicate lets callers drop an invalid pair logged-with-a-reason
    instead of raising mid-stream.
    """
    if side is OrderSide.BUY:
        return stop.value < entry.value < target.value
    return target.value < entry.value < stop.value
