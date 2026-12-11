"""Non-finite market data and candidate defaults fail closed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tradex_application.desk import Candidate, evaluate_gates

FX = json.loads((Path(__file__).parent / "data/desk_ts_parity.json").read_text())


@pytest.mark.parametrize(
    "case", [pytest.param(c, id=c["label"]) for c in FX["gates"] if c["label"].startswith("nf-")]
)
def test_non_finite_input_fails_closed_with_reason(case: dict, fx) -> None:
    r = evaluate_gates(*fx.build(case["input"]))  # must not raise
    assert r.auto_rejected and r.auto_reject_reasons and not r.all_passed
    if case["label"].startswith("nf-atr"):  # same text the TS prints
        assert list(r.auto_reject_reasons) == case["output"]["summary"]["autoRejectReasons"]


def test_planned_quantity_is_required() -> None:
    with pytest.raises(TypeError):
        Candidate(symbol="X", planned_entry=1, planned_stop_loss=1)  # type: ignore[call-arg]
