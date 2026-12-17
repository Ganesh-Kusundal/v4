"""The strategy brain's ledger: runs, cycles, proposals, trials and versions in SQLite."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from tradex_domain.rule_set import RuleSet
from tradex_execution.brain_ledger import BrainLedger, HoldoutAlreadyUsed

SEED = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
CARD = {"net_pnl": 120.5, "max_drawdown_pct": -2.0, "round_trips": 31}


def _proposal(ledger: BrainLedger, cycle_id: str, status: str, **kw) -> str:
    return ledger.record_proposal(
        cycle_id, source="neighbour", prompt="", reply="", diagnosis="d", hypothesis="h",
        diff=kw.pop("diff", {"params.fast": 8}), status=status, reason=kw.pop("reason", ""), **kw,
    )


def test_ledger_survives_reopen_and_orders_cycles(tmp_path):
    db = tmp_path / "brain.sqlite"
    ledger = BrainLedger(db)
    run = ledger.create_run({"symbols": ("AAA",), "start": date(2024, 1, 1)}, SEED)
    late = ledger.record_cycle(
        run, 1, (date(2024, 4, 5), date(2024, 7, 8)), 2, CARD, {"scorecard": CARD},
        equity_end=1.1, equity_peak=1.2, drawdown=0.05,
    )
    early = ledger.record_cycle(
        run, 0, (date(2024, 1, 1), date(2024, 4, 4)), 1, CARD, {"scorecard": CARD},
        equity_end=1.0, equity_peak=1.0, drawdown=0.0,
    )
    tested = _proposal(ledger, early, "tested", rule_hash="h8")
    ledger.record_test(tested, CARD, 1.25, stress_scorecard={**CARD, "net_pnl": 60.0})
    _proposal(ledger, early, "invalid", diff={"params.fast": 4}, reason="not in the grid")
    candidate = replace(SEED, params={"fast": 8, "slow": 20}, version=2)
    ledger.adopt(run, candidate, tested)
    ledger.set_proposal_status(tested, "adopted", "passes")
    ledger.close()

    reopened = BrainLedger(db)
    assert [c["index"] for c in reopened.cycles(run)] == [0, 1]
    assert [c["cycle_id"] for c in reopened.cycles(run)] == [early, late]
    assert reopened.cycles(run)[0]["window"] == (date(2024, 1, 1), date(2024, 4, 4))
    assert reopened.cycles(run)[1]["scorecard"] == CARD
    assert [v.version for v in reopened.versions(run)] == [1, 2]
    assert reopened.versions(run)[1].rule_hash == candidate.rule_hash
    assert [p["status"] for p in reopened.proposals(run)] == ["adopted", "invalid"]
    assert reopened.proposals(run)[0]["trial"]["sharpe"] == 1.25
    assert reopened.trial_sharpes(run) == [1.25]  # the invalid proposal is not a trial
    assert [t["status"] for t in reopened.tried(run)] == ["seed", "adopted"]
    assert reopened.get_run(run)["state"] == "running"
    assert [r["run_id"] for r in reopened.list_runs()] == [run]
    reopened.close()


def test_mark_holdout_used_twice_raises_even_after_reopen(tmp_path):
    db = tmp_path / "brain.sqlite"
    ledger = BrainLedger(db)
    run = ledger.create_run({"symbols": ("AAA",)}, SEED)
    ledger.mark_holdout_used(run)
    ledger.close()
    reopened = BrainLedger(db)
    assert reopened.get_run(run)["holdout_used"] is True
    with pytest.raises(HoldoutAlreadyUsed):
        reopened.mark_holdout_used(run)
    reopened.close()


def test_adopt_refuses_a_version_that_does_not_follow_the_one_in_force(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    run = ledger.create_run({}, SEED)
    with pytest.raises(ValueError, match="version"):
        ledger.adopt(run, replace(SEED, version=3), None)
    ledger.close()


def test_states_and_statuses_are_checked(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    run = ledger.create_run({}, SEED)
    with pytest.raises(ValueError):
        ledger.set_state(run, "promoted")
    ledger.set_state(run, "finished")
    assert ledger.get_run(run)["wall_seconds"] is not None
    cycle = ledger.record_cycle(
        run, 0, (date(2024, 1, 1), date(2024, 1, 2)), 1, CARD, {},
        equity_end=1.0, equity_peak=1.0, drawdown=0.0,
    )
    with pytest.raises(ValueError):
        _proposal(ledger, cycle, "maybe")
    ledger.close()
