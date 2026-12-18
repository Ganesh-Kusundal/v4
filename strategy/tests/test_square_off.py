from __future__ import annotations

from datetime import date, datetime, time, timedelta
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
    return SimpleNamespace(
        timestamp=datetime(day.year, day.month, day.day, hh, mm),
        instrument=INSTRUMENT,
    )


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


def test_exits_an_open_long_and_marks_flat_only_when_flat():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    signal = w.on_bar(_ctx(bar, 10), bar)
    assert signal.direction == OrderSide.SELL
    assert signal.reason == "square_off"
    assert signal.metadata["reduce_only"] is True
    bar = _bar(D1, 15, 0)
    assert w.on_bar(_ctx(bar, 0), bar) is None


def test_retries_an_unfilled_exit_on_the_next_bar():
    w = _wrapper()
    first_bar = _bar(D1, 14, 55)
    first = w.on_bar(_ctx(first_bar, 10), first_bar)
    next_bar = _bar(D1, 15, 0)
    second = w.on_bar(_ctx(next_bar, 10), next_bar)
    assert first is not None and second is not None
    assert first.direction == second.direction == OrderSide.SELL
    assert first.reason == second.reason == "square_off"
    assert second.metadata["reduce_only"] is True


def test_rejected_exit_attempt_followed_by_another_bar_retries():
    w = _wrapper()
    first_bar = _bar(D1, 14, 55)
    w.on_bar(_ctx(first_bar, 10), first_bar)
    # The first order was rejected, so the position is still open on the next bar.
    next_bar = _bar(D1, 15, 0)
    retry = w.on_bar(_ctx(next_bar, 10), next_bar)
    assert retry is not None
    assert retry.reason == "square_off"
    assert retry.metadata["reduce_only"] is True


def test_two_attempts_on_the_same_bar_do_not_duplicate():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    assert w.on_bar(_ctx(bar, 10), bar) is not None
    assert w.on_bar(_ctx(bar, 10), bar) is None


def test_exits_an_open_short_with_a_buy():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    signal = w.on_bar(_ctx(bar, -10), bar)
    assert signal.direction == OrderSide.BUY
    assert signal.reason == "square_off"
    assert signal.metadata["reduce_only"] is True


def test_each_instrument_gets_its_own_exit_and_retry():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    other = SimpleNamespace(instrument_id="NSE:OTHER")
    ctx_a, ctx_b = _ctx(bar, 10), _ctx(bar, 10)
    ctx_b.position.instrument = other
    assert w.on_bar(ctx_a, bar).direction == OrderSide.SELL
    assert w.on_bar(ctx_b, bar).direction == OrderSide.SELL
    assert w.on_bar(ctx_b, bar) is None
    next_bar = _bar(D1, 15, 0)
    ctx_a_next, ctx_b_next = _ctx(next_bar, 10), _ctx(next_bar, 10)
    ctx_b_next.position.instrument = other
    assert w.on_bar(ctx_a_next, ctx_a_next).direction == OrderSide.SELL
    assert w.on_bar(ctx_b_next, ctx_b_next).direction == OrderSide.SELL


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


def test_missing_trigger_bar_reports_an_open_position():
    w = _wrapper()
    last_bar = _bar(D1, 14, 0)  # session stops before the 14:55 trigger
    w.on_bar(_ctx(last_bar, 10), last_bar)
    next_day = _bar(D2, 9, 15)
    w.on_bar(_ctx(next_day, 10), next_day)
    assert w.open_at_day_end == 1
    assert w.square_off_missing_bar == 1
    assert w.square_off_unfilled == 0
    assert w.square_off_reason == "missing_trigger_bar"


def test_unfilled_attempt_at_day_roll_is_counted():
    w = _wrapper()
    for hh, mm in ((14, 55), (15, 0)):
        bar = _bar(D1, hh, mm)
        w.on_bar(_ctx(bar, 10), bar)
    next_day = _bar(D2, 9, 15)
    w.on_bar(_ctx(next_day, 10), next_day)
    assert w.open_at_day_end == 1
    assert w.square_off_unfilled == 1
    assert w.square_off_missing_bar == 0
    assert w.square_off_reason == "square_off_unfilled"


def test_day_roll_clears_per_day_state():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    w.on_bar(_ctx(bar, 10), bar)
    assert len(w._day_state) == 1
    # Flat at the start of the next day: the previous day's state is gone.
    bar = _bar(D2, 9, 20)
    assert w.on_bar(_ctx(bar), bar).reason == "enter"
    assert set(w._day_state) == {"NSE:TEST"}


def test_long_multi_day_loop_keeps_state_bounded():
    w = _wrapper()
    start = date(2026, 1, 1)
    for offset in range(400):
        day = start + timedelta(days=offset)
        for hh, mm in ((14, 55), (15, 0)):
            bar = _bar(day, hh, mm)
            w.on_bar(_ctx(bar, 10), bar)
    assert len(w._day_state) <= 1
    assert set(w.square_off_reasons) <= {"square_off_unfilled", "missing_trigger_bar"}
    assert w.open_at_day_end == 399


def test_reset_after_warmup_clears_window_diagnostics():
    w = _wrapper()
    warmup = _bar(D1, 14, 55)
    w.on_bar(_ctx(warmup, 10), warmup)
    next_day = _bar(D2, 9, 15)
    w.on_bar(_ctx(next_day, 10), next_day)
    assert w.open_at_day_end == 1
    w.reset_after_warmup()
    assert w.open_at_day_end == 0
    assert w.square_off_unfilled == 0
    assert w.square_off_missing_bar == 0
    assert w.square_off_reason is None
    assert not w._day_state


def test_finalize_closes_the_last_day_once():
    w = _wrapper()
    bar = _bar(D1, 14, 55)
    w.on_bar(_ctx(bar, 10), bar)
    w.finalize()
    w.finalize()
    assert w.open_at_day_end == 1
    assert w.square_off_unfilled == 1
    assert w.square_off_reason == "square_off_unfilled"


def test_delegates_identity():
    inner = _Inner()
    w = SquareOff(inner, time(15, 0), 300)
    assert (w.strategy_id, w.instruments, w.spec) == (
        inner.strategy_id,
        inner.instruments,
        inner.spec,
    )


def test_aware_utc_bar_uses_ist_wall_clock_for_trigger():
    # 09:35 UTC == 15:05 IST: past the 14:55 IST trigger, so an open long
    # must square off. Reading the raw UTC clock (09:35) would pass the
    # inner entry through and hold the position overnight.
    from datetime import UTC

    bar = SimpleNamespace(
        timestamp=datetime(2026, 9, 24, 9, 35, tzinfo=UTC),
        instrument=INSTRUMENT,
    )
    signal = _wrapper().on_bar(_ctx(bar, 10), bar)
    assert signal is not None
    assert signal.reason == "square_off"
    assert signal.direction == OrderSide.SELL


def test_parse_square_off():
    assert parse_square_off("15:00") == time(15, 0)
    for bad in ("25:00", "3pm", "09:00", "15:30"):
        with pytest.raises(ValueError):
            parse_square_off(bad)
