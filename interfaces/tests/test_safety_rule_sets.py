"""A rule set's promotion status on the safety surface is read from the brain store."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from tradex_analytics.validation_report import TradeValidationReport, rehydrate_report
from tradex_application.rule_set_files import brain_store_path
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_interfaces.safety import build_safety_report

IDENTITY = "ruleset:tcs-trend-v1@0123456789ab"


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def _report(strategy_id: str, oos_sharpe: float = 2.5) -> TradeValidationReport:
    return TradeValidationReport(
        report_id=f"rep-{strategy_id}", strategy_id=strategy_id, parameter_set_hash="h1",
        oos_sharpe=oos_sharpe, oos_round_trips=140, oos_fills=190, oos_span_days=120.0,
        expectancy=25.0, profit_factor=1.9, max_drawdown_pct=-8.0, deflated_sharpe=1.2,
        param_stability_share_of_grid=0.7, net_pnl_at_2x_costs=500.0, bar_frequency="1d",
    )


def _session(*ids: str, store=None):
    runtimes = [
        SimpleNamespace(artifact=SimpleNamespace(strategy_id=i, version="1"), lifecycle="running")
        for i in ids
    ]
    return SimpleNamespace(
        strategy_registry=lambda: SimpleNamespace(list_all=lambda: runtimes),
        validation_report_store=store,
    )


def _rows(session):
    return {r.strategy_id: r for r in build_safety_report(session).strategies}


def _save_in_brain_store(strategy_id: str, oos_sharpe: float = 2.5) -> None:
    path = brain_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    store = ValidationReportStore(path, rehydrate=rehydrate_report)
    store.save(_report(strategy_id, oos_sharpe))
    store.close()


def test_ruleset_id_reads_the_brain_store():
    _save_in_brain_store(IDENTITY)
    row = _rows(_session(IDENTITY))[IDENTITY]
    assert row.promotion_status == "promotable"
    assert row.report_id == f"rep-{IDENTITY}"


def test_ruleset_id_without_a_brain_store_is_not_evaluated_and_creates_nothing(runtime):
    row = _rows(_session(IDENTITY))[IDENTITY]
    assert row.promotion_status == "not_evaluated"
    assert row.report_id is None
    assert not (runtime / "brain").exists()


def test_ruleset_id_with_no_report_for_it_is_not_evaluated():
    _save_in_brain_store("ruleset:other@ffffffffffff")
    assert _rows(_session(IDENTITY))[IDENTITY].promotion_status == "not_evaluated"


def test_other_ids_still_read_the_session_store():
    _save_in_brain_store("sma_cross")  # the brain store must not answer for a plain id
    session_store = ValidationReportStore(":memory:", rehydrate=rehydrate_report)
    session_store.save(_report("rsi"))
    rows = _rows(_session("sma_cross", "rsi", store=session_store))
    assert rows["rsi"].promotion_status == "promotable"
    assert rows["sma_cross"].promotion_status == "not_evaluated"


def test_a_stored_failing_report_is_not_promotable():
    _save_in_brain_store(IDENTITY, oos_sharpe=0.1)
    row = _rows(_session(IDENTITY))[IDENTITY]
    assert row.promotion_status == "not_promotable"
    assert row.promotion_failures


def test_an_unreadable_brain_store_reads_not_evaluated_and_the_report_survives():
    path = brain_store_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is not a sqlite database" * 100)
    report = build_safety_report(_session(IDENTITY, "sma_cross"))
    rows = {r.strategy_id: r for r in report.strategies}
    assert rows[IDENTITY].promotion_status == "not_evaluated"
    assert set(rows) == {IDENTITY, "sma_cross"}
    assert report.to_wire()["reconciliation"]["refusing_severities"]


def test_a_id_that_only_starts_with_ruleset_reads_the_session_store():
    odd = "ruleset:not-a-minted-identity"
    _save_in_brain_store(odd)  # must not be consulted
    session_store = ValidationReportStore(":memory:", rehydrate=rehydrate_report)
    assert _rows(_session(odd, store=session_store))[odd].promotion_status == "not_evaluated"
    session_store.save(_report(odd))
    assert _rows(_session(odd, store=session_store))[odd].promotion_status == "promotable"


def test_the_brain_store_is_opened_once_per_report(monkeypatch):
    import tradex_interfaces.safety as safety

    other = "ruleset:other-set-v1@ffffffffffff"
    _save_in_brain_store(IDENTITY)
    opens = []
    real = safety.open_reports_read_only
    monkeypatch.setattr(safety, "open_reports_read_only",
                        lambda *a: opens.append(a) or real(*a))
    rows = _rows(_session(IDENTITY, other, "sma_cross"))
    assert len(opens) == 1
    assert rows[IDENTITY].promotion_status == "promotable"
    assert rows[other].promotion_status == "not_evaluated"
    opens.clear()
    _rows(_session("sma_cross"))
    assert opens == []


@pytest.mark.parametrize("error", [TypeError("float() argument: NoneType"), KeyError("oos_sharpe")])
def test_a_brain_report_row_that_cannot_be_rehydrated_reads_not_evaluated(monkeypatch, error):
    """A NULL metric (or a missing column) in one row must not sink the whole safety report."""
    _save_in_brain_store(IDENTITY)

    def broken(self, strategy_id):
        raise error

    monkeypatch.setattr(ValidationReportStore, "promotion_status", broken)
    rows = _rows(_session(IDENTITY, "sma_cross"))
    assert rows[IDENTITY].promotion_status == "not_evaluated"
    assert set(rows) == {IDENTITY, "sma_cross"}


def test_newer_swing_report_does_not_leak_into_intraday_safety_rows():
    intraday_brain = TradeValidationReport(
        report_id="rep-intraday-brain",
        strategy_id=IDENTITY,
        parameter_set_hash="h-intra",
        oos_sharpe=2.5,
        oos_round_trips=140,
        oos_fills=190,
        oos_span_days=120.0,
        expectancy=25.0,
        profit_factor=1.9,
        max_drawdown_pct=-8.0,
        deflated_sharpe=1.2,
        param_stability_share_of_grid=0.7,
        net_pnl_at_2x_costs=500.0,
        bar_frequency="5m",
        profile="intraday",
    )
    failing_swing_brain = TradeValidationReport(
        report_id="rep-swing-brain-fail",
        strategy_id=IDENTITY,
        parameter_set_hash="h-swing",
        oos_sharpe=0.1,
        oos_round_trips=5,
        oos_fills=10,
        oos_span_days=30.0,
        expectancy=1.0,
        profit_factor=0.9,
        max_drawdown_pct=-20.0,
        deflated_sharpe=-0.5,
        param_stability_share_of_grid=0.1,
        net_pnl_at_2x_costs=-100.0,
        bar_frequency="1d",
        profile="swing",
    )
    path = brain_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    brain_store = ValidationReportStore(path, rehydrate=rehydrate_report)
    brain_store.save(intraday_brain)
    brain_store.save(failing_swing_brain)
    brain_store.close()

    session_store = ValidationReportStore(":memory:", rehydrate=rehydrate_report)
    failing_swing_session = TradeValidationReport(
        report_id="rep-swing-session-fail",
        strategy_id="sma_cross",
        parameter_set_hash="h-swing-sess",
        oos_sharpe=0.1,
        oos_round_trips=5,
        oos_fills=10,
        oos_span_days=30.0,
        expectancy=1.0,
        profit_factor=0.9,
        max_drawdown_pct=-20.0,
        deflated_sharpe=-0.5,
        param_stability_share_of_grid=0.1,
        net_pnl_at_2x_costs=-100.0,
        bar_frequency="1d",
        profile="swing",
    )
    session_store.save(failing_swing_session)
    try:
        rows = _rows(_session(IDENTITY, "sma_cross", store=session_store))
        assert rows[IDENTITY].promotion_status == "promotable"
        assert rows[IDENTITY].report_id == "rep-intraday-brain"
        assert rows[IDENTITY].promotion_failures == ()

        assert rows["sma_cross"].promotion_status == "not_evaluated"
        assert rows["sma_cross"].report_id is None
        assert rows["sma_cross"].promotion_failures == ()
    finally:
        session_store.close()
