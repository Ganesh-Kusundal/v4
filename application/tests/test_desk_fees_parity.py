"""fees.json parity and the recorded short-mis disagreement."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tradex_application.desk import Candidate, plan_position
from tradex_application.desk.sizing import round_trip_fees

_FEES = Path(__file__).resolve().parents[2] / "tests/golden/fixtures/ts_parity/fees.json"


def test_price_round_trip_parity_and_short_mis_disagreement(fx) -> None:
    """fees.json records priceRoundTrip 54.37 vs calculateNseIntradayCharges 53.87 for
    short-mis-500. Python has one fee model, ``tradex_execution.fees``; it equals the
    ``priceRoundTrip`` surface (the one Node's sizing and estimatedCharges use since W1C),
    so it gives 54.37 and not 53.87. Both numbers come from the captured fixture; none is
    invented here. ``fee_schedule`` stays 'unverified'."""
    fn = json.loads(_FEES.read_text())["functions"]
    for case in fn["priceRoundTrip"]:
        i = case["input"]
        got = round_trip_fees(i["side"], i["entry"], i["exit"], i["quantity"], i["product"])
        assert got == pytest.approx(case["output"]["total"], abs=1e-9), case["label"]
    short = next(c for c in fn["calculateNseIntradayCharges"] if c["label"] == "short-mis-500")
    i = short["input"]
    assert short["output"]["totalCharges"] == 53.87
    assert round_trip_fees(i["side"], i["entry"], i["exit"], i["quantity"], i["product"]) == 54.37
    plan = plan_position(
        Candidate(
            symbol="X",
            planned_entry=500,
            planned_stop_loss=510,
            planned_target=480,
            side="SHORT",
            total_capital=100000,
            max_risk_pct=1,
            planned_quantity=0,
        ),
        fx.LIMITS,
    )
    assert plan.fee_schedule == "unverified"
