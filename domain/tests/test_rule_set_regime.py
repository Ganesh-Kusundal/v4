from __future__ import annotations

import json
from decimal import Decimal

import pytest

from tradex_domain.rule_set import RuleDiff, RuleSet, RuleSetError, apply_diff, diff_between

_PRE_CHANGE_HASH = "3d62f26e5fd2f6a9a953f9ea2039bc48de2a8ae46a0dab8d8805ed3415ca9491"


def test_rule_set_hash_unchanged_when_regime_switches_off():
    rs = RuleSet("sma_cross", {"fast": 5, "slow": 20})
    assert rs.rule_hash == _PRE_CHANGE_HASH
    assert rs.to_dict()["vix_max"] is None
    assert rs.to_dict()["index_trend_filter"] == "off"
    assert rs.to_dict()["min_breadth_pct"] is None


def test_rule_set_regime_switches_round_trip_and_affect_hash():
    rs = RuleSet(
        "sma_cross",
        {"fast": 5, "slow": 20},
        vix_max=Decimal("18"),
        index_trend_filter="with",
        min_breadth_pct=Decimal("45"),
    )
    payload = rs.to_dict()
    assert payload["vix_max"] == "18"
    assert payload["index_trend_filter"] == "with"
    assert payload["min_breadth_pct"] == "45"
    assert RuleSet.from_dict(json.loads(json.dumps(payload))) == rs
    assert rs.rule_hash != _PRE_CHANGE_HASH


def test_rule_set_regime_bounds_and_diffs():
    with pytest.raises(RuleSetError):
        RuleSet("sma_cross", {}, vix_max=Decimal("9"))
    with pytest.raises(RuleSetError):
        RuleSet("sma_cross", {}, vix_max=Decimal("41"))
    with pytest.raises(RuleSetError):
        RuleSet("sma_cross", {}, index_trend_filter="invalid")
    with pytest.raises(RuleSetError):
        RuleSet("sma_cross", {}, min_breadth_pct=Decimal("9"))
    with pytest.raises(RuleSetError):
        RuleSet("sma_cross", {}, min_breadth_pct=Decimal("91"))

    base = RuleSet("sma_cross", {"fast": 5, "slow": 20})
    nxt = apply_diff(base, RuleDiff({"vix_max": 18, "index_trend_filter": "with"}))
    assert nxt.vix_max == Decimal("18")
    assert nxt.index_trend_filter == "with"
    assert diff_between(base, nxt).changes == {
        "vix_max": Decimal("18"),
        "index_trend_filter": "with",
    }
