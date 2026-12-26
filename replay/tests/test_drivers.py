"""W3A T2/T3/T8/T10: drivers over the one pipeline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from tradex_application.pipeline import (
    ExecutionKnobs,
    Guards,
    ListEventSource,
    build_pipeline,
)
from tradex_domain.clocks import SimClock
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import Signal, StrategySpec
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_replay.backtest import BacktestEngine
from tradex_replay.drivers import ReplayRun
from tradex_strategy.artifacts import ExperimentManifest

_INST = Equity.of("NSE", "TEST")
_T0 = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _candle(i: int, price: float) -> Candle:
    p = Price(Decimal(str(price)))
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(Decimal("1000")),
        timestamp=_T0 + timedelta(minutes=i),
    )


class _Scripted:
    """Recording-only strategy: BUY 10 with a bracket on bar 0, SELL on bar 5."""

    strategy_id = "scripted"
    version = "1.0.0"

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self._bars = 0

    @property
    def instruments(self):
        return [_INST.instrument_id]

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

    def on_bar(self, context: Any, bar: Candle) -> None:
        index = self._bars
        self._bars += 1
        if index == 0:
            self.signals.append(Signal(
                instrument=_INST, direction=OrderSide.BUY, strength=1.0,
                reason="entry", quantity=Quantity(Decimal("10")),
                metadata={"stop_loss_price": 90.0, "target_price": 130.0},
                timestamp=bar.timestamp,
            ))
        elif index == 5:
            self.signals.append(Signal(
                instrument=_INST, direction=OrderSide.SELL, strength=1.0,
                reason="exit", quantity=Quantity(Decimal("10")),
                metadata={}, timestamp=bar.timestamp,
            ))
        return None


def _candles() -> list[Candle]:
    # Flat at 100, then a gap to 80 through the 90 stop on bar 4.
    return [_candle(i, p) for i, p in enumerate([100, 100, 100, 100, 80, 80, 80])]


def _journal_signature(events: list[Any]) -> list[tuple[Any, ...]]:
    sig: list[tuple[Any, ...]] = []
    for e in events:
        fill = getattr(e, "fill", None)
        order = getattr(e, "order", None)
        if fill is not None:
            sig.append((
                type(e).__name__, str(fill.side.value), str(fill.quantity.value),
                str(fill.price.value),
            ))
        elif order is not None:
            sig.append((
                type(e).__name__, str(order.side.value), str(order.quantity.value),
                str(order.price.value) if order.price else None,
                str(order.stop_loss_price.value) if order.stop_loss_price else None,
                str(order.target_price.value) if order.target_price else None,
                str(order.status.value),
            ))
        else:
            sig.append((type(e).__name__,))
    return sig


def _paper_pipeline(journal: InMemoryEventStore) -> Any:
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="scripted"),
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
        journal=journal,
        limits=_LIMITS,
        guards=Guards.memory(),
        on_handler_error="count_and_continue",
        opening_cash=Money(amount=Decimal("100000")),
        cash_source=lambda: Decimal("100000"),
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs.backtest(),
        allow_short=True,
    )


def test_backtest_and_paper_same_journal_on_golden_day() -> None:
    """T10: backtest and paper (backtest fill model) journal identically."""
    candles = _candles()

    bt_journal = InMemoryEventStore()
    bt_result = BacktestEngine(journal=bt_journal).run(_Scripted(), list(candles))
    assert bt_result.num_trades >= 2

    paper_journal = InMemoryEventStore()
    paper = _paper_pipeline(paper_journal)
    strategy = _Scripted()
    paper.register_strategy(strategy)
    for candle in candles:
        paper.step(candle)
    paper.close()

    assert _journal_signature(list(bt_journal.replay("*"))) == _journal_signature(
        list(paper_journal.replay("*"))
    )
    assert [
        (str(f.side.value), f.quantity.value, f.price.value)
        for f in paper.recorded_fill_objects
    ] == [
        (str(f.side.value), f.quantity.value, f.price.value)
        for f in bt_result.fill_records
    ]


def _replay_factory() -> Any:
    def factory() -> Any:
        strategy = _Scripted()
        journal = InMemoryEventStore()
        plan = PlanSpec(
            universe=(str(_INST.instrument_id),),
            screen=None,
            scan=None,
            strategy=StrategySpec(id="scripted"),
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
            journal=journal,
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
            strategies=[strategy],
            allow_short=True,
        )

    return factory


def test_replay_equals_backtest_on_stored_bars() -> None:
    """T3: ReplayRun over stored bars journals the same fills as backtest."""
    candles = _candles()
    bt = BacktestEngine().run(_Scripted(), list(candles))

    run = ReplayRun(
        "replay-1",
        pipeline_factory=_replay_factory(),
        events=list(candles),
    )
    run.play()
    replay_fills = [
        (str(f.side.value), f.quantity.value, f.price.value)
        for f in run.pipeline.recorded_fill_objects
    ]
    assert replay_fills == [
        (str(f.side.value), f.quantity.value, f.price.value) for f in bt.fill_records
    ]
    run.pipeline.close()


def test_replay_seek_refolds_from_snapshot() -> None:
    candles = _candles()
    run = ReplayRun(
        "replay-seek",
        pipeline_factory=_replay_factory(),
        events=list(candles),
    )
    run.play()
    run.seek(_T0 + timedelta(minutes=2))
    assert run.cursor == 3
    assert len(run.pipeline.recorded_fill_objects) == 1  # entry fill at bar 1
    run.pipeline.close()


class _FeeBlindRiskManager:
    """Risk gate blind to fees, so the ledger floor (notional + fee) is what
    refuses the fill — the cash-atomicity rig from trading replay tests."""

    def __init__(self) -> None:
        from tradex_execution.risk import RiskManager

        self._inner = RiskManager()

    def bind_fee_quoter(self, quoter: object) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _ReturningOneShare:
    """Returns (not records) one BUY signal on bar 0: fills at bar 1's open."""

    strategy_id = "one-share"
    version = "1.0.0"

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self._bar = 0

    @property
    def instruments(self):
        return [_INST.instrument_id]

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

    def on_bar(self, context: Any, bar: Candle) -> Any:
        self._bar += 1
        if self._bar != 1:
            return None
        signal = Signal(
            instrument=_INST, direction=OrderSide.BUY, strength=1.0,
            quantity=Quantity(Decimal("1")), reason="bar1",
            timestamp=bar.timestamp,
        )
        self.signals.append(signal)
        return signal


