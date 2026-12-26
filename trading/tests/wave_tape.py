"""Synthetic 1-minute sessions that swing enough to flip a HalfTrend."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.value_objects import Price, Quantity

#: Tuesday; three sessions fit before the weekend.
FIRST_OPEN = datetime(2026, 9, 22, 9, 15)


def wave_sessions(instrument: Any, *, days: int) -> list[Candle]:
    """*days* full IST sessions of a 3% sine wave around 1000, 150 minutes long."""

    def price(minute: int) -> float:
        return round(1000 + 30 * math.sin(2 * math.pi * minute / 150), 2)

    candles = []
    for i in range(days * 375):
        opened, closed = price(i), price(i + 1)
        candles.append(
            Candle(
                instrument=instrument,
                timeframe=Timeframe.M1,
                ohlc=OHLC(*(
                    Price(value=Decimal(str(p)))
                    for p in (opened, max(opened, closed), min(opened, closed), closed)
                )),
                volume=Quantity(value=Decimal(10_000)),
                timestamp=FIRST_OPEN + timedelta(days=i // 375, minutes=i % 375),
            )
        )
    return candles
