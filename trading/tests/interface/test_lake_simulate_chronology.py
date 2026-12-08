"""Simulator chronology regressions on the core port (spec 0007 P2 Task 5).

Ported from the deleted TS ``backtestEngine.chronology.test.ts``: prior-bar
signal executes at today's open, intrabar protection runs stop-before-target
including same-bar entries, gap-through fills at the open, and the money
fields stay currency-neutral with documented legacy aliases.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")

from tradex_interfaces.routes.lake_simulator import simulate  # noqa: E402


def _bar(day: str, open_: float, high: float, low: float, close: float) -> dict:
    return {"time": day, "open": open_, "high": high, "low": low, "close": close, "volume": 1000}


BASE = {
    "symbol": "AAA.NS",
    "strategy": "sma_crossover",
    "fast_period": 2,
    "slow_period": 3,
    "rsi_oversold": 32,
    "rsi_overbought": 68,
    "bollinger_std": 2,
    "position_size_pct": 100,
    "stop_loss_pct": 8,
    "take_profit_pct": 0,
    "commission_bps": 0,
    "slippage_bps": 0,
    "initial_capital": 100_000,
    "risk_free_rate_pct": 0,
    "lookback_days": 252,
    "start_date": None,
    "end_date": None,
}


class TestSimulatorChronology:
    def test_entry_at_open_can_stop_out_same_bar(self):
        bars = [
            _bar("2026-01-01", 100, 101, 99, 100),
            _bar("2026-01-02", 100, 101, 99, 100),
            _bar("2026-01-03", 100, 101, 99, 100),
            _bar("2026-01-04", 100, 111, 99, 110),
            _bar("2026-01-05", 108, 112, 95, 60),
            _bar("2026-01-06", 60, 61, 59, 60),
            _bar("2026-01-07", 60, 61, 59, 60),
        ]
        trades = simulate(bars, dict(BASE))["trades"]
        assert len(trades) == 1
        assert trades[0]["entry_date"] == "2026-01-05"
        assert trades[0]["exit_date"] == "2026-01-05"
        assert trades[0]["exit_reason"] == "stop_loss"
        assert trades[0]["exit_price"] == 99.36

    def test_both_levels_touched_stop_wins(self):
        bars = [
            _bar("2026-01-01", 100, 101, 99, 100),
            _bar("2026-01-02", 100, 101, 99, 100),
            _bar("2026-01-03", 100, 101, 99, 100),
            _bar("2026-01-04", 100, 111, 99, 110),
            _bar("2026-01-05", 100, 130, 90, 60),
            _bar("2026-01-06", 60, 61, 59, 60),
            _bar("2026-01-07", 60, 61, 59, 60),
        ]
        trades = simulate(bars, {**BASE, "take_profit_pct": 10})["trades"]
        assert len(trades) == 1
        assert trades[0]["exit_reason"] == "stop_loss"
        assert trades[0]["exit_price"] == 92

    def test_gap_below_stop_fills_at_open(self):
        bars = [
            _bar("2026-01-01", 100, 101, 99, 100),
            _bar("2026-01-02", 100, 101, 99, 100),
            _bar("2026-01-03", 100, 101, 99, 100),
            _bar("2026-01-04", 100, 111, 99, 110),
            _bar("2026-01-05", 100, 101, 99, 100),
            _bar("2026-01-06", 85, 86, 84, 85),
            _bar("2026-01-07", 85, 86, 84, 85),
        ]
        trades = simulate(bars, dict(BASE))["trades"]
        assert len(trades) == 1
        assert trades[0]["exit_reason"] == "stop_loss"
        assert trades[0]["exit_price"] == 85

    def test_prior_bar_signal_entry_at_today_open(self):
        bars = [
            _bar("2026-01-01", 100, 101, 99, 100),
            _bar("2026-01-02", 100, 101, 99, 100),
            _bar("2026-01-03", 100, 101, 99, 100),
            _bar("2026-01-04", 100, 111, 99, 110),
            _bar("2026-01-05", 105, 106, 104, 105),
            _bar("2026-01-06", 105, 106, 104, 100),
            _bar("2026-01-07", 100, 101, 99, 95),
        ]
        trades = simulate(bars, {**BASE, "stop_loss_pct": 0})["trades"]
        closed = [t for t in trades if t["exit_reason"] in ("signal", "end_of_window")]
        assert closed
        assert closed[0]["entry_date"] == "2026-01-05"
        assert closed[0]["entry_price"] == 105

    def test_currency_neutral_money_fields(self):
        bars = [
            _bar("2026-01-01", 100, 101, 99, 100),
            _bar("2026-01-02", 100, 101, 99, 100),
            _bar("2026-01-03", 100, 101, 99, 100),
            _bar("2026-01-04", 100, 111, 99, 110),
            _bar("2026-01-05", 105, 106, 104, 105),
            _bar("2026-01-06", 105, 106, 104, 105),
            _bar("2026-01-07", 106, 107, 105, 106),
        ]
        result = simulate(bars, {**BASE, "stop_loss_pct": 0, "commission_bps": 5})
        assert result["metrics"]["currency"] == "INR"
        assert isinstance(result["metrics"]["net_profit"], float)
        assert result["metrics"]["net_profit_usd"] == result["metrics"]["net_profit"]
        assert result["metrics"]["total_fees_usd"] == result["metrics"]["total_fees"]
        assert result["trades"]
        assert result["trades"][0]["pnl"] == result["trades"][0]["pnl_usd"]
        assert result["metrics"]["profit_factor"] is None
