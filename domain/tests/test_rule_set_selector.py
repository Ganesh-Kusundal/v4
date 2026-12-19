from __future__ import annotations

import json
from decimal import Decimal

import pytest

from tradex_domain.rule_set import (
    SELECTOR_MENU,
    RuleDiff,
    RuleSet,
    RuleSetError,
    apply_diff,
    diff_between,
)
from tradex_domain.selector import SelectorSpec

_PRE_CHANGE_HASH = "3d62f26e5fd2f6a9a953f9ea2039bc48de2a8ae46a0dab8d8805ed3415ca9491"


def test_rule_set_hash_is_unchanged_when_selector_is_none():
    assert RuleSet("sma_cross", {"fast": 5, "slow": 20}).rule_hash == _PRE_CHANGE_HASH
    assert RuleSet("sma_cross", {"fast": 5, "slow": 20}, selector=None).rule_hash == _PRE_CHANGE_HASH
    assert "selector" not in RuleSet("sma_cross", {"fast": 5, "slow": 20}).to_dict()


def test_rule_set_with_selector_round_trips_and_hashes_selector():
    rs = RuleSet(
        "bracket_breakout",
        {"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
        selector=SelectorSpec(),
    )
    payload = rs.to_dict()
    assert isinstance(payload["selector"], dict)
    assert RuleSet.from_dict(json.loads(json.dumps(payload))) == rs

    plain = RuleSet("bracket_breakout", {"lookback": 20, "stop_atr": 1.5, "reward": 2.0})
    assert rs.rule_hash != plain.rule_hash

    rs_k3 = RuleSet(
        "bracket_breakout",
        {"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
        selector=SelectorSpec(top_k=3),
    )
    assert rs_k3.rule_hash != rs.rule_hash


def test_selector_menu_has_expected_fields():
    assert set(SELECTOR_MENU) == {
        "selector.scan_time",
        "selector.rank_by",
        "selector.top_k",
        "selector.rel_vol_min",
        "selector.gap_max_pct",
        "selector.close_pos_min",
    }


def test_apply_diff_updates_selector_fields_and_rejects_when_selector_is_none():
    base = RuleSet(
        "bracket_breakout",
        {"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
        selector=SelectorSpec(),
    )
    nxt = apply_diff(base, RuleDiff({"selector.top_k": 3, "selector.rel_vol_min": 2.0}))
    assert nxt.version == 2
    assert nxt.selector is not None
    assert nxt.selector.top_k == 3 and nxt.selector.rel_vol_min == Decimal("2.0")

    nxt2 = apply_diff(
        nxt,
        RuleDiff({"selector.scan_time": "10:00", "selector.rank_by": "orb_strength"}),
    )
    assert nxt2.selector is not None
    assert nxt2.selector.scan_time == "10:00"
    assert nxt2.selector.rank_by == "orb_strength"

    nxt3 = apply_diff(
        nxt2,
        RuleDiff({"selector.gap_max_pct": "3.5", "selector.close_pos_min": "0.6"}),
    )
    assert nxt3.selector is not None
    assert nxt3.selector.gap_max_pct == Decimal("3.5")
    assert nxt3.selector.close_pos_min == Decimal("0.6")

    nxt4 = apply_diff(nxt3, RuleDiff({"selector.rel_vol_min": None}))
    assert nxt4.selector is not None
    assert nxt4.selector.rel_vol_min is None

    no_sel = RuleSet("bracket_breakout", {"lookback": 20, "stop_atr": 1.5, "reward": 2.0})
    with pytest.raises(RuleSetError):
        apply_diff(no_sel, RuleDiff({"selector.top_k": 3}))

    with pytest.raises(RuleSetError):
        apply_diff(base, RuleDiff({"selector.unknown": 1}))

    with pytest.raises(RuleSetError, match="diff"):
        apply_diff(base, RuleDiff({"selector.top_k": 5}))


def test_diff_between_includes_selector_fields():
    base = RuleSet(
        "bracket_breakout",
        {"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
        selector=SelectorSpec(),
    )
    diff = RuleDiff({"selector.top_k": 3, "selector.rel_vol_min": Decimal("2")})
    nxt = apply_diff(base, diff)
    assert diff_between(base, nxt) == diff
    assert apply_diff(base, diff_between(base, nxt)) == nxt

    no_sel = RuleSet("bracket_breakout", {"lookback": 20, "stop_atr": 1.5, "reward": 2.0})
    with pytest.raises(RuleSetError):
        diff_between(base, no_sel)
