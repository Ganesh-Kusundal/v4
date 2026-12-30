"""``ExecutionKnobs.tick_exits``: entries, stops and targets act on each quote."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from tradex_application.pipeline import ExecutionKnobs, Guards, ListEventSource, build_pipeline
from tradex_domain import OHLC, Candle, Equity, OrderSide, Timeframe
from tradex_domain.clocks import SimClock
from tradex_domain.market import Quote
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_strategy.core.signal_builder import build_signal
from tradex_strategy.core.sizing import PositionSizer

_INST = Equity.of("NSE", "RELIANCE")
_T0 = datetime(2026, 9, 1, 4, 0, tzinfo=UTC)
_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _at(seconds: float) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _quote(seconds: float, ltp: str) -> Quote:
    return Quote(instrument=_INST, ltp=Price(value=Decimal(ltp)), timestamp=_at(seconds))


def _bar(minute: int, price: str = "100") -> Candle:
    p = Price(value=Decimal(price))
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal("1000")),
        timestamp=_at(minute * 60),
    )


class _Once:
    """One long entry with a bracket, from the first bar or the first quote."""

    strategy_id = "once"

    def __init__(self, on: str = "bar") -> None:
        self._on = on
        self.spec = StrategySpec(id="once", timeframes=(Timeframe.M1,), warmup_bars=0)

    def _enter(self, source: str, ts: Any) -> Any:
        if self._on != source:
            return None
        self._on = "done"
        return build_signal(_INST, OrderSide.BUY, "entry", ts, stop=99.0, target=103.0)

    def on_bar(self, context: Any, candle: Any) -> Any:
        return self._enter("bar", candle.timestamp)

    def on_quote(self, context: Any, quote: Any) -> Any:
        return self._enter("quote", quote.timestamp)

    def on_fill(self, context: Any, fill: Any) -> None:
        return None


def _pipeline(strategy: Any, execution: ExecutionKnobs | None = None, **knobs: Any) -> Any:
    pipeline = build_pipeline(
        plan=PlanSpec(
            universe=("NSE:RELIANCE",), screen=None, scan=None,
            strategy=StrategySpec(id="once"), risk=_LIMITS, sizing={},
            fill_model="simulated",
        ),
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(),
        fill_source=SimulatedFillSource(),
        journal=InMemoryEventStore(),
        limits=_LIMITS,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=Decimal("100000")),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=execution or ExecutionKnobs.backtest(tick_exits=True, **knobs),
        sizer=PositionSizer(
            max_order_value=Decimal("20000"), risk_fraction=Decimal("0.01"),
            equity=Decimal("100000"), fallback_notional=Decimal("20000"), label="test",
        ),
    )
    pipeline.register_strategy(strategy)
    return pipeline


def _fills(pipeline: Any) -> list[tuple[datetime, str, float, Any]]:
    assert pipeline.pipeline_errors == []
    return [(f["time"], f["side"], f["price"], f["exit_kind"]) for f in pipeline.recorded_fills]


@pytest.mark.parametrize(
    ("ltp", "price", "kind"),
    [
        ("98.9", 98.7525, "stop"),  # the modelled gap past 99 is the worse price
        ("95", 95.0, "stop"),  # the print itself gapped further
        ("104", 103.0, "target"),  # a limit order fills at its level
    ],
)
def test_entry_and_exit_fill_on_their_own_ticks(ltp: str, price: float, kind: str) -> None:
    pipeline = _pipeline(_Once(), execution_policy="stress")
    for event in (_bar(0), _quote(60, "100.5"), _quote(75, "100"), _quote(80, ltp), _bar(1)):
        pipeline.step(event)
    assert _fills(pipeline) == [
        (_at(60), "BUY", 100.5, None),
        (_at(80), "SELL", price, kind),
    ]


def test_signal_from_a_quote_waits_for_the_next_quote() -> None:
    pipeline = _pipeline(_Once(on="quote"))
    pipeline.step(_quote(1, "100"))
    assert _fills(pipeline) == []
    pipeline.step(_quote(2, "100.2"))
    assert _fills(pipeline) == [(_at(2), "BUY", 100.2, None)]


def test_fill_delay_still_counts_bars() -> None:
    pipeline = _pipeline(_Once(), fill_delay_bars=1)
    pipeline.step(_bar(0))
    pipeline.step(_quote(60, "101"))
    pipeline.step(_bar(1))
    pipeline.step(_quote(120, "102"))
    assert _fills(pipeline) == [(_at(120), "BUY", 102.0, None)]


def test_quotes_outside_the_session_fill_nothing() -> None:
    # _T0 is 09:30 IST: a 15:36 print waits, and the next day's 09:20 print fills.
    pipeline = _pipeline(_Once())
    pipeline.step(_bar(0))
    pipeline.step(_quote(6 * 3600 + 360, "100"))
    assert _fills(pipeline) == []
    pipeline.step(_quote(86400 - 600, "101"))
    assert _fills(pipeline) == [(_at(86400 - 600), "BUY", 101.0, None)]


def test_late_print_does_not_trigger_a_stop() -> None:
    pipeline = _pipeline(_Once())
    for event in (_bar(0), _quote(60, "100"), _quote(59, "90")):
        pipeline.step(event)
    assert [f[1] for f in _fills(pipeline)] == ["BUY"]


def test_warmup_quotes_do_not_reach_the_exit_check() -> None:
    pipeline = _pipeline(_Once())
    pipeline.step(_bar(0))
    pipeline.step(_quote(60, "100"), warmup=True)
    assert _fills(pipeline) == []


def test_bar_volume_caps_are_refused() -> None:
    with pytest.raises(ValueError, match="partial_fills"):
        ExecutionKnobs.backtest(tick_exits=True, partial_fills=True)


def test_paper_stop_without_a_target_exits_on_the_bar_through_it() -> None:
    class _LoneStop(_Once):
        def _enter(self, source: str, ts: Any) -> Any:
            if self._on != source:
                return None
            self._on = "done"
            return build_signal(_INST, OrderSide.BUY, "entry", ts, stop=99.0)

    pipeline = _pipeline(_LoneStop(), execution=ExecutionKnobs())  # paper/live defaults
    pipeline.step(_bar(0))
    pipeline.step(_bar(1))  # next-open entry
    pipeline.step(_bar(2, "98"))
    assert [f[1:] for f in _fills(pipeline)] == [("BUY", 100.0, None), ("SELL", 98.0, "stop")]
