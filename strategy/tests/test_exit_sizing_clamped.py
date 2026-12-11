"""An exit signal is never sized above the held quantity, never flips (R08)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))  # tests/ is not a package

from test_next_open_bookkeeping import _candle, _Recorder
from tradex_domain import Equity, Quantity
from tradex_domain.enums import OrderSide
from tradex_domain.strategy import Signal
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine


class _Trader:
    """BUY on bar 0, SELL on bar 1 (no stated quantity: the sizer decides)."""

    version = "1.0.0"

    def __init__(self, sid: str, sides: list[OrderSide]) -> None:
        self.strategy_id = sid
        self._sides = sides

    def on_bar(self, ctx, candle):
        if not self._sides:
            return None
        return Signal(
            instrument=candle.instrument, direction=self._sides.pop(0),
            strength=1.0, reason="r08",
        )

    def on_quote(self, ctx, quote):
        return None

    def on_fill(self, ctx, fill):
        return None


def _pos(qty: str, sid: str | None):
    return SimpleNamespace(
        instrument=Equity.of("NSE", "AAA"), quantity=Quantity(Decimal(qty)), strategy_id=sid
    )


def _run(position, side: OrderSide, fill_reference: str = "signal_close"):
    bus, rec = ReactiveBus(), _Recorder()
    positions = [position] if position is not None else []
    engine = ReactiveStrategyEngine(
        bus, rec, positions_provider=lambda: positions, fill_reference=fill_reference
    )
    engine.register(_Trader("s1", [side]))
    bus.publish(_candle("AAA", 100.0, 0))
    bus.publish(_candle("AAA", 100.0, 1))  # next_open fills here
    engine.dispose_all()
    return rec.requests


def test_exit_is_clamped_to_held_quantity() -> None:
    (req,) = _run(_pos("7", "s1"), OrderSide.SELL)
    assert req.quantity.value == Decimal("7")  # fresh-entry sizing would be 950


def test_cover_is_clamped_to_held_short() -> None:
    (req,) = _run(_pos("-7", "s1"), OrderSide.BUY)
    assert req.quantity.value == Decimal("7")


def test_entry_and_other_strategies_position_are_not_clamped() -> None:
    (flat,) = _run(None, OrderSide.BUY)
    (same_side,) = _run(_pos("7", "s1"), OrderSide.BUY)
    (foreign,) = _run(_pos("7", "other"), OrderSide.SELL)
    assert flat.quantity.value == same_side.quantity.value == foreign.quantity.value > 7


def test_deferred_next_open_exit_is_clamped_too() -> None:
    (req,) = _run(_pos("7", "s1"), OrderSide.SELL, "next_open")
    assert req.quantity.value == Decimal("7")
