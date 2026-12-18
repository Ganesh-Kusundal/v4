"""Task 2: boundary-level AnalyticsRuntime ingestion and bounded _signal_reasons."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_application.pipeline import (
    AlwaysReady,
    ExecutionKnobs,
    Guards,
    ListEventSource,
    Pipeline,
    build_pipeline,
)
from tradex_domain.clocks import SimClock
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, Timeframe, TimeInForce
from tradex_domain.events import OrderCancelled, OrderFilled, OrderRejected
from tradex_domain.execution import Fill, Order
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import Signal, StrategySpec
from tradex_domain.value_objects import CorrelationId, Money, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.idempotency import FillDedup, MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.risk import RiskManager
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.sizing import account_sizer

_INST = Equity.of("NSE", "RELIANCE")
_T0 = datetime(2026, 12, 18, 3, 45, tzinfo=UTC)

_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _candle(bar_index: int, close: str) -> Candle:
    c = Decimal(close)
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=c),
            high=Price(value=c + Decimal("1")),
            low=Price(value=c - Decimal("1")),
            close=Price(value=c),
        ),
        volume=Quantity(value=Decimal("10000")),
        timestamp=_T0 + timedelta(minutes=bar_index),
    )


def _build(
    *,
    limits: RiskLimits = _LIMITS,
    execution: ExecutionKnobs | None = None,
    record_backtest_state: bool = True,
) -> Pipeline:
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="analytics-boundary-test"),
        risk=limits,
        sizing={},
        fill_model="simulated",
    )
    return build_pipeline(
        plan=plan,
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(start=_T0),
        fill_source=SimulatedFillSource(),
        journal=InMemoryEventStore(),
        limits=limits,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=Decimal("100000")),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=execution or ExecutionKnobs.backtest(),
        record_backtest_state=record_backtest_state,
    )


class _IndicatorRecorder:
    def __init__(self, strategy_id: str = "indicator-rec") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self.seen_bars = 0
        self.last_sma: dict[str, list[Any]] = {}
        self.last_ema: dict[str, list[Any]] = {}

    def on_bar(self, context: Any, candle: Candle) -> None:
        del candle
        self.seen_bars += 1
        assert context.analytics is not None
        self.last_sma = context.analytics.indicator("sma", period=5)
        self.last_ema = context.analytics.indicator("ema", period=5)

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


class _OneShotSignalStrategy:
    def __init__(self, trigger_bar: int, reason: str, strategy_id: str = "one-shot") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._trigger_bar = trigger_bar
        self._reason = reason
        self._bar = 0

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        self._bar += 1
        if self._bar == self._trigger_bar:
            return Signal(
                instrument=candle.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=Decimal("5")),
                reason=self._reason,
                timestamp=candle.timestamp,
            )
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


def test_analytics_runtime_stays_warm_while_all_strategies_paused() -> None:
    candles = [_candle(i, str(100 + i * 2)) for i in range(11)]

    paused_pipeline = _build()
    control_pipeline = _build()
    try:
        paused_strat = _IndicatorRecorder("paused-rec")
        control_strat = _IndicatorRecorder("control-rec")
        paused_pipeline.register_strategy(paused_strat)
        control_pipeline.register_strategy(control_strat)

        # Bars 1..5: both active (first 2 warmup, next 3 active).
        for i in range(5):
            paused_pipeline.step(candles[i], warmup=(i < 2))
            control_pipeline.step(candles[i], warmup=(i < 2))

        # Bars 6..10: pause the sole strategy on paused_pipeline.
        paused_pipeline.strategy_engine.pause_strategy("paused-rec")
        for i in range(5, 10):
            paused_pipeline.step(candles[i])
            control_pipeline.step(candles[i])

        # Resume before bar 11 and feed bar 11.
        paused_pipeline.strategy_engine.resume_strategy("paused-rec")
        paused_pipeline.step(candles[10])
        control_pipeline.step(candles[10])

        assert paused_strat.seen_bars == 6
        assert control_strat.seen_bars == 11

        assert paused_strat.last_sma == control_strat.last_sma
        assert paused_strat.last_ema == control_strat.last_ema
        assert len(paused_strat.last_sma["value"]) == 11
        assert len(paused_strat.last_ema["value"]) == 11

        paused_view = paused_pipeline.analytics.view(_INST.instrument_id, Timeframe.M1)
        control_view = control_pipeline.analytics.view(_INST.instrument_id, Timeframe.M1)
        assert paused_view.indicator("sma", period=5) == control_view.indicator("sma", period=5)
        assert paused_view.indicator("ema", period=5) == control_view.indicator("ema", period=5)
        assert len(paused_view.indicator("sma", period=5)["value"]) == 11
    finally:
        paused_pipeline.close()
        control_pipeline.close()


def _make_standalone_execution(
    bus: ReactiveBus,
    limits: RiskLimits = _LIMITS,
) -> ExecutionEngine:
    return ExecutionEngine(
        bus,
        SimulatedFillSource(),
        risk_manager=RiskManager(limits=limits),
        idempotency_guard=MemoryIdempotencyGuard(),
        cache=TradingCache(),
        fee_calculator=FeeCalculator(),
        cash=Decimal("100000"),
        allow_negative_cash=False,
        feed_supervisor=AlwaysReady(),
        event_store=InMemoryEventStore(),
        fill_dedup=FillDedup(),
        require_risk=True,
        require_feed=True,
        require_durable_events=False,
    )


def test_signal_reasons_pruned_after_terminal_order_event() -> None:
    sizer = account_sizer(
        equity=Decimal("100000"),
        max_order_value=Decimal("100000"),
        risk_fraction=None,
    )

    # 1. OrderFilled path via ReactiveStrategyEngine -> ExecutionEngine.
    bus = ReactiveBus()
    fills: list[OrderFilled] = []
    bus.of_type(OrderFilled).subscribe(fills.append)
    exec_engine = _make_standalone_execution(bus)
    strat_engine = ReactiveStrategyEngine(
        bus,
        exec_engine.submit,
        fill_reference="signal_close",
        sizer=sizer,
    )
    strat_engine.register(_OneShotSignalStrategy(1, "filled-entry"))
    try:
        bus.publish(_candle(0, "100"))
        assert len(fills) == 1
        assert strat_engine._signal_reasons == {}  # noqa: SLF001
    finally:
        strat_engine.dispose_all()
        exec_engine.shutdown()

    # 2. OrderRejected path via RiskManager max_order_value refusal.
    reject_limits = RiskLimits(
        max_order_value=Decimal("100"),
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    bus_r = ReactiveBus()
    rejects: list[OrderRejected] = []
    bus_r.of_type(OrderRejected).subscribe(rejects.append)
    exec_r = _make_standalone_execution(bus_r, limits=reject_limits)
    strat_r = ReactiveStrategyEngine(
        bus_r,
        exec_r.submit,
        fill_reference="signal_close",
        sizer=sizer,
    )
    strat_r.register(_OneShotSignalStrategy(1, "rejected-entry"))
    try:
        bus_r.publish(_candle(0, "100"))
        assert len(rejects) == 1
        assert strat_r._signal_reasons == {}  # noqa: SLF001
    finally:
        strat_r.dispose_all()
        exec_r.shutdown()

    # 3. OrderCancelled path via pending expiry/pause purge.
    bus_c = ReactiveBus()
    cancels: list[OrderCancelled] = []
    bus_c.of_type(OrderCancelled).subscribe(cancels.append)
    exec_c = _make_standalone_execution(bus_c)
    strat_c = ReactiveStrategyEngine(
        bus_c,
        exec_c.submit,
        fill_reference="next_open",
        sizer=sizer,
    )
    strat_c.register(_OneShotSignalStrategy(1, "cancelled-entry"))
    try:
        bus_c.publish(_candle(0, "100"))
        assert len(strat_c._signal_reasons) == 1  # noqa: SLF001
        strat_c.pause_strategy("one-shot")
        assert len(cancels) == 1
        assert strat_c._signal_reasons == {}  # noqa: SLF001
    finally:
        strat_c.dispose_all()
        exec_c.shutdown()


def test_pipeline_preserves_recorded_fill_reason_and_prunes_after_terminal_events() -> None:
    pipeline = _build(execution=ExecutionKnobs(fill_reference="signal_close"))
    try:
        pipeline.register_strategy(_OneShotSignalStrategy(1, "pipeline-entry-reason"))
        pipeline.step(_candle(0, "100"))

        assert len(pipeline.recorded_fills) == 1
        assert pipeline.recorded_fills[0]["reason"] == "pipeline-entry-reason"
        assert pipeline.strategy_engine._signal_reasons == {}  # noqa: SLF001

        # Verify OrderCancelled and OrderRejected also prune on the Pipeline path.
        cancel_cid = CorrelationId(value="cid-cancel")
        pipeline.strategy_engine.note_signal_reason(cancel_cid, "to-cancel")
        pipeline.bus.publish(OrderCancelled(order=Order(
            order_id=OrderId(value="ord-cancel"),
            instrument=_INST,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("1")),
            price=None,
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.CANCELLED,
            correlation_id=cancel_cid,
        )))
        assert pipeline.strategy_engine._signal_reasons == {}  # noqa: SLF001

        reject_cid = CorrelationId(value="cid-reject")
        pipeline.strategy_engine.note_signal_reason(reject_cid, "to-reject")
        pipeline.bus.publish(OrderRejected(
            order=Order(
                order_id=OrderId(value="ord-reject"),
                instrument=_INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("1")),
                price=None,
                time_in_force=TimeInForce.DAY,
                status=OrderStatus.REJECTED,
                correlation_id=reject_cid,
            ),
            reason="risk refused",
            correlation_id=reject_cid,
        ))
        assert pipeline.strategy_engine._signal_reasons == {}  # noqa: SLF001
    finally:
        pipeline.close()


def test_build_pipeline_with_strategies_and_direct_bus_publish_sees_current_bar_analytics() -> None:
    class _PerBarAnalyticsRecorder:
        def __init__(self) -> None:
            self.strategy_id = "pre-registered"
            self.version = "1.0.0"
            self.lengths: list[int] = []
            self.sma2_values: list[float | None] = []

        def on_bar(self, context: Any, candle: Candle) -> None:
            del candle
            assert context.analytics is not None
            sma = context.analytics.indicator("sma", period=2)["value"]
            self.lengths.append(len(sma))
            self.sma2_values.append(sma[-1])

        def on_quote(self, context: Any, quote: Any) -> None:
            del context, quote

        def on_depth(self, context: Any, depth: Any) -> None:
            del context, depth

        def on_fill(self, context: Any, fill: Any) -> None:
            del context, fill

    strat = _PerBarAnalyticsRecorder()
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="direct-bus-test"),
        risk=_LIMITS,
        sizing={},
        fill_model="simulated",
    )
    pipeline = build_pipeline(
        plan=plan,
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(start=_T0),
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
        execution=ExecutionKnobs.backtest(),
        strategies=[strat],
    )
    try:
        closes = ["100", "110", "120", "130", "140"]
        for i, close in enumerate(closes):
            pipeline.bus.publish(_candle(i, close))

        # Bar N must be visible inside on_bar starting at bar 1, with no double-ingestion.
        assert strat.lengths == [1, 2, 3, 4, 5]
        assert strat.sma2_values == [None, 105.0, 115.0, 125.0, 135.0]
        view = pipeline.analytics.view(_INST.instrument_id, Timeframe.M1)
        assert len(view.indicator("sma", period=2)["value"]) == 5
    finally:
        pipeline.close()


def test_standalone_signal_reason_readable_in_on_fill_and_survives_partial_fills() -> None:
    sizer = account_sizer(
        equity=Decimal("100000"),
        max_order_value=Decimal("100000"),
        risk_fraction=None,
    )

    class _FillReasonSpy:
        def __init__(
            self,
            engine_ref: list[ReactiveStrategyEngine],
            strategy_id: str,
            reason: str | None,
        ) -> None:
            self.strategy_id = strategy_id
            self.version = "1.0.0"
            self._engine_ref = engine_ref
            self._reason = reason
            self._fired = False
            self.seen_reasons: list[str] = []

        def on_bar(self, context: Any, candle: Candle) -> Signal | None:
            del context
            if self._reason is not None and not self._fired:
                self._fired = True
                return Signal(
                    instrument=candle.instrument,
                    direction=OrderSide.BUY,
                    strength=1.0,
                    quantity=Quantity(value=Decimal("10")),
                    reason=self._reason,
                    timestamp=candle.timestamp,
                )
            return None

        def on_quote(self, context: Any, quote: Any) -> None:
            del context, quote

        def on_depth(self, context: Any, depth: Any) -> None:
            del context, depth

        def on_fill(self, context: Any, fill: Any) -> None:
            del context
            self.seen_reasons.append(self._engine_ref[0].signal_reason(fill.correlation_id))

    # 1. Multiple strategies: second-registered strategy still reads reason inside on_fill(),
    #    and _signal_reasons is pruned immediately afterward.
    bus = ReactiveBus()
    exec_engine = _make_standalone_execution(bus)
    engine_ref: list[ReactiveStrategyEngine] = []
    strat_engine = ReactiveStrategyEngine(
        bus,
        exec_engine.submit,
        fill_reference="signal_close",
        sizer=sizer,
    )
    engine_ref.append(strat_engine)
    s1 = _FillReasonSpy(engine_ref, "s1", None)
    s2 = _FillReasonSpy(engine_ref, "s2", "s2-entry-reason")
    strat_engine.register(s1)
    strat_engine.register(s2)
    try:
        bus.publish(_candle(0, "100"))
        assert s2.seen_reasons == ["s2-entry-reason"]
        assert strat_engine._signal_reasons == {}  # noqa: SLF001
    finally:
        strat_engine.dispose_all()
        exec_engine.shutdown()

    # 2. Partial fills: reason stays readable across partial fills until full qty is filled.
    bus_p = ReactiveBus()
    submitted: list[Any] = []
    engine_p_ref: list[ReactiveStrategyEngine] = []
    strat_p = ReactiveStrategyEngine(
        bus_p,
        submitted.append,
        fill_reference="signal_close",
        sizer=sizer,
    )
    engine_p_ref.append(strat_p)
    spy_p = _FillReasonSpy(engine_p_ref, "partial-strat", "partial-entry-reason")
    strat_p.register(spy_p)
    try:
        bus_p.publish(_candle(0, "100"))
        assert len(submitted) == 1
        req = submitted[0]
        total_qty = req.quantity.value
        first_qty = total_qty / Decimal("2")
        second_qty = total_qty - first_qty

        bus_p.publish(OrderFilled(
            fill=Fill(
                order_id=OrderId(value="ord-partial"),
                instrument=_INST,
                side=OrderSide.BUY,
                quantity=Quantity(value=first_qty),
                price=Price(value=Decimal("100")),
                strategy_id="partial-strat",
                correlation_id=req.correlation_id,
            ),
            correlation_id=req.correlation_id,
        ))
        assert spy_p.seen_reasons == ["partial-entry-reason"]
        assert strat_p.signal_reason(req.correlation_id) == "partial-entry-reason"

        bus_p.publish(OrderFilled(
            fill=Fill(
                order_id=OrderId(value="ord-partial"),
                instrument=_INST,
                side=OrderSide.BUY,
                quantity=Quantity(value=second_qty),
                price=Price(value=Decimal("100")),
                strategy_id="partial-strat",
                correlation_id=req.correlation_id,
            ),
            correlation_id=req.correlation_id,
        ))
        assert spy_p.seen_reasons == ["partial-entry-reason", "partial-entry-reason"]
        assert strat_p._signal_reasons == {}  # noqa: SLF001
    finally:
        strat_p.dispose_all()
