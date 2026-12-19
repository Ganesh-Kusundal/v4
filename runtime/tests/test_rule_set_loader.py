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


def test_live_selector_provider_does_not_freeze_before_all_scan_bars_arrive(monkeypatch):
    from datetime import date, datetime, time, timedelta
    from tradex_domain.market import OHLC, Candle, Price, Quantity
    from tradex_domain.selector import SelectorSpec
    from tradex_domain.timezones import IST_ZONE
    from tradex_market_data.intraday_selector import PriorDayStats
    from tradex_runtime.rule_set_loader import _LiveSelectorProvider

    day = date(2026, 3, 27)
    spec = SelectorSpec(scan_time="09:45", rank_by="rel_vol", top_k=5, min_price=Decimal("50"),
                        above_sma_days=None, rel_vol_min=Decimal("1.0"))
    provider = _LiveSelectorProvider(spec, ("AAA", "ZZZ"))

    baselines = {
        "AAA": PriorDayStats(Decimal("100"), None, Decimal("1000"), 14),
        "ZZZ": PriorDayStats(Decimal("100"), None, Decimal("1000"), 14),
    }
    monkeypatch.setattr(
        "tradex_runtime.rule_set_loader.load_prior_day_stats",
        lambda *_a, **_k: baselines,
    )

    def _bar(sym: str, hh: int, mm: int, px: str = "105", vol: int = 2000, d: date = day) -> Candle:
        p = Price(Decimal(px))
        return Candle(
            instrument=Equity.of("NSE", sym),
            timeframe=Timeframe.M1,
            ohlc=OHLC(open=p, high=p, low=p, close=p),
            volume=Quantity(Decimal(vol)),
            timestamp=datetime.combine(d, time(hh, mm), tzinfo=IST_ZONE),
            closed=True,
        )

    # AAA delivers 09:45 and 09:46 before ZZZ's 09:45 bar arrives
    provider.ingest(_bar("AAA", 9, 15, vol=1000))
    provider.ingest(_bar("AAA", 9, 45, vol=1500))
    provider.ingest(_bar("AAA", 9, 46, vol=9999))  # post-scan bar must not be retained

    wl_partial = provider.watchlist(day)
    assert wl_partial == frozenset({"NSE:AAA"})
    assert day not in provider._watchlists  # not frozen while ZZZ hasn't delivered 09:45
    assert all(
        b.timestamp.astimezone(IST_ZONE).time() <= time(9, 45)
        for b in provider._bars_by_day[day]
    )

    # Now ZZZ delivers its 09:45 bar (higher rel_vol)
    provider.ingest(_bar("ZZZ", 9, 15, vol=2000))
    provider.ingest(_bar("ZZZ", 9, 45, vol=4000))

    wl_complete = provider.watchlist(day)
    assert wl_complete == frozenset({"NSE:AAA", "NSE:ZZZ"})
    assert day in provider._watchlists

    # New day prunes previous day's _bars_by_day
    next_day = day + timedelta(days=1)
    provider.ingest(_bar("AAA", 9, 15, d=next_day))
    assert day not in provider._bars_by_day
    assert next_day in provider._bars_by_day


def test_universe_selector_rule_set_loads_tape_subset_and_refuses_empty_tape():
    from tradex_domain.selector import SelectorSpec

    file = RuleSetFile(
        name="univ-sel",
        rule_set=RuleSet(
            strategy_id="sma_cross",
            params={"fast": 3, "slow": 20},
            selector=SelectorSpec(top_k=5),
        ),
        symbols=(),
        timeframe="5m",
        universe="nifty500",
    )
    save_rule_set_file(file)

    (strategy,) = _load(["univ-sel"])
    assert strategy.strategy_id == file.identity
    assert {str(i) for i in strategy.instruments} == {"NSE:RELIANCE", "NSE:TCS"}

    with pytest.raises(RuleSetRefusal, match="TRADEX_FEED_INSTRUMENTS"):
        load_rule_set_strategies(
            ["univ-sel"],
            feed_instruments=(Equity.of("NSE", "NOTINUNIVERSE"),),
            session_risk_fraction=RISK,
            live=False,
        )
