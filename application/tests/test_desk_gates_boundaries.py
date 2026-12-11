"""Every gate threshold, just inside and just outside, vs the TS run; plus extra sizing cases."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tradex_application.desk import Candidate, evaluate_gates, plan_position

FX = json.loads((Path(__file__).parent / "data/desk_ts_parity.json").read_text())
# TS passes these silently (NaN compares false); fail-closed is pinned in test_desk_nonfinite.py.
_NF_DIVERGES = {"nf-bid-nan", "nf-ask-inf", "nf-volume-nan", "nf-daychange-nan", "nf-price-nan"}


@pytest.mark.parametrize(
    "case",
    [pytest.param(c, id=c["label"]) for c in FX["gates"] if c["label"] not in _NF_DIVERGES],
)
def test_gates_match_ts(case: dict, fx) -> None:
    r = evaluate_gates(*fx.build(case["input"]))
    o, s = case["output"], case["output"]["summary"]
    assert list(r.auto_reject_reasons) == s["autoRejectReasons"]
    assert list(r.warnings) == s["warnings"]
    assert (r.passed_count, r.auto_rejected, r.all_passed) == (
        s["passedCount"],
        s["autoRejected"],
        s["allPassed"],
    )
    assert [
        r.liquidity_passed,
        r.volatility_passed,
        r.restrictions_passed,
        r.catalyst_passed,
        r.technical_passed,
    ] == o["passed"]
    assert fx.same(r.spread, o["spread"]) and fx.same(r.atr_pct_of_price, o["atrPctOfPrice"])


@pytest.mark.parametrize("case", [pytest.param(c, id=c["label"]) for c in FX["sizing"]])
def test_plan_position_extra_cases(case: dict, fx) -> None:
    i, opt = case["input"], case["input"]["options"]
    plan = plan_position(
        Candidate(
            symbol="X",
            planned_entry=fx.n(i["plannedEntry"]),
            planned_stop_loss=fx.n(i["plannedStopLoss"]),
            planned_target=fx.n(opt.get("plannedTarget")),
            side=opt.get("side", "LONG"),
            product_mode=opt.get("productMode", "MIS"),
            tick_size=opt.get("tickSize", 0.05),
            total_capital=fx.n(i["totalCapital"]),
            max_risk_pct=i["maxRiskPct"],
            planned_quantity=0,
        ),
        fx.LIMITS,
    )
    for k, v in fx.plan_fields(plan).items():
        assert v == pytest.approx(case["output"][k], abs=1e-9), k
