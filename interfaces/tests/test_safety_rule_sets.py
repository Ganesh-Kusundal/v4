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


def _report(strategy_id: str) -> TradeValidationReport:
    return TradeValidationReport(
        report_id=f"rep-{strategy_id}", strategy_id=strategy_id, parameter_set_hash="h1",
        oos_sharpe=2.5, oos_round_trips=140, oos_fills=190, oos_span_days=120.0,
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


def _save_in_brain_store(strategy_id: str) -> None:
    path = brain_store_path()
    path.parent.mkdir(parents=True)
    store = ValidationReportStore(path, rehydrate=rehydrate_report)
    store.save(_report(strategy_id))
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
