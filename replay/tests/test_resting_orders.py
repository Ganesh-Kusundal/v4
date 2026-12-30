"""Volume-capped orders that rest across bars (``partial_fills``)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from itertools import accumulate

import pytest
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.corporate_actions import CorporateAction, CorporateActionStore
from tradex_replay.backtest import BacktestEngine

INST = Equity.of("NSE", "TEST")
T0 = datetime(2026, 7, 1, 9, 15)
BUY, SELL = OrderSide.BUY, OrderSide.SELL
LEGS = {"stop_loss_price": 95.0, "target_price": 120.0}


def _bar(i: int, price: float, *, low: float | None = None, vol: int = 100, day: int = 0) -> Candle:
    def p(v: float) -> Price:
        return Price(Decimal(str(v)))

    return Candle(
        instrument=INST, timeframe=Timeframe.M1,
        ohlc=OHLC(open=p(price), high=p(price), low=p(low or price), close=p(price)),
        volume=Quantity(Decimal(vol)), timestamp=T0 + timedelta(days=day, minutes=i),
    )


class _Scripted:
    """Returns the scripted ``(side, qty, metadata)`` for each bar number."""

    strategy_id = "resting"

    def __init__(self, script: dict) -> None:
        self._script, self._bar, self.signals = script, -1, []

    def on_bar(self, context, candle):
        self._bar += 1
        if self._bar not in self._script:
            return None
        side, qty, meta = self._script[self._bar]
        signal = Signal(
            instrument=INST, direction=side, strength=1.0, reason="scripted",
            quantity=Quantity(Decimal(qty)), metadata=dict(meta), timestamp=candle.timestamp,
        )
        self.signals.append(signal)
        return signal

    def on_quote(self, context, quote): ...
    def on_depth(self, context, depth): ...
    def on_fill(self, context, fill): ...


def _run(script, bars, **kw):
    """Each bar fills at most a tenth of its volume."""
    kw.setdefault("initial_capital", 100_000)
    return BacktestEngine(partial_fills=True, max_fill_fraction=0.1, **kw).run(
        _Scripted(script), bars,
    )


def _signed(result) -> list[float]:
    return [
        f["qty"] if f["side"] == "BUY" else -f["qty"]
        for f in result.fills if not f["rejected"]
    ]


def test_a_remainder_the_cash_cannot_buy_ends_rejected_and_the_run_finishes() -> None:
    result = _run(
        {0: (BUY, 100, {})}, [_bar(0, 100), _bar(1, 100), _bar(2, 300, vol=9000), _bar(3, 300)],
        initial_capital=12_000,
    )
    assert _signed(result) == [10.0]
    assert [f["rejected"] for f in result.fills] == [False, True]
    assert result.num_unfilled == 0


def test_a_run_may_end_with_a_bracket_entry_still_resting() -> None:
    result = _run({0: (BUY, 100, LEGS)}, [_bar(0, 100), _bar(1, 100), _bar(2, 100)])
    assert _signed(result) == [10.0, 10.0]
    assert result.num_unfilled == 1


def test_a_run_may_end_with_a_protective_exit_still_resting() -> None:
    result = _run(
        {0: (BUY, 50, LEGS)},
        [_bar(0, 100), _bar(1, 100, vol=500), _bar(2, 98, low=90), _bar(3, 98)],
    )
    assert _signed(result) == [50.0, -10.0, -10.0]
    assert result.num_unfilled == 1


def test_an_order_filled_on_the_last_bar_is_not_cancelled_or_counted_unfilled() -> None:
    result = _run({0: (BUY, 10, LEGS)}, [_bar(0, 100), _bar(1, 100)])
    assert _signed(result) == [10.0]
    assert result.num_unfilled == 0


def test_a_strategy_exit_beside_a_resting_protective_exit_never_goes_short() -> None:
    result = _run(
        {0: (BUY, 50, LEGS), 2: (SELL, 50, {})},
        [_bar(0, 100), _bar(1, 100, vol=500), _bar(2, 98, low=90)]
        + [_bar(i, 98) for i in range(3, 12)],
    )
    assert sum(_signed(result)) == 0.0
    assert min(accumulate(_signed(result))) == 0.0


def test_a_stop_beside_a_resting_strategy_exit_never_goes_short() -> None:
    result = _run(
        {0: (BUY, 50, LEGS), 1: (SELL, 50, {})},
        [_bar(0, 100), _bar(1, 100, vol=500), _bar(2, 98), _bar(3, 98, low=90)]
        + [_bar(i, 98) for i in range(4, 12)],
    )
    assert sum(_signed(result)) == 0.0
    assert min(accumulate(_signed(result))) == 0.0


def test_a_resting_bracket_entry_fills_on_past_its_own_stop_or_target() -> None:
    for gap in (94, 125):
        result = _run(
            {0: (BUY, 20, LEGS)}, [_bar(0, 100), _bar(1, 100), _bar(2, gap), _bar(3, gap)],
        )
        assert _signed(result)[:2] == [10.0, 10.0]


def _split(ratio: float) -> CorporateActionStore:
    store = CorporateActionStore()
    store.add_typed(CorporateAction(
        instrument="TEST", action_type="SPLIT", ex_date="2026-07-02", ratio=ratio,
    ))
    return store


@pytest.mark.parametrize("level", [98, 110])  # below the stop, and recovered above it
@pytest.mark.parametrize("ratio", [2.0, 0.5])
def test_a_resting_exit_completes_across_a_split(ratio: float, level: float) -> None:
    result = _run(
        {0: (BUY, 50, LEGS)},
        [_bar(0, 100), _bar(1, 100, vol=500), _bar(2, 98, low=90)]
        + [_bar(i, level / ratio, day=1) for i in range(3, 16)],
        corporate_actions=_split(ratio),
    )
    # 10 sold before the split; the other 40 are 40 * ratio shares after it.
    assert _signed(result)[:2] == [50.0, -10.0]
    assert sum(_signed(result)[2:]) == -40.0 * ratio
    assert result.end_positions == []
    assert result.num_unfilled == 0


@pytest.mark.parametrize("ratio", [2.0, 0.5])
def test_a_resting_entry_and_its_stop_are_rescaled_by_a_split(ratio: float) -> None:
    result = _run(
        {0: (BUY, 100, LEGS)},
        [_bar(0, 100), _bar(1, 100), _bar(2, 100 / ratio, vol=9000, day=1),
         _bar(3, 98 / ratio, low=90 / ratio, vol=9000, day=1),
         _bar(4, 98 / ratio, vol=9000, day=1)],
        corporate_actions=_split(ratio),
    )
    fills = _signed(result)
    assert fills[:2] == [10.0, 90.0 * ratio]
    assert sum(fills[2:]) == -100.0 * ratio
    assert result.end_positions == []
