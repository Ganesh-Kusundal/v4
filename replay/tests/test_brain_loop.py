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
    final_validation,
    holdout,
    neighbour_proposer,
    run_brain,
    slices,
)
from tradex_replay.validation import rehydrate_report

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
    run, runs, stress, lake = _run(ledger, ADOPT_8)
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
    holdout_sharpe = 8 / 10  # the version in force is fast=8; flat runs score fast / 10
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
