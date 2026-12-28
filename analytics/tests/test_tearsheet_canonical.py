"""The tearsheet must agree with the canonical ratio functions (audit S1)."""

from __future__ import annotations

import pytest
from tradex_analytics.reports import (
    cagr,
    calmar_ratio,
    max_drawdown,
    sortino_ratio,
    tearsheet,
    total_return,
)

RETURNS = [0.01, -0.02, 0.01, 0.01]  # daily, under 30 bars


def _equity_from_returns(rets: list[float], base: float = 1.0) -> list[float]:
    curve, equity = [base], base
    for r in rets:
        equity *= 1 + r
        curve.append(equity)
    return curve


def test_tearsheet_sortino_matches_canonical() -> None:
    ts = tearsheet(RETURNS)
    canonical = sortino_ratio(RETURNS)
    assert ts["sortino_ratio"] == pytest.approx(canonical, rel=1e-9)


def test_tearsheet_calmar_matches_canonical() -> None:
    returns = [0.01, -0.02] + [0.005] * 58  # 60 daily bars, includes a drawdown
    ts = tearsheet(returns)
    curve = _equity_from_returns(returns)
    canonical = calmar_ratio(
        cagr(total_return(curve), len(returns)), max_drawdown(curve)
    )
    assert canonical is not None
    assert ts["calmar_ratio"] == pytest.approx(canonical, rel=1e-9)


def test_tearsheet_calmar_maps_under_30_day_none_to_zero() -> None:
    ts = tearsheet(RETURNS)
    curve = _equity_from_returns(RETURNS)
    # Canonical: CAGR is None under 30 days, so calmar_ratio is None.
    assert (
        calmar_ratio(cagr(total_return(curve), len(RETURNS)), max_drawdown(curve))
        is None
    )
    # The tearsheet's dict contract keeps the metric a float: None -> 0.0.
    assert ts["calmar_ratio"] == 0.0
