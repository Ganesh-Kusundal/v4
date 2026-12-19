"""The strategy brain's walk-forward evolution loop, over canned runs (no lake, no engine).

A fake run function returns a canned ``BacktestResult`` keyed by the rule set's
``(fast, slow)`` and the first day of the window it was handed; anything not in
the table is a flat run with no trades and a Sharpe of ``fast / 10``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from tradex_analytics.research_validity import deflated_sharpe
from tradex_analytics.validation_report import rehydrate_report
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleDiff, RuleSet
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.brain_ledger import BrainLedger, HoldoutAlreadyUsed
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_replay.backtest import BacktestResult
from tradex_replay.brain import (
    BrainConfig,
    Proposal,
    adopts,
    holdout,
    neighbour_proposer,
    run_brain,
    slices,
)
from tradex_replay.brain_final import final_validation
from tradex_replay.brain_worker import config_from_dict, recover_interrupted, run_job

INST = Equity.of("NSE", "AAA")
CAP = 1_000_000.0
SEED = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
CONFIG = BrainConfig(
    symbols=("AAA",), start=date(2024, 1, 1), end=date(2024, 2, 19),
    train_days=10, slice_days=10, holdout_days=10, min_round_trips=3,
)
S0, S1, S2 = (start for start, _ in slices(CONFIG))  # 01-11, 01-21, 01-31
H_START = holdout(CONFIG)[0]  # 02-10


def _bars() -> list[Candle]:
    out = []
    day = date(2023, 12, 15)
    while day <= CONFIG.end:
        for i in range(8):
            px = Price(value=Decimal(100))
            out.append(Candle(
                instrument=INST, timeframe=Timeframe.M5,
                ohlc=OHLC(open=px, high=px, low=px, close=px),
                volume=Quantity(value=Decimal(1000)),
                timestamp=datetime.combine(day, time(9, 15)) + timedelta(minutes=5 * i),
            ))
        day += timedelta(days=1)
    return out


BARS = _bars()


class Lake:
    def __init__(self) -> None:
        self.requests: list[tuple[datetime, datetime]] = []

    def __call__(self, symbols, timeframe, start, end):
        assert tuple(symbols) == CONFIG.symbols and timeframe == CONFIG.timeframe
        self.requests.append((start, end))
        return [b for b in BARS if start <= b.timestamp <= end]


class Runs:
    """``table[((fast, slow), first day)] = {"pnl", "trips", "ret", "sharpe", "dd", "pnl2x"}``."""

    def __init__(self, table=None, *, stress: bool = False) -> None:
        self.table, self.stress, self.calls = table or {}, stress, []

    def __call__(self, rule_set, bars, warmup=()):
        key = (rule_set.params["fast"], rule_set.params["slow"])
        day = bars[0].timestamp.date()
        assert all(w.timestamp < bars[0].timestamp for w in warmup)
        self.calls.append((key, day, len(warmup)))
        spec = self.table.get((key, day), {})
        pnl = spec.get("pnl2x", spec.get("pnl", 0)) if self.stress else spec.get("pnl", 0)
        trips = spec.get("trips", 0)
        fills = []
        for i in range(trips):
            for j, (side, price) in enumerate((("BUY", 100.0), ("SELL", 100.0 + pnl))):
                fills.append({
                    "time": bars[2 * i + j].timestamp, "instrument": str(INST.instrument_id),
                    "side": side, "qty": 1.0, "price": price, "rejected": False,
                })
        ret = spec.get("ret", pnl * trips / CAP)
        n = len(bars)
        return BacktestResult(
            total_return=ret, sharpe=spec.get("sharpe", key[0] / 10),
            max_drawdown=spec.get("dd", min(ret, 0.0)), num_trades=len(fills), fills=fills,
            equity_curve=[CAP * (1 + ret * i / n) for i in range(n + 1)],
        )


def _run(ledger, table=None, *, proposer=neighbour_proposer, config=CONFIG):
    runs, stress, lake = Runs(table), Runs(table, stress=True), Lake()
    run_id = run_brain(
        ledger, config, SEED, load_bars=lake, run_fn=runs, stress_run_fn=stress,
        proposer=proposer,
    )
    return run_id, runs, stress, lake


@pytest.fixture
def ledger(tmp_path):
    led = BrainLedger(tmp_path / "brain.sqlite")
    yield led
    led.close()


def _store():
    return ValidationReportStore(":memory:", rehydrate=rehydrate_report)


def test_slices_and_holdout_do_not_overlap_and_cover_the_range():
    config = BrainConfig(symbols=("A",), start=date(2022, 1, 3), end=date(2026, 12, 17))
    windows = [*slices(config), holdout(config)]
    days = [w[0] + timedelta(days=i) for w in windows for i in range((w[1] - w[0]).days + 1)]
    first = config.start + timedelta(days=config.train_days)
    assert days == [first + timedelta(days=i) for i in range((config.end - first).days + 1)]
    assert all((end - start).days + 1 == 95 for start, end in slices(config)[:-1])
    assert 95 <= (slices(config)[-1][1] - slices(config)[-1][0]).days + 1 < 190
    assert (holdout(config)[1] - holdout(config)[0]).days + 1 == 180
    assert len(slices(config)) == 13


CUR = {"net_pnl": 100.0, "max_drawdown_pct": -5.0, "round_trips": 40}
OK = {"net_pnl": 150.0, "max_drawdown_pct": -4.0, "round_trips": 30}


@pytest.mark.parametrize("case,expected", [
    ((OK, {"net_pnl": 1.0}), (True, "")),
    (({**OK, "net_pnl": 100.0}, {"net_pnl": 1.0}), (False, "net P&L")),  # a tie keeps
    (({**OK, "net_pnl": 90.0}, {"net_pnl": 1.0}), (False, "net P&L")),
    (({**OK, "max_drawdown_pct": -5.5}, {"net_pnl": 1.0}), (False, "drawdown")),
    (({**OK, "round_trips": 29}, {"net_pnl": 1.0}), (False, "round trips")),
    ((OK, {"net_pnl": 0.0}), (False, "2x costs")),
])
def test_adoption_rule(case, expected):
    candidate, at_2x = case
    ok, reason = adopts(CUR, candidate, at_2x, min_round_trips=30)
    assert ok is expected[0]
    assert expected[1] in reason


ADOPT_8 = {
    ((5, 20), S0): {"pnl": 1, "trips": 5},
    ((3, 20), S0): {"pnl": 2, "trips": 5},  # passes too, but 8 earns more
    ((8, 20), S0): {"pnl": 10, "trips": 5, "ret": 0.2},
}


def test_adopted_version_first_trades_in_the_next_slice(ledger):
    run, runs, _, _ = _run(ledger, ADOPT_8)
    assert [c["version"] for c in ledger.cycles(run)] == [1, 2, 2]
    assert all(warm for *_, warm in runs.calls)  # every slice run starts warm
    in_force: dict[date, tuple[int, int]] = {}
    for key, day, _ in runs.calls:
        in_force.setdefault(day, key)  # the version in force runs first in each cycle
    assert list(in_force.items()) == [(S0, (5, 20)), (S1, (8, 20)), (S2, (8, 20))]
    first = [p for p in ledger.proposals(run) if p["cycle_id"] == ledger.cycles(run)[0]["cycle_id"]]
    assert [(p["diff"], p["status"]) for p in first] == [
        ({"params.fast": 3}, "rejected"), ({"params.fast": 8}, "adopted"),
    ]
    assert ledger.versions(run)[1].params["fast"] == 8


def test_reported_equity_is_only_the_in_force_versions_results(ledger):
    table = {
        **ADOPT_8,
        ((5, 20), S0): {"pnl": 1, "trips": 5, "ret": 0.01},
        ((8, 20), S1): {"ret": -0.02},
        ((8, 20), S2): {"ret": 0.03},
        ((13, 20), S1): {"pnl": 1000, "trips": 2, "ret": 0.5},  # too few trips to adopt
    }
    run, _, _, _ = _run(ledger, table)
    cycles = ledger.cycles(run)
    assert cycles[-1]["equity_end"] == pytest.approx(CAP * 1.01 * 0.98 * 1.03)
    assert [c["scorecard"]["net_pnl"] for c in cycles] == [5.0, 0.0, 0.0]


def test_every_tested_candidate_is_a_trial(ledger):
    run, _, _, _ = _run(ledger, ADOPT_8)
    ran = [p for p in ledger.proposals(run) if p["status"] in ("tested", "adopted", "rejected")]
    assert len(ran) == 4  # 2 on slice 0, 2 on slice 1, slice 2 has no untried neighbour
    assert len(ledger.trial_sharpes(run)) == len(ran)


def test_a_repeated_diff_is_logged_repeated_and_not_run(ledger):
    def same_idea(context):
        return [
            Proposal("d", "h", RuleDiff({"params.fast": 8})),
            Proposal("d", "h", RuleDiff({"params.fast": 8})),
            Proposal("d", "h", RuleDiff({"params.fast": 4})),  # not in the grid
        ]

    run, runs, stress, _ = _run(ledger, proposer=same_idea, config=replace(CONFIG, max_proposals=3))
    statuses = [p["status"] for p in ledger.proposals(run)]
    assert statuses == ["rejected", "repeated", "invalid"] + ["repeated", "repeated", "invalid"] * 2
    assert [day for key, day, _ in runs.calls if key == (8, 20)] == [S0]
    assert [day for key, day, _ in stress.calls if key == (8, 20)] == [S0]
    assert len(ledger.trial_sharpes(run)) == 1
    assert "grid" in ledger.proposals(run)[2]["reason"]


def test_a_proposal_marked_invalid_is_logged_with_its_reply_and_never_run(ledger):
    def prose(context):
        return [Proposal("", "", RuleDiff({}), prompt="ask", reply="Use VWAP.", invalid="not JSON")]

    run, runs, _, _ = _run(ledger, proposer=prose)
    rows = ledger.proposals(run)
    assert {(p["status"], p["reason"], p["prompt"], p["reply"]) for p in rows} == {
        ("invalid", "not JSON", "ask", "Use VWAP.")}
    assert len(rows) == 3  # one per slice
    assert len(runs.calls) == 3  # the version in force on each slice; no candidate was run
    assert ledger.trial_sharpes(run) == []


def test_a_20_percent_stitched_drawdown_ends_the_run_out(ledger):
    table = {((5, 20), S0): {"ret": -0.12}, ((5, 20), S1): {"ret": -0.10}}
    run, runs, _, lake = _run(ledger, table)
    assert ledger.get_run(run)["state"] == "out"
    assert len(ledger.cycles(run)) == 2
    assert ledger.cycles(run)[-1]["drawdown"] == pytest.approx(1 - 0.88 * 0.90)
    assert S2 not in {day for _, day, _ in runs.calls}
    with pytest.raises(ValueError, match="out"):
        final_validation(
            ledger, run, config=CONFIG, load_bars=lake, run_fn=runs, stress_run_fn=runs,
            store=_store(),
        )
    assert ledger.get_run(run)["holdout_used"] is False


def test_final_validation_uses_all_trials_for_the_deflated_sharpe_and_only_holdout_bars(ledger):
    run, runs, stress, lake = _run(ledger, {**ADOPT_8, ((8, 20), H_START): {"sharpe": 2.5}})
    assert max(end for _, end in lake.requests) < datetime.combine(H_START, time.min)
    before = len(lake.requests)
    report = final_validation(
        ledger, run, config=CONFIG, load_bars=lake, run_fn=runs, stress_run_fn=stress,
        store=_store(),
    )
    assert lake.requests[before:] == [(
        datetime.combine(H_START - timedelta(days=CONFIG.train_days), time.min),
        datetime.combine(CONFIG.end, time.max),
    )]
    holdout_sharpe = 2.5  # the warm run over the holdout bars only (not the walk's own run)
    trials = ledger.trial_sharpes(run)
    assert len(trials) == 4
    expected = deflated_sharpe([*trials, holdout_sharpe], observed=holdout_sharpe)
    assert report.deflated_sharpe == pytest.approx(expected.value)
    assert ledger.get_run(run)["state"] == "validated"
    assert ledger.get_run(run)["holdout_used"] is True


def test_final_validation_refuses_a_second_call(ledger):
    run, runs, stress, lake = _run(ledger, ADOPT_8)
    kwargs = dict(config=CONFIG, run_fn=runs, stress_run_fn=stress, store=_store())
    final_validation(ledger, run, load_bars=lake, **kwargs)
    with pytest.raises(HoldoutAlreadyUsed):
        final_validation(ledger, run, load_bars=lake, **kwargs)

    crashed, *_ = _run(ledger, ADOPT_8)

    def broken(*args):
        raise OSError("lake unreachable")

    with pytest.raises(OSError):
        final_validation(ledger, crashed, load_bars=broken, **kwargs)
    before = len(lake.requests)
    with pytest.raises(HoldoutAlreadyUsed):  # the flag was set before the read
        final_validation(ledger, crashed, load_bars=lake, **kwargs)
    assert len(lake.requests) == before


_WALL_CLOCK = {"created_at", "finished_at", "wall_seconds"}


def _dump(ledger, run):
    return {
        "run": {k: v for k, v in ledger.get_run(run).items() if k not in _WALL_CLOCK},
        "cycles": ledger.cycles(run),
        "proposals": ledger.proposals(run),
        "versions": [v.to_dict() for v in ledger.versions(run)],
        "trials": ledger.trial_sharpes(run),
    }


def test_run_twice_with_the_same_inputs_gives_identical_ledgers(tmp_path):
    dumps = []
    for name in ("a", "b"):
        led = BrainLedger(tmp_path / f"{name}.sqlite")
        run, *_ = _run(led, ADOPT_8)
        dumps.append((run, _dump(led, run)))
        led.close()
    assert dumps[0] == dumps[1]


def test_a_refused_validation_does_not_burn_the_holdout(ledger):
    run, runs, stress, lake = _run(ledger, proposer=lambda context: [])
    with pytest.raises(ValueError, match="no candidate"):
        final_validation(ledger, run, config=CONFIG, load_bars=lake, run_fn=runs,
                         stress_run_fn=stress, store=_store())
    assert ledger.get_run(run)["holdout_used"] is False


def test_a_run_that_raises_ends_failed_with_its_error(ledger):
    def broken(rule_set, bars, warmup=()):
        raise RuntimeError("engine down")

    with pytest.raises(RuntimeError):
        run_brain(ledger, CONFIG, SEED, load_bars=Lake(), run_fn=broken, stress_run_fn=broken,
                  proposer=neighbour_proposer)
    (run,) = ledger.list_runs()
    assert run["state"] == "failed"
    assert "engine down" in run["error"]


def test_a_bad_window_leaves_no_run_row(ledger):
    short = replace(CONFIG, end=CONFIG.start + timedelta(days=15))
    with pytest.raises(ValueError):
        run_brain(ledger, short, SEED, load_bars=Lake(), run_fn=Runs(), stress_run_fn=Runs(),
                  proposer=neighbour_proposer)
    assert ledger.list_runs() == []


def test_two_runs_on_one_rule_set_keep_both_reports(ledger):
    store, wanted = _store(), []
    for _ in range(2):
        run, runs, stress, lake = _run(ledger, ADOPT_8)
        final_validation(ledger, run, config=CONFIG, load_bars=lake, run_fn=runs,
                         stress_run_fn=stress, store=store)
        wanted.append(f"{run}-holdout")
    assert sorted(r.report_id for r in store.stored_rows("sma_cross")) == sorted(wanted)


# ------------------------------------------------------------- manual mode: jobs

START = {
    "strategy_id": "sma_cross", "proposer": "neighbour", "symbols": ["AAA"],
    "start": "2024-01-01", "end": "2024-02-19", "train_days": 10, "slice_days": 10,
    "holdout_days": 10, "min_round_trips": 3,
}


def _worker(ledger, table=ADOPT_8):
    runs, stress, lake, store = Runs(table), Runs(table, stress=True), Lake(), _store()

    def work() -> list[str | None]:
        errors = []
        while (job := ledger.claim_next()) is not None:
            errors.append(run_job(
                ledger, job, load_bars=lake, runs_for=lambda config: (runs, stress),
                proposer_for={"neighbour": neighbour_proposer}.__getitem__, store=store,
            ))
        return errors

    return work


def _manual_run(ledger, table=ADOPT_8) -> str:
    work = _worker(ledger, table)
    ledger.enqueue("start_run", None, START)
    assert work() == [None]
    run = ledger.list_runs()[-1]["run_id"]
    for _ in slices(CONFIG):
        ledger.enqueue("run_slice", run, {})
        assert work() == [None]
        for p in ledger.proposals(run):
            if p["status"] == "proposed":
                ledger.enqueue("test_proposal", run, {"proposal_id": p["proposal_id"]})
        assert set(work()) <= {None}
    ledger.enqueue("final_validate", run, {})
    assert work() == [None]
    return run


#: 8 earns most at 1x but loses at 2x costs, so 3 is adopted: a step that skipped
#: the stress run would adopt 8 and the two ledgers would differ.
STRESSED = {**ADOPT_8, ((8, 20), S0): {"pnl": 10, "trips": 5, "ret": 0.2, "pnl2x": -1}}


def test_jobs_leave_the_same_ledger_as_the_automatic_run(tmp_path):
    auto = BrainLedger(tmp_path / "auto.sqlite")
    run, runs, stress, lake = _run(auto, STRESSED)
    final_validation(auto, run, config=CONFIG, load_bars=lake, run_fn=runs,
                     stress_run_fn=stress, store=_store())
    assert auto.versions(run)[1].params["fast"] == 3
    manual = BrainLedger(tmp_path / "manual.sqlite")
    assert _dump(manual, _manual_run(manual, STRESSED)) == _dump(auto, run)
    assert {j.state for j in manual.jobs(run)} == {"done"}
    auto.close()
    manual.close()


def test_a_test_proposal_job_records_a_test_and_a_trial(ledger):
    work = _worker(ledger)
    ledger.enqueue("start_run", None, START)
    work()
    run = ledger.list_runs()[0]["run_id"]
    ledger.enqueue("run_slice", run, {})
    work()
    first, second = ledger.proposals(run)
    assert (first["status"], first["trial"]) == ("proposed", None)
    ledger.enqueue("test_proposal", run, {"proposal_id": first["proposal_id"]})
    assert work() == [None]
    tested = ledger.proposals(run)[0]
    assert tested["status"] == "tested"
    assert tested["trial"]["scorecard"]["round_trips"] == 5
    assert len(ledger.trial_sharpes(run)) == 1
    ledger.discard_proposal(second["proposal_id"])
    ledger.enqueue("test_proposal", run, {"proposal_id": second["proposal_id"]})
    (error,) = work()
    assert "discarded" in error
    assert len(ledger.trial_sharpes(run)) == 1


def test_a_final_validate_job_on_a_used_holdout_finishes_with_that_error(ledger):
    run = _manual_run(ledger)
    job = ledger.enqueue("final_validate", run, {})
    (error,) = _worker(ledger)()
    assert "HoldoutAlreadyUsed" in error
    assert (ledger.get_job(job).state, ledger.get_job(job).error) == ("failed", error)
    assert ledger.get_run(run)["state"] == "validated"


def test_a_start_run_job_names_the_run_it_created(ledger):
    job = ledger.enqueue("start_run", None, START)
    _worker(ledger)()
    assert ledger.get_job(job).run_id == ledger.list_runs()[0]["run_id"]


def test_proposals_left_untested_are_discarded_when_the_next_slice_runs(ledger):
    work = _worker(ledger)
    ledger.enqueue("start_run", None, START)
    work()
    run = ledger.list_runs()[0]["run_id"]
    ledger.enqueue("run_slice", run, {})
    work()
    first, second = ledger.proposals(run)
    ledger.enqueue("test_proposal", run, {"proposal_id": first["proposal_id"]})
    ledger.enqueue("run_slice", run, {})
    assert work() == [None, None]
    left = {p["proposal_id"]: p for p in ledger.proposals(run)}[second["proposal_id"]]
    assert (left["status"], left["reason"]) == ("discarded", "not tested before the next slice")
    assert {p["status"] for p in ledger.proposals(run)
            if p["cycle_id"] == ledger.cycles(run)[-1]["cycle_id"]} == {"proposed"}



def _one_slice(ledger, table=ADOPT_8):
    work = _worker(ledger, table)
    ledger.enqueue("start_run", None, START)
    work()
    run = ledger.list_runs()[-1]["run_id"]
    ledger.enqueue("run_slice", run, {})
    assert work() == [None]
    return run, work


def test_a_failed_trial_write_leaves_no_trial_and_can_be_retried(ledger):
    run, work = _one_slice(ledger)
    pid = ledger.proposals(run)[0]["proposal_id"]
    conn = ledger._conn
    conn.execute("CREATE TRIGGER boom BEFORE UPDATE OF status ON brain_proposal "
                 "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    ledger.enqueue("test_proposal", run, {"proposal_id": pid})
    (error,) = work()
    assert "injected" in error
    assert ledger.trial_sharpes(run) == []
    assert ledger.proposals(run)[0]["status"] == "proposed"
    conn.execute("DROP TRIGGER boom")
    ledger.enqueue("test_proposal", run, {"proposal_id": pid})
    assert work() == [None]
    assert len(ledger.trial_sharpes(run)) == 1


def test_a_slice_past_the_limit_is_out_even_if_the_out_mark_was_lost(ledger):
    run, work = _one_slice(ledger, {((5, 20), S0): {"ret": -0.25}})
    ledger.set_state(run, "running")  # as if the process stopped before marking it out
    ledger.enqueue("run_slice", run, {})
    (error,) = work()
    assert "out" in error
    assert ledger.get_run(run)["state"] == "out"
    assert len(ledger.cycles(run)) == 1


def test_an_interrupted_run_slice_fails_its_run(ledger):
    run, work = _one_slice(ledger)
    job = ledger.enqueue("run_slice", run, {})
    ledger.claim_next()  # the worker died during this slice
    assert recover_interrupted(ledger) == [job]
    assert ledger.get_job(job).error == "interrupted: worker restarted"
    assert ledger.get_run(run)["state"] == "failed"


def test_a_decision_that_cannot_adopt_writes_no_status(ledger):
    run, work = _one_slice(ledger)
    for p in ledger.proposals(run):
        ledger.enqueue("test_proposal", run, {"proposal_id": p["proposal_id"]})
    work()
    ledger._conn.execute("UPDATE brain_proposal SET rule_hash = 'x' WHERE proposal_id = ?",
                         (ledger.proposals(run)[1]["proposal_id"],))  # the winner, tampered
    ledger._conn.commit()
    ledger.enqueue("run_slice", run, {})
    (error,) = work()
    assert "no longer rebuilds" in error
    assert {p["status"] for p in ledger.proposals(run)} == {"tested"}
    assert len(ledger.versions(run)) == 1


def test_a_symbols_string_is_refused_at_run_time_too(ledger):
    with pytest.raises(ValueError, match="symbols"):
        config_from_dict({"symbols": "RELIANCE", "start": "2024-01-01", "end": "2024-02-19"})


def test_a_run_without_a_stored_proposer_is_not_resumed(ledger):
    from dataclasses import asdict

    run = ledger.create_run(asdict(CONFIG), SEED)  # a run made before jobs existed
    ledger.enqueue("run_slice", run, {})
    (error,) = _worker(ledger)()
    assert "stores no proposer" in error
    assert ledger.cycles(run) == []


def test_final_validate_discards_what_the_last_slice_left_untested(ledger):
    work = _worker(ledger)
    ledger.enqueue("start_run", None, {**START, "end": "2024-01-30"})  # one slice, S0
    work()
    run = ledger.list_runs()[0]["run_id"]
    ledger.enqueue("run_slice", run, {})
    work()
    tested, left = ledger.proposals(run)
    ledger.enqueue("test_proposal", run, {"proposal_id": tested["proposal_id"]})
    ledger.enqueue("final_validate", run, {})
    assert work() == [None, None]
    status = {p["proposal_id"]: (p["status"], p["reason"]) for p in ledger.proposals(run)}
    assert status[left["proposal_id"]] == ("discarded", "not tested before the final validation")
    assert status[tested["proposal_id"]][0] == "adopted"


def test_final_validation_refuses_a_run_whose_last_slice_broke_the_limit(ledger):
    table = {((5, 20), S2): {"ret": -0.25}}
    run, runs, stress, lake = _run(ledger, table)
    assert ledger.get_run(run)["state"] == "out"
    ledger.set_state(run, "running")  # killed after the last slice, before marking it out
    with pytest.raises(ValueError, match="out"):
        final_validation(ledger, run, config=CONFIG, load_bars=lake, run_fn=runs,
                         stress_run_fn=stress, store=_store())
    assert ledger.get_run(run)["state"] == "out"
    assert ledger.get_run(run)["holdout_used"] is False


def _lake_until(last: date):
    lake = Lake()
    return lambda *a: [b for b in lake(*a) if b.timestamp.date() < last]


@pytest.mark.parametrize("last", [date(2023, 1, 1), S1])  # nothing at all; gone from S1
def test_a_slice_with_no_bars_fails_the_run_before_recording_it(ledger, last):
    with pytest.raises(ValueError, match="no bars for AAA"):
        run_brain(ledger, CONFIG, SEED, load_bars=_lake_until(last), run_fn=Runs(),
                  stress_run_fn=Runs(stress=True), proposer=neighbour_proposer)
    (run,) = ledger.list_runs()
    assert run["state"] == "failed" and "no bars for AAA" in run["error"]
    assert len(ledger.cycles(run["run_id"])) == (0 if last < S0 else 1)
    assert not run["holdout_used"]


def test_a_run_slice_job_with_no_bars_fails_the_run(ledger):
    runs, store, empty = Runs(), _store(), _lake_until(date(2023, 1, 1))

    def work():
        return run_job(ledger, ledger.claim_next(), load_bars=empty,
                       runs_for=lambda config: (runs, runs),
                       proposer_for={"neighbour": neighbour_proposer}.__getitem__, store=store)

    ledger.enqueue("start_run", None, START)
    assert work() is None
    run = ledger.list_runs()[0]["run_id"]
    job = ledger.enqueue("run_slice", run, {})
    assert "no bars for AAA" in work()
    assert "no bars for AAA" in ledger.get_job(job).error
    assert ledger.get_run(run)["state"] == "failed"
    assert ledger.cycles(run) == [] and runs.calls == []


def test_config_from_dict_preserves_none_square_off_and_defaults_legacy():
    from tradex_domain.constants import DEFAULT_SQUARE_OFF

    legacy = {
        "symbols": ["RELIANCE"], "timeframe": "5m",
        "start": "2024-01-01", "end": "2026-01-01",
    }
    assert config_from_dict(legacy).square_off == DEFAULT_SQUARE_OFF
    swing = {**legacy, "timeframe": "1d", "square_off": None}
    assert config_from_dict(swing).square_off is None


def test_run_slice_accepts_selector_menu_fields_and_rejects_bogus_selector_key(ledger):
    from tradex_domain.selector import SelectorSpec
    from tradex_replay.brain import run_slice, start_run

    sel_seed = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 5, "slow": 20},
        selector=SelectorSpec(scan_time="09:45", top_k=5),
    )
    run_id = start_run(ledger, CONFIG, sel_seed, proposer="sel_proposer")

    def sel_proposer(_context):
        return [
            Proposal("d1", "h1", RuleDiff({"selector.top_k": 3})),
            Proposal("d2", "h2", RuleDiff({"selector.bogus": 3})),
        ]

    runs, lake = Runs(), Lake()
    run_slice(ledger, run_id, config=CONFIG, load_bars=lake, run_fn=runs, proposer=sel_proposer)
    props = ledger.proposals(run_id)
    assert len(props) == 2
    assert props[0]["diff"] == {"selector.top_k": 3}
    assert props[0]["status"] == "proposed"
    assert props[1]["diff"] == {"selector.bogus": 3}
    assert props[1]["status"] == "invalid"
    assert "selector.bogus" in props[1]["reason"]
