"""Task 4: capability-driven, strategy-scoped, recoverable ProtectiveExitModel."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from tradex_application.pipeline import ExecutionKnobs, Guards, ListEventSource, build_pipeline
from tradex_domain import OHLC, Candle, OrderSide, OrderStatus, OrderType, Timeframe
from tradex_domain.clocks import SimClock
from tradex_domain.events import OrderCancelled, OrderFilled, OrderPlaced, OrderRejected
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import CorrelationId, Money, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    BrokerFillSource,
    PaperFillSource,
    ProtectiveExitModel,
    SimulatedFillSource,
)
from tradex_execution.recovery import InMemoryEventStore, recover_trading_cache
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.paper_book_fill_source import PaperBookFillSource

IST = ZoneInfo("Asia/Kolkata")
INST = Equity.of("NSE", "RELIANCE")
T1 = datetime(2026, 9, 1, 10, 0, tzinfo=IST)
T2 = datetime(2026, 9, 1, 10, 5, tzinfo=IST)
T3 = datetime(2026, 9, 1, 10, 10, tzinfo=IST)

_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _p(value: float | str | Decimal) -> Price:
    return Price(value=Decimal(str(value)))


def _q(value: float | str | Decimal) -> Quantity:
    return Quantity(value=Decimal(str(value)))


def _candle(ts: datetime, o: float, h: float, low: float, c: float) -> Candle:
    return Candle(
        instrument=INST,
        timeframe=Timeframe.M5,
        ohlc=OHLC(open=_p(o), high=_p(h), low=_p(low), close=_p(c)),
        volume=_q("1000"),
        timestamp=ts,
    )


def _plan() -> PlanSpec:
    return PlanSpec(
        universe=("NSE:RELIANCE",),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="t"),
        risk=_LIMITS,
        sizing={},
        fill_model="simulated",
    )


def _build_test_pipeline(fill_source: object, clock: SimClock | None = None):
    return build_pipeline(
        plan=_plan(),
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=clock or SimClock(T1),
        fill_source=fill_source,  # type: ignore[arg-type]
        journal=InMemoryEventStore(),
        limits=_LIMITS,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=Decimal("1000000")),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs.backtest(),
    )


def test_fill_source_bracket_capability_flags_and_pipeline_gating() -> None:
    assert SimulatedFillSource.manages_brackets_on_venue is False
    assert PaperFillSource.manages_brackets_on_venue is False
    assert PaperBookFillSource.manages_brackets_on_venue is False
    assert BrokerFillSource.manages_brackets_on_venue is True

    paper_pipe = _build_test_pipeline(PaperFillSource(clock=SimClock(T1)))
    try:
        assert paper_pipe.protection is not None
    finally:
        paper_pipe.close()

    broker_stub = SimpleNamespace(
        owns_position_projection=False,
        trading_cache=None,
    )
    broker_pipe = _build_test_pipeline(BrokerFillSource(broker_stub))  # type: ignore[arg-type]
    try:
        assert broker_pipe.protection is None
    finally:
        broker_pipe.close()


def test_paper_book_fill_source_gets_protective_exit_model_in_pipeline() -> None:
    clock = SimClock(T1)
    fill_source = PaperBookFillSource(spread_bps=Decimal("0"), clock=clock.now)
    pipe = _build_test_pipeline(fill_source, clock=clock)
    try:
        assert pipe.protection is not None
        pipe.engine.submit(
            OrderRequest(
                instrument=INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=_q("10"),
                price=_p("100"),
                stop_loss_price=_p("95"),
                target_price=_p("110"),
                strategy_id="strat_book",
                reference_timestamp=T1,
                correlation_id=CorrelationId(value="book-entry-1"),
            )
        )
        assert len(pipe.recorded_fill_objects) == 1
        assert pipe.recorded_fill_objects[0].strategy_id == "strat_book"

        pipe.step(_candle(T2, 100, 101, 94, 96))

        assert len(pipe.recorded_fill_objects) == 2
        exit_fill = pipe.recorded_fill_objects[1]
        assert exit_fill.side is OrderSide.SELL
        assert exit_fill.strategy_id == "strat_book"
        pos = pipe.cache.get_position(INST)
        assert pos is None or pos.quantity.value == Decimal("0")
    finally:
        pipe.close()


def test_two_strategies_same_instrument_brackets_stay_isolated_and_attributed() -> None:
    clock = SimClock(T1)
    pipe = _build_test_pipeline(SimulatedFillSource(clock=clock), clock=clock)
    try:
        pipe.engine.submit(
            OrderRequest(
                instrument=INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=_q("10"),
                price=_p("100"),
                stop_loss_price=_p("95"),
                target_price=_p("115"),
                strategy_id="strat_a",
                reference_timestamp=T1,
                correlation_id=CorrelationId(value="entry-a"),
            )
        )
        pipe.engine.submit(
            OrderRequest(
                instrument=INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=_q("5"),
                price=_p("100"),
                stop_loss_price=_p("90"),
                target_price=_p("120"),
                trailing_jump=_p("5"),
                strategy_id="strat_b",
                reference_timestamp=T1,
                correlation_id=CorrelationId(value="entry-b"),
            )
        )

        # Bar hits strat_a stop (low=94 <= 95) without hitting strat_b stop (90).
        # Bar high=106 must ratchet strat_b trailing stop from 90 to 101.
        pipe.step(_candle(T2, 100, 106, 94, 96))

        exits = [f for f in pipe.recorded_fill_objects if f.side is OrderSide.SELL]
        assert len(exits) == 1
        assert exits[0].strategy_id == "strat_a"
        assert exits[0].quantity.value == Decimal("10")

        assert pipe.protection is not None
        assert ("strat_a", INST.instrument_id) not in pipe.protection._active_brackets
        strat_b_lots = pipe.protection._active_brackets[("strat_b", INST.instrument_id)]
        assert len(strat_b_lots) == 1
        assert strat_b_lots[0].strategy_id == "strat_b"
        assert strat_b_lots[0].stop == Decimal("101")

        # Next bar dips to 100, piercing strat_b's ratcheted stop of 101.
        pipe.step(_candle(T3, 102, 103, 100, 101))
        exits = [f for f in pipe.recorded_fill_objects if f.side is OrderSide.SELL]
        assert len(exits) == 2
        assert exits[1].strategy_id == "strat_b"
        assert exits[1].quantity.value == Decimal("5")
    finally:
        pipe.close()


def test_rebase_bracket_updates_every_strategy_and_preserves_strategy_id() -> None:
    bus = ReactiveBus()
    cache = TradingCache()
    engine = ExecutionEngine(bus, SimulatedFillSource(clock=SimClock(T1)), cache=cache)
    model = ProtectiveExitModel(
        engine=engine,
        cache=cache,
        clock=SimClock(T1),
        execution_policy="stress",
        stop_gap_bps=Decimal("25"),
        partial_fills=False,
    )
    for sid, stop, target, trail in (
        ("strat_a", "90", "120", "4"),
        ("strat_b", "80", "140", None),
    ):
        oid = OrderId(value=f"o-{sid}")
        order = Order(
            order_id=oid,
            instrument=INST,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=_q("10"),
            price=_p("100"),
            time_in_force=OrderRequest(
                instrument=INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=_q("10"),
            ).time_in_force,
            status=OrderStatus.ACK,
            stop_loss_price=_p(stop),
            target_price=_p(target),
            trailing_jump=_p(trail) if trail is not None else None,
            strategy_id=sid,
        )
        model.on_placed(OrderPlaced(order=order, timestamp=T1))
        fill = Fill(
            order_id=oid,
            instrument=INST,
            side=OrderSide.BUY,
            quantity=_q("10"),
            price=_p("100"),
            timestamp=T1,
            strategy_id=sid,
        )
        model.on_fill(fill, prune_flat_cache=False)

    model.rebase_bracket(INST.instrument_id, Decimal("2"))
    lot_a = model._active_brackets[("strat_a", INST.instrument_id)][0]
    lot_b = model._active_brackets[("strat_b", INST.instrument_id)][0]
    assert lot_a.strategy_id == "strat_a"
    assert lot_a.quantity.value == Decimal("20")
    assert lot_a.stop == Decimal("45")
    assert lot_a.target == Decimal("60")
    assert lot_a.trailing_jump == Decimal("2")
    assert lot_b.strategy_id == "strat_b"
    assert lot_b.quantity.value == Decimal("20")
    assert lot_b.stop == Decimal("40")
    assert lot_b.target == Decimal("70")


def test_protective_exit_model_recovers_open_brackets_from_journal_events(tmp_path: Path) -> None:
    db_path = tmp_path / "journal.db"
    store = SQLiteEventStore(db_path)
    try:
        oid = OrderId(value="ord-rec-1")
        cid = CorrelationId(value="cid-rec-1")
        order = Order(
            order_id=oid,
            instrument=INST,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=_q("10"),
            price=_p("100"),
            time_in_force=OrderRequest(
                instrument=INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=_q("10"),
            ).time_in_force,
            status=OrderStatus.ACK,
            correlation_id=cid,
            stop_loss_price=_p("95"),
            target_price=_p("110"),
            strategy_id="strat_rec",
        )
        fill = Fill(
            order_id=oid,
            instrument=INST,
            side=OrderSide.BUY,
            quantity=_q("10"),
            price=_p("100"),
            timestamp=T1,
            correlation_id=cid,
            strategy_id="strat_rec",
        )
        store.append(OrderPlaced(order=order, correlation_id=cid, timestamp=T1))
        store.append(OrderFilled(fill=fill, correlation_id=cid, timestamp=T1))

        # Fresh restart: new cache, bus, engine, and ProtectiveExitModel.
        bus = ReactiveBus()
        cache = TradingCache()
        recover_trading_cache(store, cache)
        submitted: list[OrderRequest] = []

        class _StubEngine:
            def submit(self, req: OrderRequest):
                submitted.append(req)
                return SimpleNamespace(order_id=OrderId(value="exit-rec-1"))

        model = ProtectiveExitModel(
            engine=_StubEngine(),
            cache=cache,
            clock=SimClock(T2),
            execution_policy="stress",
            stop_gap_bps=Decimal("25"),
            partial_fills=False,
        )
        recovered = model.recover_from_events(store.replay("*"))
        assert recovered == 1

        model.maybe_exit(_candle(T2, 100, 101, 94, 96))
        assert len(submitted) == 1
        assert submitted[0].side is OrderSide.SELL
        assert submitted[0].strategy_id == "strat_rec"
        assert submitted[0].quantity.value == Decimal("10")
        assert submitted[0].stop_loss_price is not None
        assert submitted[0].stop_loss_price.value == Decimal("95")
    finally:
        store.close()


def test_order_legs_kept_on_partial_fill_and_pruned_on_terminal_events() -> None:
    cache = TradingCache()
    model = ProtectiveExitModel(
        engine=SimpleNamespace(submit=lambda req: SimpleNamespace(order_id=OrderId(value="e"))),
        cache=cache,
        clock=SimClock(T1),
        execution_policy="stress",
        stop_gap_bps=Decimal("25"),
        partial_fills=True,
    )
    tif = OrderRequest(
        instrument=INST, side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=_q("10"),
    ).time_in_force

    # 1. Partial fill keeps legs; completing fill prunes legs.
    o1 = Order(
        order_id=OrderId(value="o1"),
        instrument=INST,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=_q("10"),
        price=_p("100"),
        time_in_force=tif,
        status=OrderStatus.PARTIALLY_FILLED,
        filled_quantity=_q("4"),
        stop_loss_price=_p("95"),
        strategy_id="s1",
    )
    cache.update_order(o1)
    model.on_placed(OrderPlaced(order=o1, timestamp=T1))
    model.on_fill(
        Fill(
            order_id=o1.order_id, instrument=INST, side=OrderSide.BUY,
            quantity=_q("4"), price=_p("100"), timestamp=T1, strategy_id="s1",
        ),
        prune_flat_cache=False,
    )
    assert "o1" in model._order_legs

    o1_done = o1.transition_to(OrderStatus.FILLED, filled_quantity=_q("10"))
    cache.update_order(o1_done)
    model.on_fill(
        Fill(
            order_id=o1.order_id, instrument=INST, side=OrderSide.BUY,
            quantity=_q("6"), price=_p("100"), timestamp=T1, strategy_id="s1",
        ),
        prune_flat_cache=False,
    )
    assert "o1" not in model._order_legs

    # 2. Cancelled order prunes legs while keeping already-filled lot.
    o2 = Order(
        order_id=OrderId(value="o2"),
        instrument=INST,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=_q("10"),
        price=_p("100"),
        time_in_force=tif,
        status=OrderStatus.PARTIALLY_FILLED,
        filled_quantity=_q("3"),
        stop_loss_price=_p("94"),
        strategy_id="s2",
    )
    cache.update_order(o2)
    model.on_placed(OrderPlaced(order=o2, timestamp=T1))
    model.on_fill(
        Fill(
            order_id=o2.order_id, instrument=INST, side=OrderSide.BUY,
            quantity=_q("3"), price=_p("100"), timestamp=T1, strategy_id="s2",
        ),
        prune_flat_cache=False,
    )
    model.on_cancelled(OrderCancelled(order=o2.transition_to(OrderStatus.CANCELLED), timestamp=T2))
    assert "o2" not in model._order_legs
    assert len(model._active_brackets[("s2", INST.instrument_id)]) == 1

    # 3. Rejected order prunes legs without removing unrelated pending exits.
    o3 = Order(
        order_id=OrderId(value="o3"),
        instrument=INST,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=_q("5"),
        price=_p("100"),
        time_in_force=tif,
        status=OrderStatus.REJECTED,
        stop_loss_price=_p("93"),
        strategy_id="s3",
    )
    model.on_placed(OrderPlaced(order=o3, timestamp=T1))
    model._pending["keep-me"] = {"order_id": "exit-1"}
    model.restore(CorrelationId(value="keep-me"), o3)
    assert "o3" not in model._order_legs
    assert "keep-me" in model._pending


def test_per_strategy_position_cap_prevents_cross_strategy_overexit() -> None:
    clock = SimClock(T1)
    pipe = _build_test_pipeline(SimulatedFillSource(clock=clock), clock=clock)
    try:
        # strat_a buys 10 (bracketed), strat_b buys 5 (bracketed),
        # strat_a then submits a bracketed SELL 6 (net strat_a = +4, account = +9).
        pipe.engine.submit(
            OrderRequest(
                instrument=INST, side=OrderSide.BUY, order_type=OrderType.MARKET,
                quantity=_q("10"), price=_p("100"), stop_loss_price=_p("95"),
                target_price=_p("115"), strategy_id="strat_a", reference_timestamp=T1,
            )
        )
        pipe.engine.submit(
            OrderRequest(
                instrument=INST, side=OrderSide.BUY, order_type=OrderType.MARKET,
                quantity=_q("5"), price=_p("100"), stop_loss_price=_p("85"),
                target_price=_p("120"), strategy_id="strat_b", reference_timestamp=T1,
            )
        )
        pipe.engine.submit(
            OrderRequest(
                instrument=INST, side=OrderSide.SELL, order_type=OrderType.MARKET,
                quantity=_q("6"), price=_p("100"), stop_loss_price=_p("110"),
                target_price=_p("80"), strategy_id="strat_a", reference_timestamp=T1,
            )
        )

        # Trigger strat_a's BUY stop (95); strat_a must exit only 4 (its net), not 9.
        pipe.step(_candle(T2, 100, 101, 94, 96))

        protective_exits = [
            o for o in pipe.cache.all_orders() if o.tag == ProtectiveExitModel.EXIT_TAG
        ]
        assert len(protective_exits) == 1
        assert protective_exits[0].strategy_id == "strat_a"
        assert protective_exits[0].quantity.value == Decimal("4")
    finally:
        pipe.close()
