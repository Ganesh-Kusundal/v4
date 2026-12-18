"""``boot()`` trades the rule-set files a session names, and only those.

Driven the way production is: a real paper session, real 1-minute candles on the
session bus (tz-aware UTC, as the live aggregator publishes them), a real
simulated fill. Nothing here constructs the strategy engine or the roll-up.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from tradex_application.rule_set_files import RuleSetFile, save_rule_set_file
from tradex_domain import OHLC, Candle, Price, Quantity, Quote, Timeframe
from tradex_domain.enums import OrderStatus
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.timezones import IST_ZONE
from tradex_runtime.rule_set_loader import RuleSetRefusal
from tradex_runtime.startup import boot

from trading.tests.risk_support import app_config, permissive_risk

RELIANCE = Equity.of("NSE", "RELIANCE")
TCS = Equity.of("NSE", "TCS")
_CASH = Decimal("10000000000")
_CEILING = Decimal("20000000")


@pytest.fixture(autouse=True)
def tmp_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def _save(name="orb-one", symbols=("RELIANCE",), timeframe="1m", **rules) -> RuleSetFile:
    file = RuleSetFile(
        name=name,
        rule_set=RuleSet(strategy_id="sma_cross", params={"fast": 3, "slow": 20}, **rules),
        symbols=tuple(symbols),
        timeframe=timeframe,
    )
    save_rule_set_file(file)
    return file


def _cfg(*names, tape=(RELIANCE,), **execution):
    cfg = app_config(
        mode="paper",
        feed_instruments=tape,
        risk=permissive_risk(
            cash_provider=lambda: _CASH, max_order_value=_CEILING, max_position_value=_CEILING
        ),
    )
    return replace(cfg, execution=replace(cfg.execution, rule_sets=names, **execution))


def _bar(instrument, minute: int, close: float, prev: float, *, utc=True, day=(2026, 12, 16)):
    wall = datetime(*day, 9, 15, tzinfo=IST_ZONE) + timedelta(minutes=minute)
    o, c = Decimal(str(prev)), Decimal(str(close))
    return Candle(
        instrument=instrument,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=o),
            high=Price(value=max(o, c) + 1),
            low=Price(value=min(o, c) - 1),
            close=Price(value=c),
        ),
        volume=Quantity(value=Decimal(1000)),
        timestamp=wall.astimezone(UTC) if utc else wall.replace(tzinfo=None),
    )


def _publish(session, instrument, closes, *, utc=True):
    # require_fresh_marks is boot-owned in paper: a strategy's entry needs a
    # quote fresher than max_mark_age_seconds, and bars alone are not quotes.
    # Published first so it is already cached when a bar triggers the order.
    session.bus.publish(
        Quote(instrument=instrument, ltp=Price(value=Decimal(str(closes[-1]))))
    )
    prev = closes[0]
    for minute, close in enumerate(closes):
        session.bus.publish(_bar(instrument, minute, close, prev, utc=utc))
        prev = close


#: A long slide then a sharp rally: one sma_cross(3, 20) cross-up on the 1m grid.
_SLIDE_RALLY = [100 - 0.5 * i for i in range(25)] + [88 + 3 * i for i in range(12)]


@pytest.mark.no_test_strategy
def test_paper_boot_with_a_rule_set_registers_only_it():
    identity = _save().identity
    cfg = _cfg("orb-one", auto_register_examples=True)
    session = boot(cfg)
    try:
        assert set(session.strategy_engine.strategies) == {identity}
        registered = session.strategy_registry().list_all()
        assert [r.artifact.strategy_id for r in registered] == [identity]
    finally:
        session.stop()


def test_live_boot_refuses_rule_sets_together_with_strategy_ids(named_tape, monkeypatch, tmp_path):
    from tradex_config.schema import PersistenceConfig
    from tradex_domain import BrokerId

    _save()
    monkeypatch.setattr("tradex_runtime.live.build_broker_from_env", lambda *a, **k: MagicMock())
    cfg = app_config(
        mode="live", broker_id=BrokerId.DHAN, live_enabled=True, risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    cfg = replace(cfg, execution=replace(
        cfg.execution, rule_sets=("orb-one",), strategy_ids=("test_strategy",)))
    with pytest.raises(RuleSetRefusal, match="rule sets or strategies, not both"):
        boot(cfg)


def test_live_boot_with_a_rule_set_and_no_report_refuses_naming_the_file(
    named_tape, monkeypatch, tmp_path
):
    from tradex_config.schema import PersistenceConfig
    from tradex_domain import BrokerId

    _save()
    monkeypatch.setattr("tradex_runtime.live.build_broker_from_env", lambda *a, **k: MagicMock())
    cfg = app_config(
        mode="live", broker_id=BrokerId.DHAN, live_enabled=True, risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    cfg = replace(cfg, execution=replace(cfg.execution, rule_sets=("orb-one",)))
    # Not the "requires TRADEX_STRATEGY_IDS" refusal: naming a rule set is naming what trades.
    with pytest.raises(ValueError, match="passing validation report.*orb-one"):
        boot(cfg)


def test_live_boot_with_a_passing_report_trades_only_the_rule_set(
    named_tape, monkeypatch, tmp_path
):
    from tradex_analytics.validation_report import TradeValidationReport, rehydrate_report
    from tradex_application.rule_set_files import brain_store_path
    from tradex_config.schema import PersistenceConfig
    from tradex_domain import BrokerId
    from tradex_execution.validation_report_store import ValidationReportStore

    identity = _save().identity
    store = ValidationReportStore(brain_store_path(), rehydrate=rehydrate_report)
    store.save(TradeValidationReport(
        report_id="r1", strategy_id=identity, parameter_set_hash="h1", oos_sharpe=1.8,
        oos_round_trips=140, oos_fills=260, oos_span_days=210.0, expectancy=12.5,
        profit_factor=1.6, max_drawdown_pct=-8.25, deflated_sharpe=0.42,
        param_stability_share_of_grid=0.71, net_pnl_at_2x_costs=180000.0, bar_frequency="1m",
    ))
    store.close()
    monkeypatch.setattr("tradex_runtime.live.build_broker_from_env", lambda *a, **k: MagicMock())
    cfg = app_config(
        mode="live", broker_id=BrokerId.DHAN, live_enabled=True, risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    session = boot(replace(cfg, execution=replace(cfg.execution, rule_sets=("orb-one",))))
    try:
        assert session.mode == "live"
        assert set(session.strategy_engine.strategies) == {identity}
    finally:
        session.stop()


def test_orders_and_positions_carry_the_identity_id():
    identity = _save().identity
    session = boot(_cfg("orb-one"))
    try:
        _publish(session, RELIANCE, _SLIDE_RALLY)
        orders = session.engine.cache.all_orders()
        assert orders, "no order: the rule set never traded"
        assert {o.status for o in orders} == {OrderStatus.FILLED}
        assert {o.strategy_id for o in orders} == {identity}
        assert all(o.tag.startswith(identity + "@") for o in orders)
        positions = session.engine.cache.all_positions()
        assert positions and {p.strategy_id for p in positions} == {identity}
        # pause/stop address it by that id: a paused strategy places nothing more
        assert session.strategy_registry().get(identity) is not None
        session.strategy_engine.pause_strategy(identity)
        before = len(session.engine.cache.all_orders())
        _publish(session, RELIANCE, _SLIDE_RALLY[::-1])
        assert len(session.engine.cache.all_orders()) == before
    finally:
        session.stop()


def test_the_rule_set_receives_its_symbols_bars_and_only_those():
    _save()
    session = boot(_cfg("orb-one", tape=(RELIANCE, TCS)))
    try:
        (rollup,) = session.strategy_engine.strategies.values()
        seen: list[str] = []
        real = rollup.on_bar

        def spy(ctx, candle):
            seen.append(str(candle.instrument))
            return real(ctx, candle)

        rollup.on_bar = spy
        _publish(session, TCS, _SLIDE_RALLY)  # would KeyError in PerInstrument if delivered
        assert seen == []
        _publish(session, RELIANCE, _SLIDE_RALLY[:3])
        assert set(seen) == {str(RELIANCE)}
        assert not any(str(o.instrument.instrument_id) == str(TCS.instrument_id)
                       for o in session.engine.cache.all_orders())
    finally:
        session.stop()


def _lake_style_5m(closes):
    from tradex_market_data.window_loader import _qualified_candles

    minute_bars = [_bar(RELIANCE, m, c, closes[max(m - 1, 0)], utc=False)
                   for m, c in enumerate(closes)]
    return list(_qualified_candles(
        RELIANCE, Timeframe.M5,
        [SimpleNamespace(interval_start=b.timestamp, payload=b) for b in minute_bars],
        minute_bars[-1].timestamp + timedelta(minutes=1), closed_only=False,
    ))


def test_live_composition_matches_the_backtest():
    """Same 1m tape: the live path takes the entries and gate skips a backtest on 5m bars takes.

    sma_cross reads ``context.analytics``, so this also proves the roll-up's own
    indicator state equals the one a backtest builds from lake 5m bars.
    """
    from tradex_agent.brain_runs import make_run_fn

    closes = [1000 + 25 * math.sin(i / 14) + (i % 5) for i in range(350)]  # 09:15 to 15:04
    rules = dict(side="long", entry_window=("09:30", "14:00"))
    file = _save(timeframe="5m", **rules)
    expected = make_run_fn()(file.rule_set, _lake_style_5m(closes))
    assert expected.skipped and expected.fill_records, "tape must exercise entries and skips"

    session = boot(_cfg("orb-one"))
    try:
        _publish(session, RELIANCE, closes)
        (rollup,) = session.strategy_engine.strategies.values()
        orders = session.engine.cache.all_orders()  # insertion order
        assert [str(o.side) for o in orders] == [str(f.side) for f in expected.fill_records]
        assert rollup.skipped == expected.skipped
    finally:
        session.stop()
