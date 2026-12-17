"""``validate_rules``: the gate as a function, over injected synthetic bars."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import tradex_agent.brain_validate as brain_validate
from tradex_agent.brain_cli import main
from tradex_agent.brain_runs import full_params
from tradex_agent.brain_validate import NoVerdict, validate_rules
from tradex_analytics.validation_report import parameter_set_hash, rehydrate_report
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.validation_report_store import ValidationReportStore

_DAYS = [date(2026, 9, 21) + timedelta(days=d) for d in range(5)]  # Mon..Fri
_FROZEN = {"fast": 5, "slow": 30}


def _bars(days=_DAYS) -> list[Candle]:
    inst = Equity.of("NSE", "ZZWAVE")
    out = []
    for n, day in enumerate(days):
        for i in range(75):  # 5-minute bars, 09:15..15:25
            px = Price(value=Decimal(str(round(1000 + 20 * math.sin((n * 75 + i) / 8.0), 2))))
            out.append(Candle(
                instrument=inst, timeframe=Timeframe.M5,
                ohlc=OHLC(open=px, high=px, low=px, close=px), volume=Quantity(value=Decimal(1000)),
                timestamp=datetime.combine(day, datetime.min.time())
                + timedelta(hours=9, minutes=15 + 5 * i),
            ))
    return out


def _call(db, base, bars, **kw):
    return validate_rules(
        base, ["ZZWAVE"], "5m", _DAYS[0], _DAYS[-1], report_strategy_id="sma_cross", db=db,
        train_days=3, test_days=2, frozen=kw.pop("frozen", False), bars=bars, **kw,
    )


def test_frozen_run_scores_the_files_params(tmp_path, monkeypatch):
    seen = []
    real = brain_validate.make_run_fn

    def spy_make(**kw):
        run = real(**kw)

        def spy(rule_set, bars, warmup=()):
            seen.append((rule_set.params, rule_set.side, bars[0].timestamp.date()))
            return run(rule_set, bars, warmup)

        return spy

    monkeypatch.setattr(brain_validate, "make_run_fn", spy_make)
    base = RuleSet(strategy_id="sma_cross", params=dict(_FROZEN), side="long")
    report = _call(tmp_path / "r.sqlite", base, _bars(), frozen=True)
    tests = [s for s in seen if s[2] > _DAYS[0]]  # the fold, not the span search
    assert tests and all(p == _FROZEN and side == "long" for p, side, _ in tests)
    assert report.parameter_set_hash == parameter_set_hash(full_params("sma_cross", _FROZEN))


def test_unfrozen_matches_the_cli(tmp_path, monkeypatch, capsys):
    bars = _bars()
    monkeypatch.setattr(brain_validate, "load_bars", lambda *_: bars)
    main(["validate", "--strategy", "sma_cross", "--symbols", "ZZWAVE", "--timeframe", "5m",
          "--from", "2026-09-21", "--to", "2026-09-25", "--train-days", "3", "--test-days", "2",
          "--db", str(tmp_path / "cli.sqlite")])
    capsys.readouterr()
    store = ValidationReportStore(tmp_path / "cli.sqlite", rehydrate=rehydrate_report)
    try:
        cli = store.latest("sma_cross")
    finally:
        store.close()
    fn = _call(tmp_path / "fn.sqlite", RuleSet(strategy_id="sma_cross", params={}), bars)
    assert (fn.passed, fn.parameter_set_hash) == (cli.passed, cli.parameter_set_hash)
    assert [c.value_of(fn) for c in fn.criteria] == [c.value_of(cli) for c in cli.criteria]


def test_report_is_stored_under_the_given_id(tmp_path):
    db = tmp_path / "r.sqlite"
    base = RuleSet(strategy_id="sma_cross", params=dict(_FROZEN))
    report = validate_rules(
        base, ["ZZWAVE"], "5m", _DAYS[0], _DAYS[-1], report_strategy_id="session-7", db=db,
        train_days=3, test_days=2, frozen=True, bars=_bars(),
    )
    store = ValidationReportStore(db, rehydrate=rehydrate_report)
    try:
        assert store.latest("session-7").report_id == report.report_id
        assert store.latest("sma_cross") is None
    finally:
        store.close()


def test_too_few_days_raises_no_verdict(tmp_path):
    with pytest.raises(NoVerdict, match="trading days of bars"):
        _call(tmp_path / "r.sqlite", RuleSet(strategy_id="sma_cross", params={}), _bars(_DAYS[:4]))
    with pytest.raises(NoVerdict, match="no lake bars"):
        _call(tmp_path / "r.sqlite", RuleSet(strategy_id="sma_cross", params={}), [])
