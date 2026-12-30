"""W2A T1: new types and ports exist, old names alias them, nothing else moves."""

from __future__ import annotations

import warnings
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from tradex_domain import protocols
from tradex_domain.day import DayState, KillState, TradingDay
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.events import (
    KillSwitchReset,
    KillSwitchTripped,
    LiveOrdersArmed,
    LiveOrdersDisarmed,
)
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.ports import (
    BrokerOrdersPort,
    Clock,
    EventSource,
    IndicatorValue,
    JournalPort,
    LakePort,
    MarketDataPort,
)
from tradex_domain.risk_budget import RiskLimits
from tradex_domain.strategy import Bracket, Signal
from tradex_domain.value_objects import Money, OrderId, Price, Quantity

TS = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
INST = Equity.of("NSE", "RELIANCE")


def _p(v: str) -> Price:
    return Price(value=Decimal(v))


def test_old_protocol_names_alias_the_ports() -> None:
    assert protocols.Clock is Clock
    assert protocols.EventStore is JournalPort
    assert protocols.MarketDataProvider is MarketDataPort
    assert protocols.OrderGateway is BrokerOrdersPort
    assert LakePort and EventSource


def test_indicator_value_is_a_per_plot_mapping() -> None:
    bar: IndicatorValue = {"upper": 1.0, "middle": 0.5, "lower": None}
    assert bar["lower"] is None


def test_bracket_needs_a_stop_and_may_omit_the_target() -> None:
    assert Bracket(stop=_p("99")).target is None
    with pytest.raises(TypeError):
        Bracket(target=_p("105"))  # type: ignore[call-arg]
    assert Bracket(stop=_p("99"), target=_p("105")).trail is None


def _signal(**kw: object) -> Signal:
    return Signal(instrument=INST, direction=OrderSide.BUY, strength=1.0, reason="t", **kw)


def test_signal_timestamp_and_candle_ts_mirror_each_other() -> None:
    assert _signal(timestamp=TS).candle_ts == TS
    assert _signal(candle_ts=TS).timestamp == TS
    with pytest.raises(ValueError):
        _signal(timestamp=TS, candle_ts=datetime(2026, 12, 2, tzinfo=UTC))


def test_metadata_price_keys_still_read_but_are_deprecated() -> None:
    sig = _signal(metadata={"stop_loss_price": Decimal("99"), "target_price": Decimal("105")})
    with pytest.warns(DeprecationWarning, match="Signal.bracket"):
        bracket = sig.effective_bracket()
    assert bracket == Bracket(stop=_p("99"), target=_p("105"))


def test_lone_metadata_leg_is_not_a_bracket_and_bracket_wins_silently() -> None:
    with pytest.warns(DeprecationWarning):
        lone = _signal(metadata={"stop_loss_price": Decimal("99")}).effective_bracket()
    assert lone == Bracket(stop=_p("99"))
    assert _signal(metadata={"target_price": Decimal("105")}).effective_bracket() is None
    declared = Bracket(stop=_p("98"), target=_p("110"))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        sig = _signal(bracket=declared, metadata={"stop_loss_price": 1, "target_price": 2})
        assert sig.effective_bracket() is declared


def test_candle_defaults_state_what_they_mean() -> None:
    c = Candle(INST, Timeframe.M1, OHLC(_p("1"), _p("2"), _p("1"), _p("2")),
               Quantity(value=Decimal("1")), TS)
    assert c.closed is True and c.session_date is None
    assert Candle.from_dict(
        Candle(INST, Timeframe.M1, c.ohlc, c.volume, TS, closed=False,
               session_date=date(2026, 12, 1)).to_dict()
    ).session_date == date(2026, 12, 1)


def test_fill_fees_round_trip_and_absent_key_loads_as_none() -> None:
    fill = Fill(OrderId("o"), INST, OrderSide.BUY, Quantity(value=Decimal("1")), _p("10"),
                TS, fees=Money(amount=Decimal("0.5")))
    assert Fill.from_dict(fill.to_dict()).fees == fill.fees
    d = fill.to_dict()
    d.pop("fees")
    assert Fill.from_dict(d).fees is None


def test_risk_limits_has_no_defaults_for_required_limits() -> None:
    with pytest.raises(TypeError):
        RiskLimits()  # type: ignore[call-arg]
    limits = RiskLimits(Decimal(1), Decimal(1), 1, Decimal(1), Decimal(1))
    with pytest.raises(AttributeError):
        limits.max_order_value = Decimal(2)  # type: ignore[misc]


def test_day_state_members_and_trading_day() -> None:
    assert [s.value for s in DayState] == ["PRE_OPEN", "OPEN", "CLOSING", "CLOSED", "RECONCILED"]
    assert TradingDay(date(2026, 12, 1)).state is DayState.PRE_OPEN


def test_kill_state_folds_the_safety_events_like_the_engine_rebuild() -> None:
    assert KillState.from_events([]) == KillState()
    s = KillState.from_events([
        LiveOrdersArmed(timestamp=TS), KillSwitchTripped(reason="x", timestamp=TS)])
    assert s.tripped and s.reason == "x" and not s.live_armed and not s.orders_allowed
    s = KillState.from_events([
        LiveOrdersArmed(timestamp=TS), KillSwitchTripped(reason="x", timestamp=TS),
        KillSwitchReset(timestamp=TS)])
    assert not s.tripped and not s.live_armed  # reset does not re-arm
    s = KillState.from_events([LiveOrdersArmed(timestamp=TS), LiveOrdersDisarmed(timestamp=TS)])
    assert not s.live_armed


def test_fill_model_label_round_trips_and_absent_key_loads_as_none() -> None:
    fill = Fill(OrderId("o"), INST, OrderSide.BUY, Quantity(value=Decimal("1")), _p("10"),
                TS, fill_model="next_open")
    assert Fill.from_dict(fill.to_dict()).fill_model == "next_open"
    d = fill.to_dict()
    d.pop("fill_model")
    assert Fill.from_dict(d).fill_model is None
