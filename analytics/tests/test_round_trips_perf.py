"""Excursion timestamps are built once per call, not once per trade.

``_excursions`` used to rebuild ``[b.timestamp for b in series]`` for every
matched trade — O(trades x bars). The characterization half pins the exact
MAE/MFE values (already pinned for a single trade in
``trading/tests/analytics/test_trade_metrics.py``); the complexity half counts
how many bar elements the caller's series is iterated over.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from tradex_analytics._round_trips import round_trip_trades
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.enums import OrderSide
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price, Quantity

RELIANCE = Equity.of("NSE", "RELIANCE")
T0 = datetime(2026, 9, 1, 9, 15, tzinfo=UTC)


class _CountingSequence(Sequence):
    """A candle sequence that counts elements yielded by iteration."""

    def __init__(self, items: list[Candle]) -> None:
        self._items = items
        self.iterated = 0

    def __len__(self) -> int:
        return len(self._items)

    def __getitem__(self, index):  # type: ignore[no-untyped-def]
        return self._items[index]

    def __iter__(self) -> Iterator[Candle]:
        for item in self._items:
            self.iterated += 1
            yield item


def _bar(minutes: int, high: str, low: str) -> Candle:
    return Candle(
        instrument=RELIANCE,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal(low)),
            high=Price(value=Decimal(high)),
            low=Price(value=Decimal(low)),
            close=Price(value=Decimal(high)),
        ),
        volume=Quantity(value=Decimal("100")),
        timestamp=T0 + timedelta(minutes=minutes),
    )


def _fill(side: OrderSide, qty: str, price: str, minutes: int, order: str) -> Fill:
    return Fill(
        order_id=OrderId(value=order),
        instrument=RELIANCE,
        side=side,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)),
        timestamp=T0 + timedelta(minutes=minutes),
    )


def test_excursion_timestamps_iterated_once_per_call_not_per_trade() -> None:
    bars_list = [_bar(i, high="110", low="90") for i in range(300)]
    # One wide bar inside every holding window, so MAE/MFE are non-trivial.
    bars_list[150] = _bar(150, high="118", low="96")
    bars = _CountingSequence(bars_list)

    fills = []
    for k in range(20):
        start = k * 10
        fills.append(_fill(OrderSide.BUY, "10", "100", start, f"e{k}"))
        fills.append(_fill(OrderSide.SELL, "10", "110", start + 5, f"x{k}"))

    trades = round_trip_trades(fills, bars_by_symbol={"RELIANCE": bars})

    assert len(trades) == 20
    # Values unchanged: long from 100 over [entry, entry+5] bars.
    assert trades[0].mae == Decimal("10.00")  # low 90
    assert trades[0].mfe == Decimal("10.00")  # high 110
    # The trade whose window covers minute 150 sees the wide bar.
    covering = [t for t in trades if t.entry_time <= T0 + timedelta(minutes=150) <= t.exit_time]
    # Minute 150's wide bar sets the favourable extreme; the ordinary bars'
    # low (90) still sets the adverse one — exactly as before the hoist.
    assert covering and covering[0].mae == Decimal("10.00")
    assert covering[0].mfe == Decimal("18.00")
    # Complexity: 300 bars iterated once for the whole call, not 20 times.
    assert bars.iterated <= len(bars_list)
