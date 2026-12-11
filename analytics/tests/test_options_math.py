"""Options maths parity with the TypeScript source (optionsMath.ts) and property tests.

Regenerate ``data/options_ts_parity.json`` with ``data/capture_options_ts_parity.mjs`` (node, runs
the original TypeScript; command in its header). Expected values never come from the Python port.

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
    _jsnum,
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
    dividend_yield=0.0,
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
        bsm_price_and_greeks("call", float("nan"), 100, 0.5, 0.06, 0.2, 0.0)
    with pytest.raises(ValueError):
        bsm_price_and_greeks("straddle", 100, 100, 0.5, 0.06, 0.2, 0.0)  # type: ignore[arg-type]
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


# --- cases captured from the TypeScript for edge behaviour (T/sigma floors, q, ties, caps) ---


@pytest.mark.parametrize("case", TS["bsm"], ids=lambda c: "-".join(map(str, c["args"])))
def test_bsm_edge_cases_match_ts(case):
    _same(bsm_price_and_greeks(*case["args"]), case["out"])


@pytest.mark.parametrize("name", TS["payoff_cases"])
def test_payoff_cases_match_ts(name):
    c = TS["payoff_cases"][name]
    _same(analyze_options_payoff(**c["input"], dividend_yield=0.0), c["output"])


@pytest.mark.parametrize("name", TS["surface_cases"])
def test_surface_cases_match_ts(name):
    c = TS["surface_cases"][name]
    _same(compute_volatility_surface(**c["input"]), c["output"])


@pytest.mark.parametrize("name", TS["diag_cases"])
def test_diag_cases_match_ts(name):
    c = TS["diag_cases"][name]
    got = diagnose_volatility_surface(**c["input"])
    _same(got, c["output"])
    if name == "cap_over_50":
        assert got["total_findings"] > 50 and len(got["findings"]) == 50


def test_empty_legs_is_underlying_only_analysis():
    got = analyze_options_payoff(legs=[], **BASE, underlying_qty=-5)
    assert got["summary"]["loss_unbounded"] is True


def test_rounding_helpers_match_js():
    for x, n, expected in TS["rounding"]["toFixed"]:
        assert _jsnum.to_fixed_str(x, n) == expected
        assert _jsnum.r(x, n) == float(expected)
    for x, expected in TS["rounding"]["round"]:
        assert _jsnum.js_round(x) == expected


def test_dividend_yield_is_not_defaulted():
    with pytest.raises(TypeError):
        bsm_price_and_greeks("call", 100, 100, 0.5, 0.06, 0.2)  # type: ignore[call-arg]
    base = {k: v for k, v in BASE.items() if k != "dividend_yield"}
    with pytest.raises(TypeError):
        analyze_options_payoff(legs=LEGS_A, **base)  # type: ignore[call-arg]
