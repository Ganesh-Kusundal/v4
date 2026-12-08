"""Core portfolio simulator vs TS-captured golden parity (spec 0007 P2 Task 3).

Fixtures: ``golden/simulate_fixture.json`` (FIXTURE.NS) and
``golden/portfolio_fixture.json`` (FIXTURE2.NS). Expected output captured
from the TS ``simulateSeededPortfolio`` pure core
(``golden/portfolio.json``). Exact equality on curve, markers, and totals.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")

from tradex_interfaces.routes.lake_simulator import simulate_portfolio  # noqa: E402

HERE = Path(__file__).resolve().parent


def _load(name: str) -> dict:
    return json.loads((HERE / "golden" / f"{name}.json").read_text())


class TestLakePortfolioParity:
    def test_matches_ts_golden(self):
        a = _load("simulate_fixture")
        b = _load("portfolio_fixture")
        series = {
            a["symbol"]: [dict(bar, volume=1000) for bar in a["bars"]],
            b["symbol"]: [dict(bar, volume=1000) for bar in b["bars"]],
        }

        result = simulate_portfolio(
            series,
            [a["symbol"], b["symbol"]],
            fast_ma=12,
            slow_ma=35,
            initial_capital=100000,
            fee_rate=0.0005,
        )

        golden = _load("portfolio")
        assert result["equity_curve"] == golden["equity_curve"]
        assert result["daily_rets"] == golden["daily_rets"]
        assert result["trade_markers"] == golden["trade_markers"]
        assert result["trade_log"] == golden["trade_log"]
        assert result["final_equity"] == golden["final_equity"]
        assert result["max_drawdown"] == golden["max_drawdown"]
        assert result["total_fees"] == golden["total_fees"]
        assert result["wins"] == golden["wins"]
        assert result["total_closed"] == golden["total_closed"]
        assert result["min_len"] == golden["min_len"]
