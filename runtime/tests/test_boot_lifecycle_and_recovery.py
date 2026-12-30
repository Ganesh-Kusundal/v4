"""Task 5 tests: boot config fidelity, pipeline lifecycle, and restart hydration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tradex_application.pipeline import Pipeline
from tradex_brokers.paper import PaperBroker
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain.clocks import LiveClock
from tradex_domain.constants import BOOK_MATCHING
from tradex_domain.enums import (
    ExchangeId,
    Mode,
    OrderSide,
    OrderStatus,
    OrderType,
    ProductType,
    TimeInForce,
)
from tradex_domain.events import CashAccountInitialized, OrderFilled, OrderPlaced
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.market import Candle, Quote
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import BrokerFillSource
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.live_fill_bridge import LiveFillBridge
from tradex_runtime.startup import boot

from trading.tests.risk_support import permissive_risk

_INSTRUMENT = Equity.of(ExchangeId.NSE, "RELIANCE")
_IST = timezone(timedelta(hours=5, minutes=30))
_SESSION_START = datetime(2026, 9, 24, 9, 15, tzinfo=_IST)
_MARKET_NOW = (_SESSION_START + timedelta(hours=1)).astimezone(UTC)


def _paper_clock() -> datetime:
    return _MARKET_NOW


def _paper_cfg(
    tmp_path: Path,
    *,
    execution: ExecutionConfig | None = None,
    feed_instruments: tuple[Equity, ...] = (),
) -> AppConfig:
    return AppConfig(
        mode=Mode.PAPER,
        risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
        execution=execution or ExecutionConfig(),
        feed_instruments=feed_instruments,
    )


def _quote(minute_offset: int, price: Decimal = Decimal("100")) -> Quote:
    return Quote(
        instrument=_INSTRUMENT,
        ltp=Price(value=price),
        volume=Quantity(value=Decimal("100")),
        timestamp=(_SESSION_START + timedelta(minutes=minute_offset)).astimezone(UTC),
    )


class _NoopStrategy:
    def __init__(self, strategy_id: str = "task5-strat") -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self.bars: list[Any] = []

    def on_bar(self, ctx: Any, candle: Any) -> None:
        self.bars.append(candle)

    def on_quote(self, ctx: Any, quote: Any) -> None:
        return None

    def on_depth(self, ctx: Any, depth: Any) -> None:
        return None

    def on_fill(self, ctx: Any, fill: Any) -> None:
        return None


class _AckBroker:
    owns_position_projection = False

    def submit_order(self, request: OrderRequest) -> str:
        return "broker-ack-1"

    def cancel_order(self, order_id: OrderId) -> None:
        return None


class _OrderStream:
    def __init__(self) -> None:
        self._handler: Any = None

    def subscribe_orders(self, handler: Any) -> Any:
        self._handler = handler
        return SimpleNamespace(dispose=lambda: None)

    def emit(self, order: Order) -> None:
        assert self._handler is not None
        self._handler(order)


def test_boot_honors_fees_enabled_false(tmp_path: Path) -> None:
    cfg = _paper_cfg(tmp_path, execution=ExecutionConfig(fees_enabled=False))
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=False,
    )
    try:
        session.bus.publish(_quote(60, Decimal("100")))
        receipt = session.engine.submit(
            OrderRequest(
                instrument=_INSTRUMENT,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("10")),
                price=Price(value=Decimal("100")),
                time_in_force=TimeInForce.DAY,
                product_type=ProductType.INTRADAY,
                correlation_id=CorrelationId(value="cid-zero-fee"),
                reference_timestamp=_MARKET_NOW,
            )
        )
        assert receipt.status == OrderStatus.FILLED
        assert session.engine.cache.all_positions()[0].quantity.value == Decimal("10")
        assert session.engine.cash_snapshot().total_fees == Decimal("0")
        assert session.pipeline.fees.missing_product_type_count == 0
    finally:
        session.stop()


def test_session_stop_closes_pipeline_and_disposes_strategy_engine(tmp_path: Path) -> None:
    cfg = _paper_cfg(tmp_path, feed_instruments=(_INSTRUMENT,))
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=True,
    )
    strategy = _NoopStrategy()
    session.strategy_engine.register(strategy)

    events: list[str] = []
    orig_close = session.pipeline.close
    orig_dispose = session.bus.dispose

    def _wrapped_close() -> None:
        events.append("pipeline.close")
        orig_close()

    def _wrapped_dispose() -> None:
        events.append("bus.dispose")
        orig_dispose()

    session.pipeline.close = _wrapped_close  # type: ignore[method-assign]
    session.bus.dispose = _wrapped_dispose  # type: ignore[method-assign]

    session.stop()

    assert events.index("pipeline.close") < events.index("bus.dispose")
    assert len(session.strategy_engine.strategies) == 0


def test_live_fill_bridge_hydrates_recovered_open_orders_and_prunes_on_fill() -> None:
    bus = ReactiveBus()
    engine = ExecutionEngine(bus, BrokerFillSource(_AckBroker()))
    stream = _OrderStream()
    active_cid = CorrelationId(value="cid-restart-open")
    active_oid = OrderId(value="eng-restart-open")
    closed_cid = CorrelationId(value="cid-restart-closed")
    closed_oid = OrderId(value="eng-restart-closed")

    engine.cache.update_order(
        Order(
            order_id=active_oid,
            instrument=_INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("2500")),
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.ACK,
            correlation_id=active_cid,
            filled_quantity=Quantity(value=Decimal("0")),
        )
    )
    engine.cache.update_order(
        Order(
            order_id=closed_oid,
            instrument=_INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("5")),
            price=Price(value=Decimal("2500")),
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.FILLED,
            correlation_id=closed_cid,
            filled_quantity=Quantity(value=Decimal("5")),
        )
    )

    bridge = LiveFillBridge(bus, engine, stream.subscribe_orders)
    filled_events: list[OrderFilled] = []
    bus.of_type(OrderFilled).subscribe(filled_events.append)
    try:
        hydrated = bridge.hydrate_from_orders(engine.cache.all_orders())
        assert hydrated == 1
        assert bridge.order_index[active_cid] == active_oid.value
        assert closed_cid not in bridge.order_index

        stream.emit(
            Order(
                order_id=OrderId(value="broker-order-99"),
                instrument=_INSTRUMENT,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("10")),
                price=Price(value=Decimal("2500")),
                time_in_force=TimeInForce.DAY,
                status=OrderStatus.FILLED,
                correlation_id=active_cid,
                filled_quantity=Quantity(value=Decimal("10")),
            )
        )

        assert len(filled_events) == 1
        assert filled_events[0].fill.order_id == active_oid
        assert active_cid not in bridge.order_index
    finally:
        bridge.close()
        engine.shutdown()


def test_boot_paper_disables_backtest_state_and_forwards_execution_knobs(tmp_path: Path) -> None:
    exec_cfg = ExecutionConfig(fill_reference="signal_close", pending_max_age_bars=7)
    cfg = _paper_cfg(tmp_path, execution=exec_cfg)
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=False,
    )
    try:
        assert session.pipeline._record_backtest_state is False
        assert session.pipeline.execution_knobs.fill_reference == "signal_close"
        assert session.pipeline.execution_knobs.pending_max_age_bars == 7
    finally:
        session.stop()


def test_boot_paper_forwards_extra_execution_knob_fields(tmp_path: Path) -> None:
    extended_exec = SimpleNamespace(
        fees_enabled=True,
        slippage_bps=None,
        fill_reference="next_open",
        fill_path="slippage_model",
        book_spread_bps=Decimal("5"),
        auto_register_examples=False,
        pending_max_age_bars=4,
        strategy_ids=(),
        fill_delay_bars=2,
        stop_gap_bps=Decimal("15"),
        execution_policy="optimistic",
        partial_fills=True,
    )
    cfg = AppConfig(
        mode=Mode.PAPER,
        risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
        execution=extended_exec,  # type: ignore[arg-type]
    )
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=False,
    )
    try:
        knobs = session.pipeline.execution_knobs
        assert knobs.fill_reference == "next_open"
        assert knobs.pending_max_age_bars == 4
        assert knobs.fill_delay_bars == 2
        assert knobs.stop_gap_bps == Decimal("15")
        assert knobs.execution_policy == "optimistic"
        assert knobs.partial_fills is True
    finally:
        session.stop()


def test_boot_paper_recovers_protective_brackets_from_event_store(tmp_path: Path) -> None:
    db_path = tmp_path / "orders.db"
    store = SQLiteEventStore(str(db_path))
    order = Order(
        order_id=OrderId(value="ord-bracket-1"),
        instrument=_INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
        strategy_id="strat-1",
        correlation_id=CorrelationId(value="cid-bracket-1"),
        stop_loss_price=Price(value=Decimal("95")),
        target_price=Price(value=Decimal("110")),
    )
    fill = Fill(
        order_id=OrderId(value="ord-bracket-1"),
        instrument=_INSTRUMENT,
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        timestamp=_MARKET_NOW,
        fill_id="fill-bracket-1",
        strategy_id="strat-1",
        correlation_id=CorrelationId(value="cid-bracket-1"),
    )
    store.append(CashAccountInitialized(amount=Decimal("100000")))
    store.append(OrderPlaced(order=order))
    store.append(OrderFilled(fill=fill))
    store.close()

    cfg = _paper_cfg(tmp_path)
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=False,
    )
    try:
        protection = session.pipeline.protection
        assert protection is not None
        key = ("strat-1", _INSTRUMENT.instrument_id)
        lots = protection._active_brackets.get(key, [])
        assert len(lots) == 1
        assert lots[0].stop == Decimal("95")
        assert lots[0].target == Decimal("110")
        assert lots[0].quantity.value == Decimal("10")
    finally:
        session.stop()


def test_boot_paper_book_matching_works_with_default_live_clock(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(LiveClock, "now", lambda self: _MARKET_NOW)
    cfg = _paper_cfg(tmp_path, execution=ExecutionConfig(fill_path=BOOK_MATCHING))
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        wire_strategies=False,
    )
    try:
        session.bus.publish(_quote(60, Decimal("100")))
        receipt = session.engine.submit(
            OrderRequest(
                instrument=_INSTRUMENT,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("5")),
                price=Price(value=Decimal("100")),
                time_in_force=TimeInForce.DAY,
                product_type=ProductType.INTRADAY,
                correlation_id=CorrelationId(value="cid-book-live-clock"),
                reference_timestamp=_MARKET_NOW,
            )
        )
        assert receipt.status == OrderStatus.FILLED
        assert session.engine.cache.all_positions()[0].quantity.value == Decimal("5")
    finally:
        session.stop()


def test_boot_routes_bar_aggregator_closed_candles_via_push_candle_once(
    tmp_path: Path, monkeypatch
) -> None:
    pushed: list[Candle] = []
    recorded_frames: list[Any] = []
    orig_push = Pipeline.push_candle
    orig_record = FeedRecoveryCoordinator.record_closed_bar

    def _spy_push(self: Pipeline, candle: Candle) -> list[Any]:
        pushed.append(candle)
        return orig_push(self, candle)

    def _spy_record(self: FeedRecoveryCoordinator, frame: Any) -> None:
        recorded_frames.append(frame)
        return orig_record(self, frame)

    monkeypatch.setattr(Pipeline, "push_candle", _spy_push)
    monkeypatch.setattr(FeedRecoveryCoordinator, "record_closed_bar", _spy_record)

    cfg = _paper_cfg(tmp_path, feed_instruments=(_INSTRUMENT,))
    session = boot(
        cfg,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=True,
    )
    strategy = _NoopStrategy()
    session.strategy_engine.register(strategy)
    bus_candles: list[Candle] = []
    session.bus.of_type(Candle).subscribe(bus_candles.append)
    try:
        session.bus.publish(_quote(0, Decimal("100")))
        session.bus.publish(_quote(1, Decimal("101")))
        session.bus.publish(_quote(2, Decimal("102")))

        assert len(pushed) == 2
        assert len(bus_candles) == 2
        assert len(strategy.bars) == 2
        closed_frames = [f for f in recorded_frames if getattr(f, "closed", False)]
        assert len(closed_frames) == 2
    finally:
        session.stop()


def test_boot_tail_hydrates_live_fill_bridge_from_recovered_orders(
    tmp_path: Path, monkeypatch
) -> None:
    """In Live mode, recovered active orders in engine.cache hydrate LiveFillBridge."""
    db_path = tmp_path / "orders.db"
    store = SQLiteEventStore(str(db_path))
    cid = CorrelationId(value="cid-live-restart-1")
    oid = OrderId(value="eng-live-restart-1")
    store.append(CashAccountInitialized(amount=Decimal("100000")))
    store.append(
        OrderPlaced(
            order=Order(
                order_id=oid,
                instrument=_INSTRUMENT,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("5")),
                price=Price(value=Decimal("100")),
                time_in_force=TimeInForce.DAY,
                status=OrderStatus.ACK,
                correlation_id=cid,
                filled_quantity=Quantity(value=Decimal("0")),
            )
        )
    )
    store.close()

    from tradex_domain import BrokerId
    from tradex_runtime import startup

    stream = _OrderStream()

    class _FakeLiveBroker:
        provider = BrokerId.DHAN
        capabilities = PaperBroker().capabilities

        def connect(self) -> None:
            return None

        def verify_connection(self) -> bool:
            return True

        def get_account(self) -> Any:
            from tradex_domain.execution import Account
            from tradex_domain.value_objects import AccountId, Money

            return Account(account_id=AccountId("live"), balance=Money(amount=Decimal("100000")))

        def get_orderbook(self) -> list[Order]:
            return []

        def get_positions(self) -> list[Any]:
            return []

        def stream_backend(self) -> _OrderStream:
            return stream

        def submit_order(self, request: OrderRequest) -> str:
            return "dhan-1"

        def cancel_order(self, order_id: OrderId) -> None:
            return None

        def close(self) -> None:
            return None

    cfg = AppConfig(
        mode=Mode.LIVE,
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        risk=permissive_risk(),
        persistence=PersistenceConfig(path=str(db_path)),
        execution=ExecutionConfig(strategy_ids=("test_strategy",)),
    )
    monkeypatch.setattr(
        startup, "_run_startup_reconciliation", lambda broker, engine, session=None: False
    )
    session = boot(
        cfg,
        broker=_FakeLiveBroker(),
        cold_start_feed=False,
        wire_strategies=True,
    )
    try:
        assert session._fill_bridge is not None
        assert session._fill_bridge.order_index[cid] == oid.value
    finally:
        session.stop()


def test_push_candle_serializes_with_thread_safe_bus_without_deadlock(
    tmp_path: Path, monkeypatch
) -> None:
    """Feed bus.publish(Quote) and concurrent push_candle()/flush() never overlap in step()."""
    import threading
    import time

    from tradex_domain.enums import Timeframe
    from tradex_domain.market import OHLC
    from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

    bus = ThreadSafeReactiveBus()
    cfg = _paper_cfg(tmp_path, feed_instruments=(_INSTRUMENT,))
    session = boot(
        cfg,
        bus=bus,
        broker=PaperBroker(starting_cash=Decimal("100000"), clock=_paper_clock),
        paper_clock=_paper_clock,
        wire_strategies=True,
    )
    strategy = _NoopStrategy()
    session.strategy_engine.register(strategy)

    # Seed open bucket 0 on the feed path (does not close or call step yet).
    bus.publish(_quote(0, Decimal("100")))

    state_lock = threading.Lock()
    active = 0
    max_active = 0
    first_in_step = threading.Event()
    errors: list[BaseException] = []
    orig_step = session.pipeline.step

    def _tracked_step(event: Any, *, warmup: bool = False) -> list[Any]:
        nonlocal active, max_active
        with state_lock:
            active += 1
            if active > max_active:
                max_active = active
            is_first = not first_in_step.is_set()
        if is_first:
            first_in_step.set()
            time.sleep(0.08)
        try:
            return orig_step(event, warmup=warmup)
        finally:
            with state_lock:
                active -= 1

    monkeypatch.setattr(session.pipeline, "step", _tracked_step)

    flush_candle = Candle(
        instrument=_INSTRUMENT,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal("101")),
            high=Price(value=Decimal("102")),
            low=Price(value=Decimal("100")),
            close=Price(value=Decimal("101")),
        ),
        volume=Quantity(value=Decimal("50")),
        timestamp=(_SESSION_START + timedelta(minutes=2)).astimezone(UTC),
    )

    def _feed_worker() -> None:
        try:
            # Closing quote for bucket 0 triggers
            # bus._lock -> bar_aggregator -> push_candle -> step.
            bus.publish(_quote(1, Decimal("101")))
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    def _flush_worker() -> None:
        try:
            assert first_in_step.wait(timeout=2.0)
            session.pipeline.push_candle(flush_candle)
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    t_feed = threading.Thread(target=_feed_worker, name="test-feed")
    t_flush = threading.Thread(target=_flush_worker, name="test-flush")
    try:
        t_feed.start()
        t_flush.start()
        t_feed.join(timeout=5.0)
        t_flush.join(timeout=5.0)
        assert not t_feed.is_alive(), "feed thread deadlocked"
        assert not t_flush.is_alive(), "flush thread deadlocked"
        assert errors == []
        assert max_active == 1, f"Pipeline.step overlapped across threads (max_active={max_active})"
        assert len(strategy.bars) == 2
    finally:
        session.stop()