def _failing_factory(on_handler_error: str) -> Any:
    """Pipeline whose bar-1 fill the 999.00 capital cannot pay for (fee tips
    it over) — the engine publishes ErrorOccurred and the pipeline records it."""

    def factory() -> Any:
        plan = PlanSpec(
            universe=(str(_INST.instrument_id),),
            screen=None,
            scan=None,
            strategy=StrategySpec(id="one-share"),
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
            on_handler_error=on_handler_error,
            opening_cash=Money(amount=Decimal("999")),
            cash_source=None,
            fees=FeeCalculator(),
            metrics=None,
            bus_threading="plain",
            corporate_actions=None,
            execution=ExecutionKnobs.backtest(),
            strategies=[_ReturningOneShare()],
            risk_manager=_FeeBlindRiskManager(),  # type: ignore[arg-type]
            allow_short=True,
        )

    return factory


def _failing_candles() -> list[Candle]:
    return [_candle(0, 100.0), _candle(1, 999.0), _candle(2, 500.0), _candle(3, 500.0)]


def test_replay_abort_policy_surfaces_pipeline_error() -> None:
    """Fix round: an abort-policy replay stops at the failing event and the
    error surfaces — it must not step on silently to the end of the tape."""
    import pytest

    run = ReplayRun(
        "replay-abort",
        pipeline_factory=_failing_factory("abort"),
        events=_failing_candles(),
    )
    with pytest.raises(ValueError, match="insufficient buying power"):
        run.play()
    # Stopped at the failing fill (bar 1 stepped, cursor just past it),
    # error recorded on the pipeline for inspection.
    assert run.cursor == 2
    assert run.pipeline.pipeline_errors
    run.pipeline.close()


def test_replay_count_and_continue_keeps_stepping() -> None:
    """Fix round: count_and_continue records the error and plays the whole
    tape — no raise, cursor at the end."""
    run = ReplayRun(
        "replay-continue",
        pipeline_factory=_failing_factory("count_and_continue"),
        events=_failing_candles(),
    )
    run.play()  # must not raise
    assert run.cursor == len(run._events)
    assert run.pipeline.pipeline_errors
    run.pipeline.close()


def _manifest() -> ExperimentManifest:
    return ExperimentManifest(
        experiment_id="t8-driver",
        dataset_hash="ds",
        universe_hash="u",
        feature_version="f1",
        label_definition="l",
        split_definition="s",
        parameters={"fast": 5},
        search_budget=1,
        random_seed=1,
        code_revision="t8",
        screen_spec_hash="spec-a",
        data_snapshot_id="lake-1",
        execution_model_version="fill-v1",
    )


class _MemoryRunStore:
    """The store calls run_backtest makes, kept in memory."""

    def __init__(self) -> None:
        self._hashes: list[str] = []
        self._results: dict[str, bytes] = {}

    def runs(self) -> list[str]:
        return self._hashes

    def create_run(self, manifest: Any) -> Any:
        self._hashes.append(manifest.manifest_hash)
        return SimpleNamespace(run_id=manifest.manifest_hash)

    def start_run(self, run_id: str) -> None:
        assert run_id in self._hashes

    def complete_run(self, run_id: str, result: bytes) -> None:
        self._results[run_id] = result

    def reusable_result(self, manifest_hash: str) -> Any:
        if manifest_hash in self._results:
            return SimpleNamespace(run_id=manifest_hash)
        return None

    def result_bytes(self, run_id: str) -> bytes:
        return self._results[run_id]


def test_run_backtest_writes_and_reuses_store_result() -> None:
    """T8: the driver writes the result store and reuses via reusable_result."""
    store = _MemoryRunStore()
    manifest = _manifest()
    candles = _candles()

    first = BacktestEngine(
        result_store=store, experiment_manifest=manifest,
    ).run(_Scripted(), list(candles))
    assert len(store.runs()) == 1

    second_strategy = _Scripted()
    second = BacktestEngine(
        result_store=store, experiment_manifest=manifest,
    ).run(second_strategy, list(candles))
    # Reused without re-running: no second run recorded, second strategy idle.
    assert len(store.runs()) == 1
    assert second_strategy.signals == []
    assert second.fills == first.fills
    assert second.fill_records == first.fill_records
