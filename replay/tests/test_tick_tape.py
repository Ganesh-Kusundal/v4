"""``tick_exits`` in the offline drivers: modelled ticks ahead of each bar."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Quote
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine
from tradex_replay.drivers import ReplayRun, _tick_tape

_A, _B = Equity.of("NSE", "AAA"), Equity.of("NSE", "BBB")
_T0 = datetime(2026, 1, 1, 4, 0, tzinfo=UTC)
_ON = SimpleNamespace(execution_knobs=SimpleNamespace(tick_exits=True))
_OFF = SimpleNamespace(execution_knobs=SimpleNamespace(tick_exits=False))


def _bar(minute: int, o: str, h: str, low: str, c: str, inst: Any = _A, tf: Any = Timeframe.M1):
    o_, h_, l_, c_ = (Price(value=Decimal(x)) for x in (o, h, low, c))
    return Candle(
        instrument=inst, timeframe=tf, ohlc=OHLC(open=o_, high=h_, low=l_, close=c_),
        volume=Quantity(value=Decimal("1000")), timestamp=_T0 + timedelta(minutes=minute),
    )


def _shape(events: Any) -> list[tuple[str, int, str]]:
    return [
        (e.instrument.symbol, int((e.timestamp - _T0).total_seconds()),
         str(e.ltp.value) if isinstance(e, Quote) else "bar")
        for e in events
    ]


def test_ticks_of_bars_sharing_a_minute_are_merged_by_time() -> None:
    up, down = _bar(0, "10", "12", "9", "11"), _bar(0, "20", "22", "19", "19.5", _B)
    assert _shape(_tick_tape(_ON, [up, down])) == [
        ("AAA", 0, "10"), ("BBB", 0, "20"),
        ("AAA", 20, "9"), ("BBB", 20, "22"),
        ("AAA", 40, "12"), ("BBB", 40, "19"),
        ("AAA", 59, "11"), ("BBB", 59, "19.5"),
        ("AAA", 0, "bar"), ("BBB", 0, "bar"),
    ]
    assert list(_tick_tape(_OFF, [up, down])) == [up, down]


def test_a_tape_with_its_own_quotes_is_not_expanded() -> None:
    tape = [Quote(instrument=_A, ltp=Price(value=Decimal("10")), timestamp=_T0),
            _bar(0, "10", "12", "9", "11")]
    assert list(_tick_tape(_ON, tape)) == tape


def test_only_one_minute_bars_can_be_expanded() -> None:
    with pytest.raises(ValueError, match="M1"):
        list(_tick_tape(_ON, [_bar(0, "10", "12", "9", "11", tf=Timeframe.M5)]))


@dataclass
class _Recorder:
    """Recording-only long with a bracket, declared on the first bar."""

    strategy_id: str = "recorder"

    def __post_init__(self) -> None:
        self.signals: list[Signal] = []
        self.bars: list[datetime] = []

    def on_bar(self, context: Any, candle: Any) -> None:
        self.bars.append(candle.timestamp)
        if len(self.bars) == 1:
            self.signals.append(Signal(
                instrument=_A, direction=OrderSide.BUY, strength=1.0, reason="long",
                metadata={"quantity": "10", "stop_loss_price": 95.0, "target_price": 105.0},
                timestamp=candle.timestamp,
            ))


@pytest.mark.parametrize(
    ("close", "second", "kind"),
    # Both levels sit inside bar 1. A rising bar is modelled low first, a
    # falling one high first, and the first level reached wins.
    [("101", 20, "stop"), ("99", 20, "target")],
)
def test_the_modelled_order_decides_a_bar_that_spans_both_levels(
    close: str, second: int, kind: str
) -> None:
    tape = [_bar(0, "100", "100", "100", "100"), _bar(1, "100", "106", "94", close)]
    strategy = _Recorder()
    result = BacktestEngine(tick_exits=True).run(strategy, tape)
    assert strategy.bars == [_T0, _T0 + timedelta(minutes=1)]
    entry, exit_ = result.fills
    assert (entry["time"], entry["price"]) == (_T0 + timedelta(minutes=1), 100.0)
    assert (exit_["time"], exit_["exit_kind"]) == (
        _T0 + timedelta(minutes=1, seconds=second), kind,
    )


@pytest.mark.parametrize(
    ("bar", "price"),
    [
        (("100", "106", "94", "99"), 105.0),  # crossed inside the bar: the level
        (("107", "108", "106", "107"), 107.0),  # the bar opened past it: the open
    ],
)
def test_a_modelled_target_improves_only_on_the_bar_open(bar, price) -> None:
    tape = [_bar(0, "100", "100", "100", "100"), _bar(1, "100", "100", "100", "100"),
            _bar(2, *bar)]
    result = BacktestEngine(tick_exits=True).run(_Recorder(), tape)
    _, exit_ = result.fills
    assert (exit_["exit_kind"], exit_["price"]) == ("target", price)


def test_seek_stops_between_two_ticks_of_one_bar() -> None:
    stepped: list[Any] = []

    def _factory() -> Any:
        stepped.clear()
        return SimpleNamespace(
            execution_knobs=_ON.execution_knobs, on_handler_error="count_and_continue",
            step=lambda e, warmup: stepped.append(e), close=lambda: None,
        )

    run = ReplayRun("r", pipeline_factory=_factory, events=[
        _bar(0, "10", "12", "9", "11"), _bar(1, "11", "12", "9", "11"),
    ])
    run.seek(_T0 + timedelta(seconds=80))
    assert _shape(stepped)[-3:] == [("AAA", 0, "bar"), ("AAA", 60, "11"), ("AAA", 80, "9")]
