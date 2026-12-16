"""The report helpers added next to ``compute_statistics`` / ``total_return``."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_analytics.reports import buy_and_hold, cagr
from tradex_analytics.trade_metrics import average_holding_minutes, max_consecutive_losses
from tradex_domain.trades import Trade

_T0 = datetime(2026, 9, 23, 10, 0)


def _trip(pnl: int, minutes: int = 30) -> Trade:
    return Trade(
        symbol="X", side="LONG", quantity=Decimal(1),
        entry_time=_T0, entry_price=Decimal(100),
        exit_time=_T0 + timedelta(minutes=minutes), exit_price=Decimal(100 + pnl),
        gross_pnl=Decimal(pnl), costs=Decimal(0), net_pnl=Decimal(pnl),
        holding_period=timedelta(minutes=minutes),
    )


def test_max_consecutive_losses() -> None:
    assert max_consecutive_losses([_trip(p) for p in (100, -50, 30, -20, -10)]) == 2
    assert max_consecutive_losses([]) == 0
    assert max_consecutive_losses([_trip(5), _trip(0), _trip(5)]) == 0


def test_average_holding_minutes() -> None:
    assert average_holding_minutes([_trip(1, 10), _trip(1, 50)]) == 30
    assert average_holding_minutes([]) == 0.0


def test_buy_and_hold() -> None:
    assert buy_and_hold([100, 110, 99], 1000) == [1000, 1100, 990]
    assert buy_and_hold([], 1000) == []


def test_cagr() -> None:
    assert cagr(0.10, 365) == pytest.approx(0.10)
    assert cagr(0.10, 10) is None
