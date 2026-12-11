"""Core simulator vs TS-captured golden parity (spec 0007 P2 Task 1).

The fixture bars and case params live in ``golden/simulate_fixture.json``;
expected outputs were captured from the TS ``simulateBacktest`` pure core
(``golden/simulate.json`` via ``capture_simulate_goldens.ts``). Equality is
exact on metrics, equity curve points, monthly returns, and trades.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")

from tradex_interfaces.routes.lake_simulator import simulate  # noqa: E402

HERE = Path(__file__).resolve().parent


def _fixture() -> dict:
    return json.loads((HERE / "golden" / "simulate_fixture.json").read_text())


def _golden() -> dict:
    return json.loads((HERE / "golden" / "simulate.json").read_text())


class TestLakeSimulateParity:
    @pytest.mark.parametrize(
        "case_name",
        ["sma_default", "sma_tight", "rsi_default", "breakout_default", "bollinger_default"],
    )
    def test_matches_ts_golden(self, case_name):
        fixture = _fixture()
        params = dict(fixture["cases"][case_name])
        params["symbol"] = fixture["symbol"]
        bars = [dict(b, volume=1000) for b in fixture["bars"]]

        result = simulate(bars, params)

        assert result == _golden()[case_name]

    def test_sanitize_defaults_match_ts(self):
        from tradex_interfaces.routes.lake_simulator import (
            SimulateValidationError,
            sanitize_simulate_params,
        )

        assert sanitize_simulate_params({})["strategy"] == "sma_crossover"
        assert sanitize_simulate_params({})["fast_period"] == 15
        assert sanitize_simulate_params({})["slow_period"] == 45
        assert sanitize_simulate_params({"strategy": "rsi_mean_reversion"})["fast_period"] == 14
        with pytest.raises(SimulateValidationError):
            sanitize_simulate_params({"strategy": "bogus"})
        clamped = sanitize_simulate_params({"fast_period": 999, "slow_period": 1})
        assert clamped["slow_period"] > clamped["fast_period"]

    def test_sanitize_rejects_inverted_dates(self):
        from tradex_interfaces.routes.lake_simulator import (
            SimulateValidationError,
            sanitize_simulate_params,
        )

        with pytest.raises(SimulateValidationError):
            sanitize_simulate_params({"start_date": "2026-05-01", "end_date": "2026-01-01"})
