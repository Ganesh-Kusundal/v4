from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace

import pytest
from tradex_domain import OrderSide
from tradex_strategy.core.signal_builder import build_signal
from tradex_strategy.core.square_off import SquareOff, parse_square_off

INSTRUMENT = SimpleNamespace(instrument_id="NSE:TEST")


class _Inner:
    strategy_id = "inner"
    instruments = ["NSE:TEST"]
    spec = object()

    def __init__(self) -> None:
        self.bars = 0

    def on_bar(self, context, candle):
        self.bars += 1
        return build_signal(INSTRUMENT, OrderSide.BUY, "enter", context.timestamp)


def _bar(day: date, hh: int, mm: int):
    return SimpleNamespace(timestamp=datetime(day.year, day.month, day.day, hh, mm))


def _ctx(bar, qty: float = 0.0):
    position = (
        SimpleNamespace(instrument=INSTRUMENT, quantity=SimpleNamespace(value=qty)) if qty else None
    )
    return SimpleNamespace(timestamp=bar.timestamp, position=position)


D1, D2 = date(2026, 9, 24), date(2026, 9, 25)


def _wrapper() -> SquareOff:
    return SquareOff(_Inner(), time(15, 0), 300)


def test_passes_inner_signals_before_the_trigger():
    bar = _bar(D1, 14, 50)
    signal = _wrapper().on_bar(_ctx(bar), bar)
    assert signal is not None and signal.reason == "enter"


def test_drops_entries_from_the_trigger():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    assert w.on_bar(_ctx(bar), bar) is None
    assert w._inner.bars == 1  # inner state stays warm


def test_exits_an_open_long_once():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    signal = w.on_bar(_ctx(bar, 10), bar)
    assert signal.direction == OrderSide.SELL
    assert signal.reason == "square_off"
    assert signal.metadata["reduce_only"] is True
    bar = _bar(D1, 15, 0)
    assert w.on_bar(_ctx(bar, 10), bar) is None


def test_exits_an_open_short_with_a_buy():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    signal = w.on_bar(_ctx(bar, -10), bar)
    assert signal.direction == OrderSide.BUY
    assert signal.reason == "square_off"
    assert signal.metadata["reduce_only"] is True


def test_each_instrument_gets_its_own_exit():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    other = SimpleNamespace(instrument_id="NSE:OTHER")
    ctx_a, ctx_b = _ctx(bar, 10), _ctx(bar, 10)
    ctx_b.position.instrument = other
    assert w.on_bar(ctx_a, bar).direction == OrderSide.SELL
    assert w.on_bar(ctx_b, bar).direction == OrderSide.SELL
    assert w.on_bar(ctx_b, bar) is None


def test_flat_bar_after_the_trigger_keeps_the_exit_available():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    assert w.on_bar(_ctx(bar), bar) is None
    bar = _bar(D1, 15, 0)
    signal = w.on_bar(_ctx(bar, 10), bar)
    assert signal is not None and signal.reason == "square_off"


def test_next_day_trades_again():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    w.on_bar(_ctx(bar, 10), bar)
    bar = _bar(D2, 9, 20)
    signal = w.on_bar(_ctx(bar), bar)
    assert signal is not None and signal.reason == "enter"


def test_delegates_identity():
    inner = _Inner()
    w = SquareOff(inner, time(15, 0), 300)
    assert (w.strategy_id, w.instruments, w.spec) == (
        inner.strategy_id,
        inner.instruments,
        inner.spec,
    )


def test_parse_square_off():
    assert parse_square_off("15:00") == time(15, 0)
    for bad in ("25:00", "3pm", "09:00", "15:30"):
        with pytest.raises(ValueError):
            parse_square_off(bad)
