"""W3B T5: a real OrderFilled freezes the bar the strategy acted on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

from tradex_domain import Candle, Equity, OrderSide, Price, Quantity, Timeframe
from tradex_domain.events import BarRevised, OrderFilled, Quote
from tradex_domain.execution import Fill
from tradex_domain.value_objects import OrderId
from tradex_market_data.aggregator import SessionBarAggregator
from tradex_market_data.feed.service import FeedService
from tradex_reactive.bus import ReactiveBus

INST = Equity.of("NSE", "RELIANCE")


class _Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


def _quote(ts: datetime, px: str, volume: str = "1") -> Quote:
    return Quote(instrument=INST, ltp=Price(value=Decimal(px)), timestamp=ts,
                 volume=Quantity(value=Decimal(volume)))


def _run(fill: bool) -> list[BarRevised]:
    bus = ReactiveBus()
    clock = _Clock()
    agg = SessionBarAggregator(bus, [INST], Timeframe.M1, now=clock)
    feed = FeedService(broker=MagicMock(), bus=bus)
    feed.bind_bar_aggregator(agg)
    revised: list[BarRevised] = []
    bus.of_type(BarRevised).subscribe(revised.append)
    t0 = datetime(2026, 7, 15, 4, 30, 0)  # 10:00 IST, utc-aware below
    t0 = t0.replace(tzinfo=UTC)
    bus.publish(_quote(t0 + timedelta(seconds=5), "100"))
    bus.publish(_quote(t0 + timedelta(seconds=65), "101"))  # closes the 10:00 bar
    if fill:
        bus.publish(OrderFilled(fill=Fill(
            order_id=OrderId("o1"), instrument=INST, side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")), price=Price(value=Decimal("101")),
            timestamp=t0 + timedelta(seconds=66))))
    clock.t += 5
    bus.publish(_quote(t0 + timedelta(seconds=30), "150"))  # late print, in window
    return revised


def test_fill_freezes_bar() -> None:
    assert _run(fill=False), "control: an unfilled bar must still be revisable"
    assert _run(fill=True) == []


def test_candle_volume_is_what_traded_not_the_day_total() -> None:
    bus = ReactiveBus()
    SessionBarAggregator(bus, [INST], Timeframe.M1)
    candles: list[Candle] = []
    bus.of_type(Candle).subscribe(candles.append)
    t0 = datetime(2026, 7, 15, 4, 30, tzinfo=UTC)
    for second, total in [(5, "1000000"), (30, "1000040"), (65, "1000055")]:
        bus.publish(_quote(t0 + timedelta(seconds=second), "100", total))
    assert [c.volume.value for c in candles] == [40]
