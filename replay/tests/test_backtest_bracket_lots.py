"""Task 20 item 1: backtest brackets are FIFO lots, not one slot per instrument.

Defects (audit-verified against the pre-fix code):
- A second bracketed entry overwrote the first lot's bracket+qty, so the
  first lot's stop/target simply ceased to exist.
- A partial opposite fill with no protective legs *popped* the whole
  bracket, leaving the remainder of the position unprotected.
- The protective exit submitted ``bracket.quantity`` rather than the lot's
  remaining quantity capped by the current position, so it could oversell.

Each test below fails on the single-slot implementation and passes once
lots are kept FIFO per instrument, reducing fills shrink the oldest lot,
and the exit is capped by the live position.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain import OHLC, Candle, OrderSide, Signal, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine

INSTRUMENT = Equity.of("NSE", "RELIANCE")
ENTRY = 1010.0
CAPITAL = 100000


def _bar(o: float, h: float, low: float, c: float, day: int) -> Candle:
    def p(v: float) -> Price:
        return Price(value=Decimal(str(v)))

    return Candle(
        instrument=INSTRUMENT,
        timeframe=Timeframe.D1,
        ohlc=OHLC(open=p(o), high=p(h), low=p(low), close=p(c)),
        volume=Quantity(value=Decimal("1000")),
        timestamp=datetime(2026, 9, day, tzinfo=UTC),
    )


def _flat(price: float, day: int) -> Candle:
    return _bar(price, price, price, price, day)


class _Scripted:
    """Emits scripted signals on 1-based bars.

    Each entry: (bar, side, qty, metadata-or-None). Signals are RETURNED
    (engine next_open path), mirroring ``test_backtest_stop_gap``.
    """

    def __init__(self, script: list[tuple[int, OrderSide, float, dict | None]]) -> None:
        self._script = script
        self._signals: list[Signal] = []
        self._bar = 0

    @property
    def strategy_id(self) -> str:
        return "bracket-lots"

    @property
    def signals(self) -> list:
        return list(self._signals)

    def on_bar(self, context, candle):
        self._bar += 1
        for bar, side, qty, meta in self._script:
            if bar == self._bar:
                signal = Signal(
                    instrument=candle.instrument,
                    direction=side,
                    strength=1.0,
                    quantity=Quantity(value=Decimal(str(qty))),
                    reason=f"bar{bar}",
                    metadata=dict(meta) if meta else {},
                    timestamp=candle.timestamp,
                )
                self._signals.append(signal)
                return signal
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill):
        """No-op fill hook."""


def _run(script, bars):
    return BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, execution_policy="stress",
    ).run(_Scripted(script), bars)


def test_second_bracketed_lot_does_not_overwrite_first_lot_stop() -> None:
    """Lot1 stop 1000, lot2 stop 990. A 998.5 low pierces only lot1."""
    script = [
        (1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0, "target_price": 1100.0}),
        (2, OrderSide.BUY, 10, {"stop_loss_price": 990.0, "target_price": 1100.0}),
    ]
    bars = [
        _flat(ENTRY, 1),
        _flat(ENTRY, 2),
        _bar(ENTRY, ENTRY, 998.5, 1005.0, 3),  # lot2 fills at open; lot1 stop pierced
        _flat(1005.0, 4),
    ]
    result = _run(script, bars)
    # stop_gap_bps=0: exit fills at the bar low (998.5), never better.
    assert [(f["side"], f["qty"], f["price"]) for f in result.fills] == [
        ("BUY", 10.0, ENTRY),
        ("BUY", 10.0, ENTRY),
        ("SELL", 10.0, 998.5),
    ]
    # cash: 100000 -10100 -10100 +9985 - fees(15.38, W3A mandatory) = 89769.62;
    # remaining 10 marked @1005 = 99819.62
    assert result.equity_curve[-1] == 99819.62


def test_partial_plain_opposite_fill_shrinks_lot_instead_of_popping_bracket() -> None:
    """Sell 4 (no legs) against a bracketed long 10 leaves a protected 6."""
    script = [
        (1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0, "target_price": 1100.0}),
        (2, OrderSide.SELL, 4, None),
    ]
    bars = [
        _flat(ENTRY, 1),
        _flat(ENTRY, 2),
        _flat(ENTRY, 3),
        _bar(ENTRY, ENTRY, 998.5, 1005.0, 4),
    ]
    result = _run(script, bars)
    assert [(f["side"], f["qty"], f["price"]) for f in result.fills] == [
        ("BUY", 10.0, ENTRY),
        ("SELL", 4.0, ENTRY),
        ("SELL", 6.0, 998.5),
    ]
    # cash: 100000 -10100 +4040 +5991 - fees(11.10, W3A mandatory) = 99919.90;
    # flat at end
    assert result.equity_curve[-1] == 99919.9


def test_protective_exit_is_capped_by_current_position() -> None:
    """Bracketed buy 10, bracketed sell 4 (net 6): exit sells 6, not 10."""
    script = [
        (1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0, "target_price": 1100.0}),
        (2, OrderSide.SELL, 4, {"stop_loss_price": 1020.0, "target_price": 900.0}),
    ]
    bars = [
        _flat(ENTRY, 1),
        _flat(ENTRY, 2),
        _bar(ENTRY, ENTRY, 998.5, 1005.0, 3),
    ]
    result = _run(script, bars)
    assert [(f["side"], f["qty"], f["price"]) for f in result.fills] == [
        ("BUY", 10.0, ENTRY),
        ("SELL", 4.0, ENTRY),
        ("SELL", 6.0, 998.5),
    ]
    # cash: 100000 -10100 +4040 +5991 - fees(11.10, W3A mandatory) = 99919.90;
    # flat at end
    assert result.equity_curve[-1] == 99919.9


def test_two_lots_stopped_on_one_bar_both_exit_on_it() -> None:
    legs = {"stop_loss_price": 1000.0, "target_price": 1100.0}
    script = [(1, OrderSide.BUY, 10, legs), (2, OrderSide.BUY, 10, legs)]
    bars = [
        _flat(ENTRY, 1),
        _flat(ENTRY, 2),
        _bar(ENTRY, ENTRY, 995.0, 998.0, 3),
        _flat(900.0, 4),
    ]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, execution_policy="stress",
    ).run(_Scripted(script), bars)
    sells = [f for f in result.fills if f["side"] == "SELL"]
    assert [(f["qty"], f["price"]) for f in sells] == [(10.0, 995.0), (10.0, 995.0)]


def test_resting_exit_remainders_are_not_sold_twice() -> None:
    """Long 10 + 10, short 10 (net 10), 4 fills per bar: never sell past flat."""
    longs = {"stop_loss_price": 1000.0, "target_price": 1100.0}
    short = {"stop_loss_price": 1020.0, "target_price": 900.0}
    script = [
        (1, OrderSide.BUY, 10, longs),
        (2, OrderSide.BUY, 10, longs),
        (3, OrderSide.SELL, 10, short),
    ]
    bars = [_flat(ENTRY, day) for day in range(1, 8)]
    bars += [_bar(ENTRY, ENTRY, 995.0, 998.0, day) for day in range(8, 16)]
    # Entries fill whole (one lot each); only the exit bars are thin.
    bars[7:] = [replace(b, volume=Quantity(value=Decimal("40"))) for b in bars[7:]]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, partial_fills=True, max_fill_fraction=0.1,
    ).run(_Scripted(script), bars)

    net, lowest = 0.0, 0.0
    for f in result.fills:
        net += f["qty"] if f["side"] == "BUY" else -f["qty"]
        lowest = min(lowest, net)
    assert (lowest, net) == (0.0, 0.0)


def test_a_stop_without_a_target_closes_the_trade():
    bars = [_flat(ENTRY, 1), _flat(ENTRY, 2), _bar(ENTRY, ENTRY, 995.0, 998.0, 3), _flat(600.0, 4)]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, execution_policy="stress",
    ).run(_Scripted([(1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0})]), bars)
    assert [(f["side"], f["price"]) for f in result.fills] == [("BUY", 1010.0), ("SELL", 995.0)]


def test_a_zero_fill_exit_that_fills_later_takes_its_own_lot() -> None:
    """Lot A's exit finds no volume, fills next bar; lot B must keep its shares."""
    script = [
        (1, OrderSide.BUY, 10, {"stop_loss_price": 1000.0, "target_price": 1100.0}),
        (2, OrderSide.BUY, 10, {"stop_loss_price": 900.0, "target_price": 1100.0}),
    ]
    dry = replace(_bar(ENTRY, ENTRY, 995.0, 998.0, 4), volume=Quantity(value=Decimal("0")))
    bars = [
        _flat(ENTRY, 1), _flat(ENTRY, 2), _flat(ENTRY, 3), dry,
        _flat(ENTRY, 5),  # the resting exit fills here
        _bar(ENTRY, ENTRY, 995.0, 998.0, 6),  # pierces only lot A's old stop
    ]
    result = BacktestEngine(
        initial_capital=CAPITAL, stop_gap_bps=0, partial_fills=True, max_fill_fraction=1,
    ).run(_Scripted(script), bars)
    assert [f["qty"] for f in result.fills if f["side"] == "SELL"] == [10.0]
