"""The trading-status rows read only intraday validation reports."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from tradex_analytics.validation_report import TradeValidationReport, rehydrate_report
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_interfaces.safety import build_safety_report

_PASSING = TradeValidationReport(
    report_id="rep-rsi", strategy_id="rsi", parameter_set_hash="h1",
    oos_sharpe=2.5, oos_round_trips=140, oos_fills=190, oos_span_days=120.0,
    expectancy=25.0, profit_factor=1.9, max_drawdown_pct=-8.0, deflated_sharpe=1.2,
    param_stability_share_of_grid=0.7, net_pnl_at_2x_costs=500.0, bar_frequency="1d",
)


def test_a_swing_report_does_not_answer_for_an_intraday_safety_row(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    store = ValidationReportStore(":memory:", rehydrate=rehydrate_report)
    store.save(_PASSING)
    store.save(replace(_PASSING, report_id="rep-swing", strategy_id="sma_cross", profile="swing"))
    runtimes = [
        SimpleNamespace(artifact=SimpleNamespace(strategy_id=i, version="1"), lifecycle="running")
        for i in ("rsi", "sma_cross")
    ]
    session = SimpleNamespace(
        strategy_registry=lambda: SimpleNamespace(list_all=lambda: runtimes),
        validation_report_store=store,
    )
    try:
        rows = {r.strategy_id: r for r in build_safety_report(session).strategies}
    finally:
        store.close()
    assert rows["rsi"].promotion_status == "promotable"
    assert rows["sma_cross"].promotion_status == "not_evaluated"
    assert rows["sma_cross"].report_id is None
