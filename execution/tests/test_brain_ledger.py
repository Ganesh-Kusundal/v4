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


def _cycle(ledger: BrainLedger, run: str, index: int = 0) -> str:
    return ledger.record_cycle(
        run, index, (date(2024, 1, 1), date(2024, 1, 2)), 1, CARD, {},
        equity_end=1.0, equity_peak=1.0, drawdown=0.0,
    )


def test_two_workers_never_claim_the_same_job(tmp_path):
    import threading

    db = tmp_path / "brain.sqlite"
    first, second = BrainLedger(db), BrainLedger(db)
    run = first.create_run({}, SEED)
    queued = [first.enqueue("run_slice", run, {}) for _ in range(60)]
    claimed: list[list[str]] = [[], []]

    def work(ledger: BrainLedger, out: list[str]) -> None:
        while (job := ledger.claim_next()) is not None:
            out.append(job.job_id)

    threads = [threading.Thread(target=work, args=(led, out))
               for led, out in zip((first, second), claimed, strict=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed[0] + claimed[1]) == sorted(queued)
    assert {j.state for j in first.jobs(run)} == {"running"}
    first.close()
    second.close()


def test_sequence_numbers_are_read_inside_the_write(tmp_path):
    import threading

    db = tmp_path / "brain.sqlite"
    first, second = BrainLedger(db), BrainLedger(db)
    cycle = _cycle(first, first.create_run({}, SEED))
    errors: list[Exception] = []

    def write(ledger: BrainLedger) -> None:
        try:
            for _ in range(100):
                _proposal(ledger, cycle, "proposed")
                ledger.create_run({}, SEED)
        except Exception as exc:  # noqa: BLE001 - the assertion below reports it
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(led,)) for led in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(first.list_runs()) == 201
    first.close()
    second.close()


START = {"strategy_id": "sma_cross", "symbols": ["AAA"], "start": "2024-01-01",
         "end": "2026-12-17"}


def test_jobs_take_known_kinds_and_inputs_and_finish_with_their_error(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    run = ledger.create_run({}, SEED)
    with pytest.raises(ValueError, match="kind"):
        ledger.enqueue("promote", run, {})
    with pytest.raises(ValueError, match="payload"):
        ledger.enqueue("run_slice", run, {"net_pnl": 1.0})
    with pytest.raises(ValueError, match="run_id"):
        ledger.enqueue("run_slice", None, {})
    start = ledger.enqueue("start_run", None, START)
    test = ledger.enqueue("test_proposal", run, {"proposal_id": "p"})
    assert ledger.get_job(start).state == "pending"
    assert ledger.claim_next().job_id == start
    ledger.finish(start, error=None)
    assert ledger.claim_next().job_id == test
    ledger.finish(test, error="lake unreachable")
    failed = ledger.get_job(test)
    assert (failed.state, failed.error) == ("failed", "lake unreachable")
    assert ledger.get_job(start).state == "done"
    assert [j.job_id for j in ledger.jobs(run)] == [test]
    assert ledger.claim_next() is None
    ledger.close()


def test_the_first_job_table_is_recreated(tmp_path):
    import sqlite3

    db = tmp_path / "brain.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE brain_run (run_id TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE, "
        "state TEXT NOT NULL, config TEXT NOT NULL, rule_set TEXT NOT NULL, "
        "holdout_used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, "
        "started REAL NOT NULL, finished_at TEXT, wall_seconds REAL);"
        "CREATE TABLE brain_job (job_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT "
        "NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL);"
    )
    conn.close()
    ledger = BrainLedger(db)
    job = ledger.enqueue("start_run", None, START)
    assert ledger.get_job(job).run_id is None
    run = ledger.create_run({}, SEED)
    ledger.set_state(run, "failed", error="boom")
    assert (ledger.get_run(run)["state"], ledger.get_run(run)["error"]) == ("failed", "boom")
    ledger.close()


def test_only_a_proposed_proposal_can_be_discarded(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    cycle = _cycle(ledger, ledger.create_run({}, SEED))
    proposed = _proposal(ledger, cycle, "proposed")
    tested = _proposal(ledger, cycle, "tested")
    ledger.discard_proposal(proposed)
    assert ledger.proposals(ledger.list_runs()[0]["run_id"])[0]["status"] == "discarded"
    with pytest.raises(ValueError, match="tested"):
        ledger.discard_proposal(tested)
    with pytest.raises(KeyError):
        ledger.discard_proposal("nope")
    ledger.close()


def test_a_start_run_payload_is_checked_at_enqueue(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    with pytest.raises(ValueError, match="sharpe"):
        ledger.enqueue("start_run", None, {"strategy_id": "sma_cross", "sharpe": 9})
    with pytest.raises(ValueError, match="strategy_id"):
        ledger.enqueue("start_run", None, {"symbols": ["AAA"]})
    with pytest.raises(ValueError, match="symbols"):  # needed: there is no default
        ledger.enqueue("start_run", None, {k: v for k, v in START.items() if k != "symbols"})
    assert ledger.claim_next() is None
    ledger.close()


def test_a_restarting_worker_fails_the_jobs_left_running(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    stuck = ledger.enqueue("start_run", None, START)
    queued = ledger.enqueue("start_run", None, START)
    assert ledger.claim_next().job_id == stuck  # never finished
    assert ledger.fail_running("interrupted: worker restarted") == [stuck]
    job = ledger.get_job(stuck)
    assert (job.state, job.error) == ("failed", "interrupted: worker restarted")
    assert ledger.claim_next().job_id == queued
    ledger.finish(queued, error=None, run_id="run7-abc")
    assert ledger.get_job(queued).run_id == "run7-abc"
    ledger.close()


@pytest.mark.parametrize("symbols", ["RELIANCE", [], ["RELIANCE", ""]])
def test_start_run_symbols_must_be_a_list_of_names(tmp_path, symbols):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    with pytest.raises(ValueError, match="symbols"):
        ledger.enqueue("start_run", None, {**START, "symbols": symbols})
    ledger.close()


def test_a_trial_is_recorded_only_with_its_move_to_tested(tmp_path):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    run = ledger.create_run({}, SEED)
    cycle = _cycle(ledger, run)
    done = _proposal(ledger, cycle, "rejected")
    with pytest.raises(ValueError, match="not proposed"):
        ledger.record_tested(done, CARD, 1.0, stress_scorecard=CARD)
    assert ledger.trial_sharpes(run) == []
    ledger.close()


@pytest.mark.parametrize("change", [
    {"symbols": 5},
    {"symbols": {"RELIANCE": 1}},
    {"strategy_id": ""},
    {"strategy_id": 7},
    {"train_days": "365"},
    {"slice_days": "95"},
    {"holdout_days": 0},
    {"start": "2024-13-01"},
    {"end": 20241231},
    {"capital": 5},  # the rails are the owner's, never a job's
    {"max_drawdown": 0.99},
])
def test_start_run_inputs_of_the_wrong_type_are_a_value_error(tmp_path, change):
    ledger = BrainLedger(tmp_path / "brain.sqlite")
    with pytest.raises(ValueError, match=next(iter(change))):
        ledger.enqueue("start_run", None, {**START, **change})
    assert ledger.claim_next() is None
    ledger.close()
