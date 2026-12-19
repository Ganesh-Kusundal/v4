"""Tests for the diagnostic-guided full-menu neighbour_proposer."""

from __future__ import annotations

from decimal import Decimal

from tradex_domain.rule_set import MENU, STRATEGY_PARAM_GRIDS, RuleDiff, RuleSet, apply_diff
from tradex_domain.selector import SelectorSpec
from tradex_replay.brain import ProposalContext, _menu, neighbour_proposer


def _diag(*rows: dict, net_pnl: float = -100.0) -> dict:
    return {
        "rows": list(rows),
        "scorecard": {
            "net_pnl": net_pnl,
            "max_drawdown_pct": -5.0,
            "win_rate": 0.4,
            "expectancy": -10.0,
            "profit_factor": 0.8,
            "round_trips": 10,
            "fees": 20.0,
        },
        "skipped_by_reason": {},
    }


def _tried_for_params(rule_set: RuleSet) -> list[dict]:
    tried = [{"rule_hash": rule_set.rule_hash}]
    for name, grid in sorted(STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()):
        at = grid.index(rule_set.params[name])
        for step in (at - 1, at + 1):
            if 0 <= step < len(grid):
                rs = apply_diff(rule_set, RuleDiff({f"params.{name}": grid[step]}))
                tried.append({"rule_hash": rs.rule_hash})
    return tried


def test_neighbour_proposer_explores_menu_switches_after_params_exhausted():
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    menu = _menu("sma_cross")
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=50.0),
        tried=_tried_for_params(seed),
        menu=menu,
        max_proposals=2,
    )
    proposals = neighbour_proposer(ctx)
    assert len(proposals) == ctx.max_proposals
    assert all(next(iter(p.diff.changes)).split(".")[0] in ctx.menu for p in proposals)
    assert all("risk_fraction" not in p.diff.changes for p in proposals)


def test_neighbour_proposer_prioritizes_diagnostic_targeted_switches():
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    menu = _menu("sma_cross")
    diag = _diag(
        {"dimension": "vwap", "bucket": "below", "n": 5, "wins": 1, "net_pnl": -200.0},
        {"dimension": "gap", "bucket": "large", "n": 4, "wins": 0, "net_pnl": -500.0},
        {"dimension": "vix_regime", "bucket": "high", "n": 6, "wins": 1, "net_pnl": -400.0},
        {"dimension": "vol", "bucket": "low", "n": 5, "wins": 1, "net_pnl": -100.0},
        {"dimension": "exit_reason", "bucket": "square_off", "n": 3, "wins": 0, "net_pnl": -50.0},
    )
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=diag,
        tried=[{"rule_hash": seed.rule_hash}],
        menu=menu,
        max_proposals=2,
    )
    proposals = neighbour_proposer(ctx)
    assert len(proposals) == 2
    assert proposals[0].diff.changes == {"gap_max_pct": Decimal("2.0")}
    assert proposals[1].diff.changes == {"vix_max": Decimal("18")}


def test_neighbour_proposer_explores_selector_menu_when_active():
    seed = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 5, "slow": 20},
        selector=SelectorSpec(),
    )
    full_menu = _menu("sma_cross", has_selector=True)
    selector_only_menu = {k: v for k, v in full_menu.items() if k.startswith("selector.")}
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=10.0),
        tried=[{"rule_hash": seed.rule_hash}],
        menu=selector_only_menu,
        max_proposals=3,
    )
    proposals = neighbour_proposer(ctx)
    assert len(proposals) == 3
    assert all(next(iter(p.diff.changes)).startswith("selector.") for p in proposals)
    for p in proposals:
        applied = apply_diff(seed, p.diff)
        assert applied.rule_hash != seed.rule_hash


def test_neighbour_proposer_respects_risk_fraction_only_when_in_menu():
    seed = RuleSet(
        strategy_id="bracket_breakout",
        params={"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
    )
    menu = {"risk_fraction": MENU["risk_fraction"]}
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=10.0),
        tried=[{"rule_hash": seed.rule_hash}],
        menu=menu,
        max_proposals=2,
    )
    proposals = neighbour_proposer(ctx)
    assert len(proposals) == 2
    assert all("risk_fraction" in p.diff.changes for p in proposals)

    # Even if a caller passes risk_fraction in menu for a strategy not in SIZES_BY_RISK, skip it
    sma = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    ctx_sma = ProposalContext(
        rule_set=sma,
        diagnostics=_diag(net_pnl=10.0),
        tried=[{"rule_hash": sma.rule_hash}],
        menu={"risk_fraction": MENU["risk_fraction"]},
        max_proposals=2,
    )
    assert list(neighbour_proposer(ctx_sma)) == []


def test_neighbour_proposer_returns_empty_when_max_proposals_non_positive():
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=10.0),
        tried=[{"rule_hash": seed.rule_hash}],
        menu=_menu("sma_cross"),
        max_proposals=0,
    )
    assert list(neighbour_proposer(ctx)) == []


def test_neighbour_proposer_is_deterministic_and_skips_tried_hashes():
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    menu = _menu("sma_cross")
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=50.0),
        tried=[{"rule_hash": seed.rule_hash}],
        menu=menu,
        max_proposals=2,
    )
    first = neighbour_proposer(ctx)
    second = neighbour_proposer(ctx)
    assert [p.diff.changes for p in first] == [p.diff.changes for p in second]

    tried_first = apply_diff(seed, first[0].diff).rule_hash
    ctx_next = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(net_pnl=50.0),
        tried=[{"rule_hash": seed.rule_hash}, {"rule_hash": tried_first}],
        menu=menu,
        max_proposals=2,
    )
    after = neighbour_proposer(ctx_next)
    assert after[0].diff.changes == first[1].diff.changes


def test_neighbour_proposer_skips_redundant_entry_window_under_selector_scan_time():
    from tradex_domain.selector import SelectorSpec

    seed = RuleSet(
        strategy_id="bracket_breakout",
        params={"lookback": 20, "stop_atr": 1.5, "reward": 2.0},
        selector=SelectorSpec(scan_time="09:45"),
    )
    rows = (
        {"dimension": "time", "bucket": "open", "n": 20, "wins": 5, "net_pnl": -20000.0},
        {"dimension": "time", "bucket": "close", "n": 15, "wins": 4, "net_pnl": -10000.0},
    )
    ctx = ProposalContext(
        rule_set=seed,
        diagnostics=_diag(*rows, net_pnl=-30000.0),
        tried=[{"rule_hash": seed.rule_hash}],
        menu=_menu("bracket_breakout", has_selector=True),
        max_proposals=2,
    )
    proposed_diffs = [p.diff.changes for p in neighbour_proposer(ctx)]
    assert {"entry_window": ("09:45", "14:45")} not in proposed_diffs
    assert {"entry_window": ("09:20", "14:00")} in proposed_diffs
