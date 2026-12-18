"""The loader turns rule-set files into strategies, or refuses naming the file."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from tradex_analytics.validation_report import TradeValidationReport
from tradex_application.rule_set_files import (
    RuleSetFile,
    brain_store_path,
    rule_sets_dir,
    save_rule_set_file,
)
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_runtime.bar_rollup import BarRollup
from tradex_runtime.rule_set_loader import RuleSetRefusal, load_rule_set_strategies

TAPE = (Equity.of("NSE", "RELIANCE"), Equity.of("NSE", "TCS"))
RISK = Decimal("0.01")
_PASSING = {
    "report_id": "r1", "parameter_set_hash": "0f1e2d3c4b5a6978", "oos_sharpe": 1.8,
    "oos_round_trips": 140, "oos_fills": 260, "oos_span_days": 210.0, "expectancy": 12.5,
    "profit_factor": 1.6, "max_drawdown_pct": -8.25, "deflated_sharpe": 0.42,
    "param_stability_share_of_grid": 0.71, "net_pnl_at_2x_costs": 180000.0,
    "bar_frequency": "5m",
}


@pytest.fixture(autouse=True)
def tmp_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def _save(name="orb-one", symbols=("RELIANCE",), timeframe="5m", **rules) -> RuleSetFile:
    file = RuleSetFile(
        name=name,
        rule_set=RuleSet(strategy_id="sma_cross", params={"fast": 3, "slow": 20}, **rules),
        symbols=tuple(symbols),
        timeframe=timeframe,
    )
    save_rule_set_file(file)
    return file


def _load(names, *, live=False, risk=RISK):
    return load_rule_set_strategies(
        names, feed_instruments=TAPE, session_risk_fraction=risk, live=live
    )


def _pass_report(identity: str) -> None:
    from tradex_analytics.validation_report import rehydrate_report

    path = brain_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    store = ValidationReportStore(path, rehydrate=rehydrate_report)
    store.save(TradeValidationReport(**{**_PASSING, "strategy_id": identity}))
    store.close()


def test_one_rule_set_builds_one_strategy_with_the_identity_id():
    file = _save()
    (strategy,) = _load(["orb-one"])
    assert strategy.strategy_id == file.identity
    assert strategy.strategy_id.startswith("ruleset:orb-one@")
    assert [str(i) for i in strategy.instruments] == ["NSE:RELIANCE"]


@pytest.mark.parametrize(
    ("timeframe", "expected"),
    [("5m", Timeframe.M5), ("15m", Timeframe.M15), ("1m", Timeframe.M1)],
)
def test_every_rule_set_is_wrapped_in_a_rollup_of_its_own_timeframe(timeframe, expected):
    _save(timeframe=timeframe)
    (strategy,) = _load(["orb-one"])
    assert isinstance(strategy, BarRollup)
    assert strategy._timeframe == expected


def test_missing_or_invalid_file_refuses_naming_it():
    with pytest.raises(ValueError, match="nope-set"):
        _load(["nope-set"])
    _save()
    path = rule_sets_dir() / "orb-one.json"
    data = json.loads(path.read_text())
    data["timeframe"] = "7m"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="orb-one"):
        _load(["orb-one"])


def test_symbol_outside_the_feed_refuses_and_names_TRADEX_FEED_INSTRUMENTS():
    _save(symbols=("INFY",))
    with pytest.raises(ValueError, match=r"orb-one.*INFY.*TRADEX_FEED_INSTRUMENTS"):
        _load(["orb-one"])


def _load_tape(tape):
    return load_rule_set_strategies(
        ["orb-one"], feed_instruments=tape, session_risk_fraction=RISK, live=False
    )


def test_a_symbol_on_the_tape_twice_trades_the_nse_instrument():
    _save()
    for tape in ((Equity.of("NSE", "RELIANCE"), Equity.of("BSE", "RELIANCE")),
                 (Equity.of("BSE", "RELIANCE"), Equity.of("NSE", "RELIANCE"))):
        (strategy,) = _load_tape(tape)
        assert [str(i) for i in strategy.instruments] == ["NSE:RELIANCE"]


def test_a_symbol_only_on_another_exchange_refuses():
    _save()
    # names the NSE id: the operator can see RELIANCE on the tape, on BSE
    with pytest.raises(RuleSetRefusal, match=r"orb-one.*NSE:RELIANCE.*TRADEX_FEED_INSTRUMENTS"):
        _load_tape((Equity.of("BSE", "RELIANCE"),))


def test_two_rule_sets_sharing_a_symbol_refuse():
    _save("set-one", ("RELIANCE", "TCS"))
    _save("set-two", ("TCS",))
    with pytest.raises(ValueError, match=r"set-two.*set-one.*TCS"):
        _load(["set-one", "set-two"])


def test_two_rule_sets_on_different_symbols_load():
    _save("set-one", ("RELIANCE",))
    _save("set-two", ("TCS",))
    assert len(_load(["set-one", "set-two"])) == 2


def test_risk_fraction_mismatch_refuses_naming_both_values():
    _save(risk_fraction=Decimal("0.02"))
    with pytest.raises(ValueError, match=r"orb-one.*0\.02.*0\.01"):
        _load(["orb-one"])


def test_session_without_a_risk_fraction_refuses():
    _save()
    with pytest.raises(ValueError, match="risk_fraction.*None"):
        _load(["orb-one"], risk=None)


def test_live_without_a_passing_report_refuses():
    _save()
    with pytest.raises(ValueError, match="passing validation report.*orb-one"):
        _load(["orb-one"], live=True)
    assert not brain_store_path().exists()  # boot must not create the store


def test_live_with_a_passing_report_loads():
    file = _save()
    _pass_report(file.identity)
    (strategy,) = _load(["orb-one"], live=True)
    assert strategy.strategy_id == file.identity


def test_live_refuses_a_file_edited_after_validation():
    file = _save()
    _pass_report(file.identity)
    path = rule_sets_dir() / "orb-one.json"
    data = json.loads(path.read_text())
    data["rule_set"]["entry_window"] = ["10:00", "14:00"]  # edited by hand
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="passing validation report"):
        _load(["orb-one"], live=True)


def test_live_refusal_leaves_a_ledger_only_brain_store_untouched():
    from tradex_execution.brain_ledger import BrainLedger

    file = _save()
    path = brain_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    BrainLedger(path).close()  # the run ledger exists; no report table yet
    before = path.read_bytes()
    with pytest.raises(ValueError, match="passing validation report.*orb-one"):
        _load(["orb-one"], live=True)
    assert path.read_bytes() == before
    assert not path.with_name(path.name + "-wal").exists()
    assert not path.with_name(path.name + "-shm").exists()
    assert file.identity  # (the file is valid; only the report is missing)


@pytest.mark.parametrize("error", [TypeError("NULL"), KeyError("oos_sharpe"), OSError("gone")])
def test_live_with_an_unreadable_brain_store_refuses_cleanly(monkeypatch, error):
    def unreadable(*_a, **_k):
        raise error

    _save()
    monkeypatch.setattr("tradex_execution.read_only.open_reports_read_only", unreadable)
    with pytest.raises(RuleSetRefusal, match="passing validation report.*orb-one.*unreadable"):
        _load(["orb-one"], live=True)
