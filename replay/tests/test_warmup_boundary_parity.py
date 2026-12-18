"""Task 3: warmup boundary parity across Pipeline, ReactiveStrategyEngine, and ReplayRun."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from tradex_application.backtest_runs import BacktestTape
from tradex_application.pipeline import (
    ExecutionKnobs,
    Guards,
    ListEventSource,
    build_pipeline,
)
from tradex_domain.clocks import SimClock
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Depth, Quote
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import Signal, StrategySpec
from tradex_domain.value_objects import Money, OrderId, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_replay.drivers import ReplayRun, run_backtest
from tradex_strategy.core.buy_and_hold import BuyAndHoldStrategy

_INST = Equity.of("NSE", "WARM")
_T0 = datetime(2026, 2, 1, 9, 15, tzinfo=UTC)
_OPENING_CASH = Money(amount=Decimal("100000"))
_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _candle(i: int, open_p: float, close_p: float | None = None) -> Candle:
    c = open_p if close_p is None else close_p
    hi = max(open_p, c)
    lo = min(open_p, c)
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(Decimal(str(open_p))),
            high=Price(Decimal(str(hi))),
            low=Price(Decimal(str(lo))),
            close=Price(Decimal(str(c))),
        ),
        volume=Quantity(Decimal("1000")),
        timestamp=_T0 + timedelta(minutes=i),
    )


def _quote(i: int, ltp: float) -> Quote:
    return Quote(
        instrument=_INST,
        ltp=Price(Decimal(str(ltp))),
        timestamp=_T0 + timedelta(minutes=i),
    )


def _depth(i: int, bid: float, ask: float) -> Depth:
    return Depth(
        instrument=_INST,
        bids=((Price(Decimal(str(bid))), Quantity(Decimal("100"))),),
        asks=((Price(Decimal(str(ask))), Quantity(Decimal("100"))),),
        timestamp=_T0 + timedelta(minutes=i),
    )


def _fill(i: int, price: float, qty: str = "5") -> Fill:
    return Fill(
        fill_id=f"warmup-fill-{i}",
        order_id=OrderId(value=f"warmup-order-{i}"),
        instrument=_INST,
        side=OrderSide.BUY,
        quantity=Quantity(Decimal(qty)),
        price=Price(Decimal(str(price))),
        timestamp=_T0 + timedelta(minutes=i),
        strategy_id="bah",
    )


def _build_test_pipeline(
    *,
    fill_reference: str = "next_open",
    strategies: list[Any] = (),
) -> Any:
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="warmup-test"),
        risk=_LIMITS,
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
        limits=_LIMITS,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=_OPENING_CASH,
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs(fill_reference=fill_reference),
        strategies=strategies,
        allow_short=True,
    )


class _CountingBarStrategy:
    """Records context.bar_count and emits BUY/SELL strictly in active bars."""

    strategy_id = "counting-bar"
    version = "1.0.0"

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self.bar_counts: list[int] = []
        self._seen = 0

    @property
    def instruments(self) -> list[Any]:
        return [_INST.instrument_id]

    def reset_after_warmup(self) -> None:
        self._seen = 0
        self.bar_counts.clear()

    def on_start(self, context: Any) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        return None

    def on_depth(self, context: Any, depth: Any) -> None:
        return None

    def on_fill(self, context: Any, fill: Any) -> None:
        return None

    def on_event(self, event: Any) -> None:
        return None

    def on_bar(self, context: Any, bar: Candle) -> Signal | None:
        idx = self._seen
        self._seen += 1
        self.bar_counts.append(context.bar_count)
        if idx == 0:
            sig = Signal(
                instrument=_INST,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal("10")),
                timestamp=bar.timestamp,
            )
            self.signals.append(sig)
            return sig
        if idx == 2:
            sig = Signal(
                instrument=_INST,
                direction=OrderSide.SELL,
                strength=1.0,
                reason="exit",
                quantity=Quantity(Decimal("10")),
                timestamp=bar.timestamp,
            )
            self.signals.append(sig)
            return sig
        return None


@pytest.mark.parametrize("fill_reference", ["next_open", "signal_close"])
def test_quote_and_fill_events_during_warmup_emit_zero_orders(
    fill_reference: str,
) -> None:
    """Warmup Quote/Fill/Candle events leave zero orders, fills, or bar counts."""
    strategy = BuyAndHoldStrategy("bah", _INST)
    counter = _CountingBarStrategy()
    pipeline = _build_test_pipeline(
        fill_reference=fill_reference,
        strategies=[strategy, counter],
    )
    try:
        warmup_events = [
            _quote(0, 100.0),
            _candle(1, 101.0),
            _quote(2, 102.0),
            _fill(3, 102.0),
            _quote(4, 103.0),
        ]
        for ev in warmup_events:
            pipeline.step(ev, warmup=True)

        assert pipeline.cache.all_orders() == []
        assert pipeline.recorded_fill_objects == []
        assert pipeline.recorded_fills == []
        assert pipeline.cache.all_positions() == []
        assert pipeline.engine.cash_snapshot().cash == _OPENING_CASH.amount
        assert pipeline.pending_count() == 0

        # Simulate a stray pending entry left during warmup; end_warmup must clear it.
        pipeline.strategy_engine._pending.setdefault(_INST.instrument_id, []).append(
            {"strategy_id": "bah", "deferred_at_bar": 1, "release_at_bar": 2}
        )
        pipeline.end_warmup()

        assert pipeline.strategy_engine._bar_count == 0
        assert pipeline.strategy_engine._bar_count_by_instrument == {}
        assert pipeline._bar_count_by_instrument == {}
        assert pipeline.strategy_engine.pending_snapshot() == ()
        assert pipeline.pending_count() == 0

        # First active bar sees bar_count == 1 (counting restarted at 0 post-warmup).
        pipeline.step(_candle(5, 110.0))
        assert counter.bar_counts == [1]

        # Post-warmup quote executes normally.
        pipeline.step(_quote(6, 111.0))
        if fill_reference == "next_open":
            pipeline.step(_candle(7, 112.0))

        assert len(pipeline.recorded_fill_objects) >= 1
    finally:
        pipeline.close()


@pytest.mark.parametrize("fill_reference", ["next_open", "signal_close"])
def test_depth_events_during_warmup_emit_zero_orders(fill_reference: str) -> None:
    """Warmup Depth events must be gated identically to Quote events."""

    class _DepthOrderStrategy:
        strategy_id = "depth-warmup"
        version = "1.0.0"

        def __init__(self) -> None:
            self.signals: list[Signal] = []

        @property
        def instruments(self) -> list[Any]:
            return [_INST.instrument_id]

        def on_bar(self, context: Any, bar: Candle) -> None:
            return None

        def on_quote(self, context: Any, quote: Any) -> None:
            return None

        def on_fill(self, context: Any, fill: Any) -> None:
            return None

        def on_depth(self, context: Any, depth: Depth) -> Signal | None:
            sig = Signal(
                instrument=_INST,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="depth-entry",
                quantity=Quantity(Decimal("5")),
                timestamp=depth.timestamp or _T0,
            )
            self.signals.append(sig)
            return sig

    pipeline = _build_test_pipeline(
        fill_reference=fill_reference,
        strategies=[_DepthOrderStrategy()],
    )
    try:
        pipeline.step(_depth(0, 99.5, 100.5), warmup=True)
        pipeline.step(_candle(1, 100.0), warmup=True)

        assert pipeline.cache.all_orders() == []
        assert pipeline.recorded_fill_objects == []
        assert pipeline.pending_count() == 0
        assert pipeline.engine.cash_snapshot().cash == _OPENING_CASH.amount

        pipeline.end_warmup()
        pipeline.step(_depth(2, 100.5, 101.5))
        if fill_reference == "next_open":
            pipeline.step(_candle(3, 102.0))
        assert len(pipeline.recorded_fill_objects) == 1
    finally:
        pipeline.close()


def _fill_signature(fills: list[Fill]) -> list[tuple[Any, ...]]:
    return [
        (f.timestamp, str(f.side.value), f.quantity.value, f.price.value)
        for f in fills
    ]


def test_replay_run_respects_warmup_count_identically_to_backtest() -> None:
    """ReplayRun honors BacktestTape.warmup_count on play, step, and seek."""
    warmup = [_candle(0, 50.0), _candle(1, 55.0), _candle(2, 60.0)]
    window = [
        _candle(3, 100.0),
        _candle(4, 105.0),
        _candle(5, 110.0),
        _candle(6, 115.0),
        _candle(7, 120.0),
    ]
    tape = BacktestTape(warmup + window, warmup_count=len(warmup))

    def make_pipeline_with_strategy() -> tuple[Any, _CountingBarStrategy]:
        strat = _CountingBarStrategy()
        pipe = _build_test_pipeline(fill_reference="next_open", strategies=[strat])
        return pipe, strat

    bt_pipe, bt_strat = make_pipeline_with_strategy()
    bt_result = run_backtest(bt_pipe, bt_strat, tape)
    bt_cash = bt_pipe.engine.cash_snapshot().cash
    bt_sig = _fill_signature(bt_result.fill_records)
    assert len(bt_sig) == 2
    assert bt_strat.bar_counts == [1, 2, 3, 4, 5]
    assert bt_sig[0][3] == Decimal("105.0")  # active bar 0 signal fills at active bar 1 open
    assert bt_sig[1][3] == Decimal("115.0")  # active bar 2 signal fills at active bar 3 open

    # play()
    play_run = ReplayRun(
        "replay-warmup-play",
        pipeline_factory=lambda: make_pipeline_with_strategy()[0],
        events=tape,
    )
    play_run.play()
    assert _fill_signature(play_run.pipeline.recorded_fill_objects) == bt_sig
    assert play_run.pipeline.engine.cash_snapshot().cash == bt_cash
    play_run.pipeline.close()

    # step() one event at a time
    step_run = ReplayRun(
        "replay-warmup-step",
        pipeline_factory=lambda: make_pipeline_with_strategy()[0],
        events=tape,
    )
    for _ in range(len(warmup)):
        assert step_run.step() is True
        assert step_run.pipeline.recorded_fill_objects == []
        assert step_run.pipeline.engine.cash_snapshot().cash == _OPENING_CASH.amount
    assert step_run.pipeline.strategy_engine._bar_count == 0
    while step_run.step():
        pass
    assert _fill_signature(step_run.pipeline.recorded_fill_objects) == bt_sig
    assert step_run.pipeline.engine.cash_snapshot().cash == bt_cash
    step_run.pipeline.close()

    # seek() into warmup, then mid-window, then end of tape, then finish from warmup seek
    seek_run = ReplayRun(
        "replay-warmup-seek",
        pipeline_factory=lambda: make_pipeline_with_strategy()[0],
        events=tape,
    )
    seek_run.play()
    seek_run.seek(warmup[1].timestamp)
    assert seek_run.cursor == 2
    assert seek_run.pipeline.recorded_fill_objects == []
    assert seek_run.pipeline.engine.cash_snapshot().cash == _OPENING_CASH.amount

    seek_run.play()
    assert _fill_signature(seek_run.pipeline.recorded_fill_objects) == bt_sig
    assert seek_run.pipeline.engine.cash_snapshot().cash == bt_cash

    seek_run.seek(window[1].timestamp)
    assert seek_run.cursor == len(warmup) + 2
    assert _fill_signature(seek_run.pipeline.recorded_fill_objects) == bt_sig[:1]
    seek_run.pipeline.close()
