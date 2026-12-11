"""Options maths parity with the TypeScript source (optionsMath.ts) and property tests.

``options.json`` (end-of-wave-1 golden) covers only ``bsmPriceAndGreeks``; payoff, compare,
surface and diagnostics are checked against ``data/options_ts_parity.json``, captured by
running the pure functions of optionsMath.ts under node over fixed inputs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from tradex_analytics.options import (
    analyze_options_payoff,
    bsm_price_and_greeks,
    compare_options_strategies,
    compute_volatility_surface,
    diagnose_volatility_surface,
)

HERE = Path(__file__).parent
GOLDEN = json.loads((HERE.parents[1] / "tests/golden/fixtures/ts_parity/options.json").read_text())
TS = json.loads((HERE / "data/options_ts_parity.json").read_text())

LEGS_A = [
    {"option_type": "call", "strike": 100, "qty": 1},
    {"option_type": "call", "strike": 110, "qty": -1},
]
LEGS_B = [
    {"option_type": "put", "strike": 95, "qty": 1, "premium": 2.5},
    {"option_type": "call", "strike": 105, "qty": -2},
]
BASE = dict(
    entry_spot=100,
    expiry_days=30,
    risk_free_rate=0.06,
    volatility=0.25,
    multiplier=50,
    commission_rate=0.001,
)
OBS = [
    {"strike": 90, "time_to_expiry": 0.1, "implied_volatility": 0.3},
    {"strike": 100, "time_to_expiry": 0.1, "implied_volatility": 0.25},
    {"strike": 110, "time_to_expiry": 0.1, "implied_volatility": 0.27},
    {"strike": 90, "time_to_expiry": 0.5, "implied_volatility": 0.28},
    {"strike": 100, "time_to_expiry": 0.5, "implied_volatility": 0.24},
    {"strike": 120, "time_to_expiry": 0.5, "implied_volatility": 0.26},
]
BAD = [
    {"strike": 90, "time_to_expiry": 0.1, "implied_volatility": 0.9},
    {"strike": 100, "time_to_expiry": 0.1, "implied_volatility": 0.1},
    {"strike": 110, "time_to_expiry": 0.1, "implied_volatility": 0.6},
    {"strike": 120, "time_to_expiry": 0.3, "implied_volatility": 0.2},
]


def _same(a, b, path=""):
    """Deep equality; JSON drops undefined, so None == missing key."""
    if isinstance(a, dict) or isinstance(b, dict):
        a, b = (
            {k: v for k, v in a.items() if v is not None},
            {k: v for k, v in b.items() if v is not None},
        )
        assert a.keys() == b.keys(), path
        for k in a:
            _same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _same(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert a == pytest.approx(b, rel=1e-9, abs=1e-12), path
    else:
        assert a == b, path


@pytest.mark.parametrize("case", GOLDEN["functions"]["bsmPriceAndGreeks"], ids=lambda c: c["label"])
def test_bsm_matches_end_of_wave_1_fixture(case):
    i = case["input"]
    got = bsm_price_and_greeks(i["optionType"], i["S"], i["K"], i["T"], i["r"], i["sigma"], i["q"])
    _same(got, case["output"])


CASES = [(c["input"], c["output"]) for c in GOLDEN["functions"]["bsmPriceAndGreeks"]]


@pytest.mark.parametrize("K", [80, 100, 120])
@pytest.mark.parametrize("q", [0.0, 0.02])
def test_put_call_parity(K, q):
    S, T, r, sig = 100.0, 0.5, 0.06, 0.3
    c = bsm_price_and_greeks("call", S, K, T, r, sig, q)["price"]
    p = bsm_price_and_greeks("put", S, K, T, r, sig, q)["price"]
    # normCdf is a 1.5e-7 approximation, so parity holds to ~1e-5 on price.
    assert c - p == pytest.approx(S * math.exp(-q * T) - K * math.exp(-r * T), abs=1e-5)


@pytest.mark.parametrize("K", [60, 100, 140])
@pytest.mark.parametrize("q", [0.0, 0.03])
def test_delta_bounds(K, q):
    S, T, r, sig = 100.0, 0.5, 0.06, 0.3
    dq = math.exp(-q * T)
    assert 0 <= bsm_price_and_greeks("call", S, K, T, r, sig, q)["delta"] <= dq
    assert -dq <= bsm_price_and_greeks("put", S, K, T, r, sig, q)["delta"] <= 0


def test_invalid_inputs_rejected_not_defaulted():
    with pytest.raises(ValueError):
        bsm_price_and_greeks("call", float("nan"), 100, 0.5, 0.06, 0.2)
    with pytest.raises(ValueError):
        bsm_price_and_greeks("straddle", 100, 100, 0.5, 0.06, 0.2)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        analyze_options_payoff(legs=LEGS_A, **{**BASE, "volatility": 0})


def test_payoff_matches_ts():
    _same(analyze_options_payoff(legs=LEGS_A, **BASE), TS["payoff_a"])
    got = analyze_options_payoff(
        legs=LEGS_B,
        **BASE,
        underlying_qty=-10,
        spot_points=41,
        scenario_iv_values=[0.2, 0.4],
        alternatives=[{"label": "x", "legs": LEGS_A}],
    )
    _same(got, TS["payoff_b"])


def test_compare_matches_ts():
    got = compare_options_strategies(
        strategies=[{"name": "A", "legs": LEGS_A}, {"name": "B", "legs": LEGS_B}],
        baseline_index=1,
        **BASE,
    )
    _same(got, TS["compare"])


def test_surface_matches_ts():
    got = compute_volatility_surface(
        observations=OBS, spot=100, strikes=[90, 95, 100, 110], expiries=[0.1, 0.3, 0.5]
    )
    _same(got, TS["surface"])


def test_diagnostics_match_ts():
    _same(
        diagnose_volatility_surface(
            observations=OBS, spot=100, risk_free_rate=0.06, dividend_yield=0.01
        ),
        TS["diag_ok"],
    )
    bad = diagnose_volatility_surface(
        observations=BAD, spot=100, risk_free_rate=0.06, dividend_yield=0
    )
    _same(bad, TS["diag_bad"])
    assert bad["total_findings"] == 2
