"""classify_macro_sentiment / compute_no_trade_day_verdict vs the TS run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tradex_application.desk.gates import classify_macro_sentiment, compute_no_trade_day_verdict

FX = json.loads((Path(__file__).parent / "data/desk_ts_parity.json").read_text())


@pytest.mark.parametrize("case", FX["macro"])
def test_classify_macro_sentiment_matches_ts(case: dict) -> None:
    i = case["input"]
    assert (
        classify_macro_sentiment(
            i["usMarketsChangePct"], i["giftNiftyBias"], i["crudeOilTrend"], i["dollarIndexTrend"]
        )
        == case["output"]
    )


@pytest.mark.parametrize("case", [pytest.param(c, id=c["label"]) for c in FX["verdicts"]])
def test_no_trade_day_verdict_matches_ts(case: dict, fx) -> None:
    got = compute_no_trade_day_verdict(
        [fx.build(c) for c in case["candidates"]], manual_no_trade_override=case["manual"]
    )
    assert got is case["output"]
