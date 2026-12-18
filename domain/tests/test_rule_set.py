from dataclasses import replace
from decimal import Decimal

import pytest

from tradex_domain.rule_set import (
    MENU,
    RuleDiff,
    RuleSet,
    RuleSetError,
    apply_diff,
    diff_between,
)


def _rs(**kw) -> RuleSet:
    return RuleSet("sma_cross", {"fast": 5, "slow": 20}, **kw)


def test_default_rule_set_round_trips_and_hash_ignores_version():
    rs = _rs()
    assert RuleSet.from_dict(rs.to_dict()) == rs
    assert replace(rs, version=9).rule_hash == rs.rule_hash
    assert _rs(side="long").rule_hash != rs.rule_hash


def test_round_trip_through_json_text_with_every_switch_set():
    import json

    rs = _rs(
        side="short",
        regime_filter="supertrend",
        vwap_side="with",
        entry_window=("09:30", "14:00"),
        gap_max_pct=Decimal("2.5"),
        min_rel_volume=Decimal("1.2"),
        loss_cooldown_bars=4,
        time_exit_bars=30,
        risk_fraction=Decimal("0.005"),
        version=3,
    )
    assert RuleSet.from_dict(json.loads(json.dumps(rs.to_dict()))) == rs


def test_apply_diff_bumps_version_and_changes_only_named_fields():
    rs = _rs()
    out = apply_diff(rs, RuleDiff({"vwap_side": "with", "params.fast": 8}))
    assert out.version == 2
    assert out.params["fast"] == 8 and out.params["slow"] == 20
    assert out.vwap_side == "with"
    assert replace(out, vwap_side="off", params=rs.params, version=1) == rs


def test_apply_diff_coerces_json_strings_and_turns_a_switch_off():
    rs = _rs(gap_max_pct=Decimal("2"))
    out = apply_diff(rs, RuleDiff({"risk_fraction": "0.015", "gap_max_pct": None}))
    assert out.risk_fraction == Decimal("0.015") and out.gap_max_pct is None
    assert apply_diff(rs, RuleDiff({"params.fast": "8"})).params["fast"] == 8
    assert apply_diff(rs, RuleDiff({"loss_cooldown_bars": 3.0})).loss_cooldown_bars == 3


@pytest.mark.parametrize(
    "changes, field",
    [
        ({"capital": 5}, "capital"),
        ({"vwap_side": "sometimes"}, "vwap_side"),
        ({"risk_fraction": "0.5"}, "risk_fraction"),
        ({"risk_fraction": "0.001"}, "risk_fraction"),
        ({"gap_max_pct": "0.1"}, "gap_max_pct"),
        ({"min_rel_volume": "3.5"}, "min_rel_volume"),
        ({"loss_cooldown_bars": 31}, "loss_cooldown_bars"),
        ({"loss_cooldown_bars": 1.5}, "loss_cooldown_bars"),
        ({"time_exit_bars": -1}, "time_exit_bars"),
        ({"risk_fraction": True}, "risk_fraction"),
        ({"risk_fraction": "NaN"}, "risk_fraction"),
        ({"risk_fraction": "Infinity"}, "risk_fraction"),
        ({"risk_fraction": None}, "risk_fraction"),
        ({"strategy_id": "macd_cross"}, "strategy_id"),
        ({"params": {"fast": 8}}, "params"),
        ({"params.fast": 7}, "params.fast"),
        ({"params.period": 7}, "params.period"),
        ({"entry_window": ["09:00", "14:00"]}, "entry_window"),
        ({"entry_window": ["10:00", "15:30"]}, "entry_window"),
        ({"entry_window": ["12:00", "12:00"]}, "entry_window"),
        ({"entry_window": ["9:30", "14:00"]}, "entry_window"),
        ({"entry_window": ["09:30\n", "14:00"]}, "entry_window"),  # $ matches before a newline
        ({"side": "long", "vwap_side": "with", "time_exit_bars": 5}, "diff"),
        ({}, "diff"),
        ({"side": "both"}, "diff"),  # equal to the current value: changes nothing
        ({"side": "both", "params.fast": 5}, "diff"),
    ],
)
def test_apply_diff_rejects(changes, field):
    with pytest.raises(RuleSetError, match=field):
        apply_diff(_rs(), RuleDiff(changes))


def test_fixed_atr_period_is_allowed_in_params_but_not_by_a_diff():
    rs = RuleSet(
        "bracket_breakout", {"lookback": 20, "atr_period": 14, "stop_atr": 1.5, "reward": 2.0}
    )
    assert rs.params["atr_period"] == 14
    with pytest.raises(RuleSetError, match="atr_period"):
        apply_diff(rs, RuleDiff({"params.atr_period": 21}))
    with pytest.raises(RuleSetError, match="atr_period"):
        RuleSet("bracket_breakout", {"atr_period": 21})


def test_max_fields_is_adjustable():
    changes = {"side": "long", "vwap_side": "with", "time_exit_bars": 5}
    assert apply_diff(_rs(), RuleDiff(changes), max_fields=3).time_exit_bars == 5


def test_construction_validates():
    with pytest.raises(RuleSetError, match="strategy_id"):
        RuleSet("macd_cross", {})
    with pytest.raises(RuleSetError, match="params.fast"):
        RuleSet("sma_cross", {"fast": 4})
    with pytest.raises(RuleSetError, match="side"):
        _rs(side="up")
    with pytest.raises(RuleSetError, match="unknown"):
        RuleSet.from_dict({**_rs().to_dict(), "capital": 1})


def test_menu_covers_every_rule_set_field_but_version():
    assert set(MENU) == {f for f in _rs().to_dict()} - {"version"}


def test_diff_between_is_the_inverse_of_apply_diff():
    rs = _rs()
    diff = RuleDiff({"vwap_side": "with", "params.slow": 50})
    out = apply_diff(rs, diff)
    assert diff_between(rs, out) == diff
    assert apply_diff(rs, diff_between(rs, out)) == out
    assert diff_between(rs, rs).changes == {}
