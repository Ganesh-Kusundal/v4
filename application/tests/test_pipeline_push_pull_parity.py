"""Task 1: push/pull candle dispatch parity, bounded live state, per-strategy bridge claiming."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_application.pipeline import (
    ExecutionKnobs,
    Guards,
    ListEventSource,
    Pipeline,
    build_pipeline,
)
from tradex_domain.clocks import SimClock
from tradex_domain.enums import OrderSide, OrderType, Timeframe
from tradex_domain.events import OrderPlaced
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import Bracket, Signal, StrategySpec
from tradex_domain.value_objects import CorrelationId, Money, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore

_INST = Equity.of("NSE", "RELIANCE")
_T0 = datetime(2026, 12, 18, 3, 45, tzinfo=UTC)

_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _candle(
    bar_index: int,
    open_: str,
    high: str,
    low: str,
    close: str,
) -> Candle:
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal(open_)),
            high=Price(value=Decimal(high)),
            low=Price(value=Decimal(low)),
            close=Price(value=Decimal(close)),
        ),
        volume=Quantity(value=Decimal("10000")),
        timestamp=_T0 + timedelta(minutes=bar_index),
    )


def _build(
    *,
    limits: RiskLimits = _LIMITS,
    journal: InMemoryEventStore | None = None,
    **overrides: Any,
) -> Pipeline:
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="parity-test"),
        risk=limits,
        sizing={},
        fill_model="simulated",
    )
    kwargs: dict[str, Any] = {
        "plan": plan,
        "source": ListEventSource([]),
        "order_events": ListEventSource([]),
        "clock": SimClock(start=_T0),
        "fill_source": SimulatedFillSource(),
        "journal": journal if journal is not None else InMemoryEventStore(),
        "limits": limits,
        "guards": Guards.memory(),
        "on_handler_error": "abort",
        "opening_cash": Money(amount=Decimal("100000")),
        "cash_source": None,
        "fees": FeeCalculator(),
        "metrics": None,
        "bus_threading": "plain",
        "corporate_actions": None,
        "execution": ExecutionKnobs.backtest(),
    }
    kwargs.update(overrides)
    return build_pipeline(**kwargs)


class _BracketEntryStrategy:
    """Emits a bracket BUY signal on bar 0 only, recording every on_bar call."""

    def __init__(self, trace: list[str], strategy_id: str = "bracket-strat") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._trace = trace
        self._bar = 0
        self._signals: list[Signal] = []

    @property
    def signals(self) -> list[Signal]:
        return list(self._signals)

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        idx = self._bar
        self._bar += 1
        self._trace.append(f"on_bar:{idx}")
        if idx == 0:
            sig = Signal(
                instrument=candle.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=Decimal("10")),
                reason="entry",
                timestamp=candle.timestamp,
                bracket=Bracket(
                    stop=Price(value=Decimal("95")),
                    target=Price(value=Decimal("115")),
                    trail=Price(value=Decimal("2")),
                ),
            )
            self._signals.append(sig)
            return sig
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


class _ReturningStrategy:
    def __init__(self, strategy_id: str = "returning") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._bar = 0
        self._signals: list[Signal] = []

    @property
    def signals(self) -> list[Signal]:
        return list(self._signals)

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        self._bar += 1
        if self._bar == 1:
            sig = Signal(
                instrument=candle.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=Decimal("5")),
                reason="ret-entry",
                timestamp=candle.timestamp,
            )
            self._signals.append(sig)
            return sig
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


class _RecordingOnlyStrategy:
    def __init__(self, strategy_id: str = "recording-only") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._bar = 0
        self._signals: list[Signal] = []

    @property
    def signals(self) -> list[Signal]:
        return list(self._signals)

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        self._bar += 1
        if self._bar == 1:
            sig = Signal(
                instrument=candle.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=Decimal("7")),
                reason="rec-entry",
                timestamp=candle.timestamp,
            )
            self._signals.append(sig)
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


class _MixedModeStrategy:
    def __init__(self, strategy_id: str = "mixed-mode") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._bar = 0
        self._signals: list[Signal] = []

    @property
    def signals(self) -> list[Signal]:
        return list(self._signals)

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        self._bar += 1
        if self._bar == 1:
            sig = Signal(
                instrument=candle.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=Decimal("10")),
                reason="mixed-bar1",
                timestamp=candle.timestamp,
            )
            self._signals.append(sig)
            return sig
        if self._bar == 2:
            sig2 = Signal(
                instrument=candle.instrument,
                direction=OrderSide.SELL,
                strength=1.0,
                quantity=Quantity(value=Decimal("10")),
                reason="mixed-bar2",
                timestamp=candle.timestamp,
            )
            self._signals.append(sig2)
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        del context, quote

    def on_depth(self, context: Any, depth: Any) -> None:
        del context, depth

    def on_fill(self, context: Any, fill: Any) -> None:
        del context, fill


def _wrap_maybe_exit(pipeline: Pipeline, trace: list[str]) -> None:
    assert pipeline.protection is not None
    original = pipeline.protection.maybe_exit
    bar = {"idx": 0}

    def wrapped(candle: Candle) -> Any:
        idx = bar["idx"]
        bar["idx"] += 1
        trace.append(f"maybe_exit:{idx}")
        return original(candle)

    pipeline.protection.maybe_exit = wrapped  # type: ignore[method-assign]


def test_push_candle_matches_step_ordering_even_when_strategy_registered_after_build() -> None:
    # 4 candles: entry bar, next_open fill bar, stop-hit bar, trailing bar.
    candles = [
        _candle(0, "100", "102", "99", "101"),
        _candle(1, "101", "103", "100", "102"),
        _candle(2, "100", "101", "94", "96"),
        _candle(3, "97", "105", "96", "104"),
    ]

    pull_trace: list[str] = []
    push_trace: list[str] = []

    pull = _build()
    push = _build()
    try:
        # Register AFTER build_pipeline() on both pipelines.
        pull.register_strategy(_BracketEntryStrategy(pull_trace))
        push.register_strategy(_BracketEntryStrategy(push_trace))
        _wrap_maybe_exit(pull, pull_trace)
        _wrap_maybe_exit(push, push_trace)

        for candle in candles:
            pull.step(candle)
            push.push_candle(candle)

        expected_trace = [
            "on_bar:0", "maybe_exit:0",
            "on_bar:1", "maybe_exit:1",
            "on_bar:2", "maybe_exit:2",
            "on_bar:3", "maybe_exit:3",
        ]
        assert pull_trace == expected_trace
        assert push_trace == expected_trace

        # Identical order/fill log (order_id is a per-run UUID):
        # entry fill at bar 1 open (101), protective stop exit on bar 2.
        assert all(f.get("order_id") for f in pull.recorded_fills)
        assert all(f.get("order_id") for f in push.recorded_fills)
        assert [{k: v for k, v in f.items() if k != "order_id"} for f in pull.recorded_fills] == [
            {k: v for k, v in f.items() if k != "order_id"} for f in push.recorded_fills
        ]
        assert len(pull.recorded_fills) == 2
        entry_fill, exit_fill = pull.recorded_fills
        assert entry_fill["side"] == "BUY"
        assert entry_fill["price"] == 101.0
        assert entry_fill["time"] == candles[1].timestamp
        assert exit_fill["side"] == "SELL"
        assert exit_fill["exit_kind"] == "stop"
        assert exit_fill["time"] == candles[2].timestamp
        assert pull.equity_curve_dec == push.equity_curve_dec
    finally:
        pull.close()
        push.close()


def test_record_backtest_state_false_keeps_recorded_fills_bounded() -> None:
    limits = RiskLimits(
        max_order_value=Decimal("2000"),
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    pipeline = _build(limits=limits, record_backtest_state=False)
    try:
        candles = [
            _candle(0, "100", "101", "99", "100"),
            _candle(1, "100", "101", "99", "100"),
        ]
        for candle in candles:
            pipeline.step(candle)

        # Accepted fill (notional 1000 <= 2000).
        pipeline.engine.submit(OrderRequest(
            instrument=_INST,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("100")),
            correlation_id=CorrelationId(value="accepted-1"),
            reference_timestamp=candles[1].timestamp,
        ))
        # Rejected order (notional 5000 > 2000).
        pipeline.engine.submit(OrderRequest(
            instrument=_INST,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("50")),
            price=Price(value=Decimal("100")),
            correlation_id=CorrelationId(value="rejected-1"),
            reference_timestamp=candles[1].timestamp,
        ))

        assert pipeline.recorded_fills == []
        assert pipeline.recorded_fill_objects == []
        assert pipeline._seen_candles == {}
        assert pipeline.rejected_events == 1
        assert len(pipeline.equity_curve_dec) == 1
        positions = pipeline.cache.all_positions()
        assert len(positions) == 1
        assert positions[0].quantity.value == Decimal("10")
    finally:
        pipeline.close()


def test_bridge_signal_passes_strategy_id_and_does_not_blind_other_recording_strategies() -> None:
    journal = InMemoryEventStore()
    pipeline = _build(journal=journal)
    try:
        pipeline.register_strategy(_ReturningStrategy("returning"))
        pipeline.register_strategy(_RecordingOnlyStrategy("recording-only"))

        candles = [
            _candle(0, "100", "101", "99", "100"),
            _candle(1, "110", "111", "109", "110"),
            _candle(2, "120", "121", "119", "120"),
        ]
        for candle in candles:
            pipeline.step(candle)

        assert len(pipeline.recorded_fills) == 2
        assert sorted(f["qty"] for f in pipeline.recorded_fills) == [5.0, 7.0]
        assert all(f["price"] == 110.0 for f in pipeline.recorded_fills)

        placed = [ev for ev in journal.replay("*") if isinstance(ev, OrderPlaced)]
        strategy_ids = {ev.order.strategy_id for ev in placed}
        assert strategy_ids == {"returning", "recording-only"}
    finally:
        pipeline.close()


def test_per_strategy_claiming_still_prevents_mixed_mode_second_fill() -> None:
    pipeline = _build()
    try:
        pipeline.register_strategy(_MixedModeStrategy("mixed-mode"))
        candles = [
            _candle(0, "100", "101", "99", "100"),
            _candle(1, "110", "111", "109", "110"),
            _candle(2, "120", "121", "119", "120"),
        ]
        for candle in candles:
            pipeline.step(candle)

        assert len(pipeline.recorded_fills) == 1
        assert pipeline.recorded_fills[0]["side"] == "BUY"
        assert pipeline.recorded_fills[0]["price"] == 110.0
    finally:
        pipeline.close()


def test_push_candle_under_signal_close_does_not_double_submit_returning_and_recording() -> (
    None
):
    journal = InMemoryEventStore()
    pipeline = _build(
        journal=journal,
        execution=ExecutionKnobs(fill_reference="signal_close"),
    )
    try:
        # _ReturningStrategy both appends the signal to self._signals AND returns it.
        pipeline.register_strategy(_ReturningStrategy(strategy_id="ret-and-rec"))
        candles = [
            _candle(0, "100", "102", "99", "101"),
            _candle(1, "102", "104", "101", "103"),
            _candle(2, "103", "105", "102", "104"),
        ]
        for candle in candles:
            pipeline.push_candle(candle)

        placed = [ev for ev in journal.replay("*") if isinstance(ev, OrderPlaced)]
        assert len(placed) == 1
        assert len(pipeline.recorded_fills) == 1
        assert pipeline.recorded_fills[0]["side"] == "BUY"
        assert pipeline.recorded_fills[0]["price"] == 101.0
        assert pipeline.pending_count() == 0
    finally:
        pipeline.close()


def test_record_backtest_state_false_disables_recording_bridge_under_next_open() -> None:
    journal = InMemoryEventStore()
    pipeline = _build(
        journal=journal,
        record_backtest_state=False,
        execution=ExecutionKnobs(fill_reference="next_open"),
    )
    try:
        pipeline.register_strategy(_ReturningStrategy("returning"))
        pipeline.register_strategy(_RecordingOnlyStrategy("recording-only"))

        candles = [
            _candle(0, "100", "101", "99", "100"),
            _candle(1, "110", "111", "109", "110"),
            _candle(2, "120", "121", "119", "120"),
        ]
        for candle in candles:
            pipeline.step(candle)

        assert pipeline._claimed_signal_ids == set()
        assert pipeline._bridged_signal_refs == []
        assert pipeline._bridge_pending == {}

        placed = [ev for ev in journal.replay("*") if isinstance(ev, OrderPlaced)]
        assert [ev.order.strategy_id for ev in placed] == ["returning"]
    finally:
        pipeline.close()


class _ScriptedRecordingStrategy(_RecordingOnlyStrategy):
    """Appends the scripted ``(side, qty, metadata)`` signal of each bar, returns None."""

    def __init__(self, *script: tuple[OrderSide, str, dict[str, Any]]) -> None:
        super().__init__("scripted-recording")
        self._script = script

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        del context
        if self._bar < len(self._script):
            side, qty, metadata = self._script[self._bar]
            self._signals.append(Signal(
                instrument=candle.instrument,
                direction=side,
                strength=1.0,
                quantity=Quantity(value=Decimal(qty)),
                reason=f"rec-{self._bar}",
                timestamp=candle.timestamp,
                metadata=metadata,
            ))
        self._bar += 1
        return None


def _run_scripted(*script: tuple[OrderSide, str, dict[str, Any]]) -> list[dict[str, Any]]:
    pipeline = _build(allow_short=True)
    try:
        pipeline.register_strategy(_ScriptedRecordingStrategy(*script))
        for bar in range(4):
            pipeline.step(_candle(bar, "100", "101", "99", "100"))
        return pipeline.recorded_fills
    finally:
        pipeline.close()


def test_recorded_exit_is_clamped_to_what_is_held() -> None:
    fills = _run_scripted((OrderSide.BUY, "10", {}), (OrderSide.SELL, "50", {}))

    assert [f["qty"] for f in fills] == [10.0, 10.0]


def test_recorded_reduce_only_exit_while_flat_does_nothing() -> None:
    assert _run_scripted((OrderSide.SELL, "5", {"reduce_only": True})) == []
