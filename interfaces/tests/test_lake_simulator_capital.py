"""simulate-portfolio splits capital over the symbols that have bars (audit S9).

``_run_portfolio`` divided ``initial_capital`` by ``len(codes)`` — including
symbols the lake has nothing for — and then skipped those symbols in the
engine loop. With one unavailable code in a three-code request, every tradable
engine started at capital × ⅔ and the combined ``final_equity`` opened ~33%
under the requested capital before a single trade.

The pinned contract: per-engine capital = capital / <count of symbols with
bars>, so all-flat strategies end exactly at the full capital regardless of
unavailable codes.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from tradex_interfaces.lake.simulator import run_portfolio
from tradex_interfaces.routes.lake_simulator import LakePortfolioRequest


def _flat_bars(symbol: str, count: int = 60) -> list[dict[str, Any]]:
    """Identical daily bars: sma_cross can never cross, so the engine never
    trades and every equity point equals the capital it was seeded with."""
    day0 = date(2026, 1, 1)
    return [
        {
            "symbol": symbol,
            "time": (day0 + timedelta(days=i)).isoformat(),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1_000,
        }
        for i in range(count)
    ]


@pytest.fixture()
def stub_lake(monkeypatch) -> dict[str, int]:
    """The lake loader, stubbed: BOGUS.NS has no bars, the others trade flat."""
    calls: dict[str, int] = {}

    def _load(symbol_raw: str, limit_days: int, end_date: str | None) -> list[dict[str, Any]]:
        calls[symbol_raw] = calls.get(symbol_raw, 0) + 1
        if symbol_raw == "BOGUS.NS":
            return []
        return _flat_bars(symbol_raw.removesuffix(".NS"))

    monkeypatch.setattr(
        "tradex_interfaces.lake.daily_bars.load_daily_bars", _load
    )
    return calls


def test_unavailable_codes_do_not_shrink_capital(stub_lake) -> None:
    result = run_portfolio(
        LakePortfolioRequest(
            codes=["RELIANCE.NS", "TCS.NS", "BOGUS.NS"],
            initial_capital=300_000,
            days=252,
        )
    )
    assert result["source_by_symbol"]["BOGUS.NS"] == "unavailable"
    assert result["source_by_symbol"]["RELIANCE.NS"] == "datalake"
    # 300_000 split over the TWO tradable symbols, not the three requested
    # codes: two flat curves of 150_000 each sum to the full capital.
    assert result["final_equity"] == pytest.approx(300_000)
    assert result["final_equity"] != pytest.approx(200_000)


def test_all_tradable_splits_over_every_code(stub_lake) -> None:
    result = run_portfolio(
        LakePortfolioRequest(
            codes=["RELIANCE.NS", "TCS.NS"], initial_capital=300_000
        )
    )
    assert result["final_equity"] == pytest.approx(300_000)


def test_fractional_capital_is_not_truncated(stub_lake) -> None:
    """Capital rides the engine seam as Decimal, not through float division
    and an int() truncation: 100_001 split over three flat strategies ends
    at the full requested capital, not at int(100_001/3) * 3 = 99_999."""
    result = run_portfolio(
        LakePortfolioRequest(
            codes=["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"],
            initial_capital=100_001,
            days=252,
        )
    )
    assert result["final_equity"] == pytest.approx(100_001, abs=0.001)


def test_no_tradable_codes_does_not_divide_by_zero(stub_lake, monkeypatch) -> None:
    """Every requested code unavailable: the route degrades to the empty
    answer at the requested capital, never a ZeroDivisionError."""
    monkeypatch.setattr(
        "tradex_interfaces.lake.daily_bars.load_daily_bars",
        lambda *args, **kwargs: [],
    )
    result = run_portfolio(
        LakePortfolioRequest(codes=["BOGUS.NS"], initial_capital=50_000)
    )
    assert result["equity_curve"] == []
    assert result["final_equity"] == pytest.approx(50_000)
