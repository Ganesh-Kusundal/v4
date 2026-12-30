"""True 4-mode end-to-end golden tape parity gate (Task 6).

Exercises the real production composition root (``startup.boot``) and the
single ``build_pipeline()`` site across all four execution modes — with NO
hand-constructed second ``ReactiveStrategyEngine`` — using the unmodified
``BracketBreakoutStrategy``.

Paths compared in ``test_four_modes_produce_identical_fills_with_brackets_and_warmup``:
  1. ``BacktestEngine``
  2. ``ReplayRun`` (with mid-run ``seek()`` + resume)
  3. ``startup.boot(Mode.PAPER, fill_path="slippage_model")`` via ``pipeline.push_candle()``
  4. ``startup.boot(Mode.PAPER, fill_path="book_matching", book_spread_bps=0)``
     via ``pipeline.push_candle()``
  5. ``startup.boot(Mode.LIVE)`` with deterministic mock broker filling at bar
     open & bracket legs via ``LiveFillBridge``
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tradex_application.pipeline import ExecutionKnobs, Guards, ListEventSource, build_pipeline
from tradex_brokers.paper import PaperBroker
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import OHLC, Candle, Equity, OrderSide, Signal, Timeframe
from tradex_domain.clocks import SimClock
from tradex_domain.constants import BOOK_MATCHING, SLIPPAGE_MODEL
from tradex_domain.enums import (
    BrokerId,
    ExchangeId,
    Mode,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from tradex_domain.events import OrderFilled
from tradex_domain.execution import Account, Order, OrderRequest
from tradex_domain.market import Quote
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import AccountId, Money, OrderId, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    SimulatedFillSource,
    protective_fill_price,
    protective_trigger,
)
from tradex_execution.recovery import InMemoryEventStore
from tradex_replay.backtest import BacktestEngine
from tradex_replay.drivers import ReplayRun
from tradex_replay.synthetic_ticks import SyntheticTickGenerator
from tradex_runtime import startup
from tradex_strategy.core.sizing import PositionSizer
from tradex_strategy.extensions.strategies.bracket_breakout import BracketBreakoutStrategy
from tradex_strategy.extensions.strategies.halftrend_momentum import HalfTrendMomentumStrategy
from trading.tests.risk_support import permissive_risk
from trading.tests.wave_tape import wave_sessions

_INSTRUMENT = Equity.of(ExchangeId.NSE, "RELIANCE")
_STRATEGY_ID = "bracket_breakout:RELIANCE"
_IST = timezone(timedelta(hours=5, minutes=30))
_SESSION_START = datetime(2026, 9, 24, 9, 15, tzinfo=_IST)
_INITIAL_CAPITAL = Decimal("100000")
_MAX_ORDER_VALUE = Decimal("100000")
_RISK_FRACTION = Decimal("0.01")
_WARMUP_BARS = 21


class _TapeWithWarmup(list[Candle]):
    """Candle list carrying ``warmup_count`` as expected by ``drivers.py``."""

    def __init__(self, candles: list[Candle], warmup_count: int) -> None:
        super().__init__(candles)
        self.warmup_count = warmup_count


def _candle(minute: int, open_: str, high: str, low: str, close: str, vol: str = "10000") -> Candle:
    return Candle(
        instrument=_INSTRUMENT,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal(open_)),
            high=Price(value=Decimal(high)),
            low=Price(value=Decimal(low)),
            close=Price(value=Decimal(close)),
        ),
        volume=Quantity(value=Decimal(vol)),
        timestamp=(_SESSION_START + timedelta(minutes=minute)).astimezone(UTC),
    )


def _quote(ts: datetime, ltp: Decimal) -> Quote:
    return Quote(
        instrument=_INSTRUMENT,
        ltp=Price(value=ltp),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
        exchange="NSE",
        provider="dhan",
    )


def _build_bracket_tape() -> _TapeWithWarmup:
    """Deterministic 1m tape: 21 warmup bars + entry + stop + re-entry + target."""
    bars: list[Candle] = [
        _candle(i, "100.00", "100.50", "99.50", "100.00")
        for i in range(_WARMUP_BARS)
    ]
    # Bar 21: close 101.00 > prior 20-bar high 100.50 -> BUY breakout_up
    # ATR = 1.00 -> risk = 1.50, stop = 99.50, target = 104.00
    bars.append(_candle(21, "100.00", "101.00", "100.00", "101.00"))
    # Bar 22: entry #1 fills at open 101.00 (no level touched)
    bars.append(_candle(22, "101.00", "101.50", "100.50", "101.20"))
    # Bar 23: low 99.00 pierces stop 99.50 -> stress stop-market exit fills at 99.00
    # Close 99.60 stays inside the prior 20-bar low (99.50) so a freshly rebuilt
    # post-restart strategy instance does not mistake this bar for a short breakout.
    bars.append(_candle(23, "101.00", "101.20", "99.00", "99.60"))
    # Bar 24: quiet bar post-stop (backstop sees flat position)
    bars.append(_candle(24, "99.50", "100.50", "99.20", "100.00"))
    # Bar 25: close 102.00 > prior 20-bar high 101.50 -> re-entry #2 BUY breakout_up
    bars.append(_candle(25, "100.50", "102.00", "100.50", "102.00"))
    # Bar 26: entry #2 fills at open 102.00 (no level touched)
    bars.append(_candle(26, "102.00", "102.50", "101.50", "102.20"))
    # Bar 27: high 108.00 pierces target -> limit exit fills at declared target
    bars.append(_candle(27, "102.50", "108.00", "102.00", "107.00"))
    # Bar 28: settle bar (below 108.00 so no third breakout)
    bars.append(_candle(28, "107.00", "107.50", "106.50", "107.00"))
    return _TapeWithWarmup(bars, warmup_count=_WARMUP_BARS)


def _bracket_strategy(strategy_id: str = _STRATEGY_ID) -> Any:
    return BracketBreakoutStrategy(strategy_id=strategy_id, instrument=_INSTRUMENT)


FillTuple = tuple[datetime, str, str, Decimal, Decimal, str | None]


@dataclass(frozen=True, slots=True)
class _ModeOutcome:
    fills: tuple[FillTuple, ...]
    positions: tuple[tuple[str, Decimal, Decimal, Decimal], ...]
    cash: Decimal


def _fill_tuple(fill: Any) -> FillTuple:
    return (
        fill.timestamp,
        str(fill.instrument.instrument_id),
        str(fill.side.value),
        fill.quantity.value,
        fill.price.value,
        fill.strategy_id,
    )


def _positions_snapshot(positions: list[Any]) -> tuple[tuple[str, Decimal, Decimal, Decimal], ...]:
    rows = [
        (
            str(p.instrument.instrument_id),
            p.quantity.value,
            p.avg_price.value,
            p.realized_pnl.amount,
        )
        for p in positions
        if p.quantity.value != 0
    ]
    return tuple(sorted(rows, key=lambda r: r[0]))


#: The fill policy every mode, and the mock venue, runs under.
_POLICY = "stress"


@dataclass(frozen=True)
class _PinnedExecution(ExecutionConfig):
    """Pins boot() to ``_POLICY``: it copies any knob-named attribute off the config."""

    execution_policy: str = field(default_factory=lambda: _POLICY)


def _run_backtest(
    tape: _TapeWithWarmup, make: Any = _bracket_strategy, *, tick_exits: bool = False
) -> _ModeOutcome:
    strategy = make()
    result = BacktestEngine(
        fee_calculator=FeeCalculator(),
        initial_capital=_INITIAL_CAPITAL,
        max_order_value=_MAX_ORDER_VALUE,
        risk_fraction=_RISK_FRACTION,
        tick_exits=tick_exits,
        execution_policy=_POLICY,
    ).run(strategy, tape)
    fills = tuple(_fill_tuple(f) for f in result.fill_records)
    positions = tuple(
        sorted(
            (
                (
                    p["instrument_id"],
                    Decimal(str(p["quantity"])),
                    Decimal(str(p["avg_price"])),
                    Decimal(str(p["realized_pnl"])),
                )
                for p in result.end_positions
                if Decimal(str(p["quantity"])) != 0
            ),
            key=lambda r: r[0],
        )
    )
    # All trades are closed at the end of the tape, so final equity == net cash.
    cash = Decimal(str(result.equity_curve[-1]))
    return _ModeOutcome(fills=fills, positions=positions, cash=cash)


def _make_replay_pipeline(
    strategy_id: str = _STRATEGY_ID, make: Any = _bracket_strategy, *, tick_exits: bool = False
):
    clock = SimClock()
    limits = RiskLimits(
        max_order_value=UNBOUNDED,
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    plan = PlanSpec(
        universe=(str(_INSTRUMENT.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id=strategy_id),
        risk=limits,
        sizing={},
        fill_model="simulated",
    )
    strategy = make(strategy_id)
    ledger: list[Any] = []
    sizer = PositionSizer(
        max_order_value=_MAX_ORDER_VALUE,
        risk_fraction=_RISK_FRACTION,
        equity=_INITIAL_CAPITAL,
        fallback_notional=_MAX_ORDER_VALUE,
        label="replay",
        cash_source=lambda: ledger[0].engine.cash_snapshot().cash if ledger else None,
    )
    pipeline = build_pipeline(
        plan=plan,
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=clock,
        fill_source=SimulatedFillSource(),
        journal=InMemoryEventStore(),
        limits=limits,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=_INITIAL_CAPITAL),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs.backtest(tick_exits=tick_exits, execution_policy=_POLICY),
        strategies=[strategy],
        sizer=sizer,
        allow_short=True,
    )
    ledger.append(pipeline)
    return pipeline


def _run_replay_with_seek(tape: _TapeWithWarmup, *, tick_exits: bool = False) -> _ModeOutcome:
    run = ReplayRun(
        "parity-replay",
        pipeline_factory=partial(_make_replay_pipeline, tick_exits=tick_exits),
        events=tape,
    )
    try:
        # Advance past entry #1 and stop #1 (bar 23), then seek back to bar 22
        # (open position mid-flight) and play through the end.
        while run.cursor <= 24 or len(run.pipeline.recorded_fills) < 2:
            assert run.step()
        run.seek(tape[22].timestamp)
        run.play()
        fills = tuple(
            _fill_tuple(f)
            for f in sorted(run.pipeline.recorded_fill_objects, key=lambda f: f.timestamp)
        )
        positions = _positions_snapshot(run.pipeline.cache.all_positions())
        cash = run.pipeline.engine.cash_snapshot().cash
        return _ModeOutcome(fills=fills, positions=positions, cash=cash)
    finally:
        run.pipeline.close()


def _parity_risk_config() -> Any:
    return permissive_risk(
        max_order_value=_MAX_ORDER_VALUE,
        max_position_value=Decimal("10000000"),
        max_orders_per_minute=1000,
        allow_short=True,
        risk_fraction=_RISK_FRACTION,
    )


def _drive_session_tape(
    session: Any,
    tape: _TapeWithWarmup,
    current_time: list[datetime],
    *,
    warmup: bool = True,
    start_idx: int = 0,
    end_idx: int | None = None,
    on_bar: Any = None,
) -> None:
    stop_idx = len(tape) if end_idx is None else end_idx
    for idx in range(start_idx, stop_idx):
        candle = tape[idx]
        current_time[0] = candle.timestamp
        if warmup and idx < tape.warmup_count:
            session.pipeline.step(candle, warmup=True)
            if idx + 1 == tape.warmup_count:
                session.pipeline.end_warmup()
            continue
        # Publish a clock-aligned quote at bar open so online RiskLimits
        # (require_fresh_marks=True) observes fresh marks in TradingCache.
        session.bus.publish(_quote(candle.timestamp, candle.ohlc.open.value))
        session.pipeline.push_candle(candle)
        if on_bar is not None:
            on_bar(candle)


def _drive_session_ticks(
    session: Any, tape: _TapeWithWarmup, current_time: list[datetime], on_tick: Any = None
) -> None:
    """Publish the tape's modelled ticks as quotes; the aggregator closes the bars."""
    for candle in tape[:tape.warmup_count]:
        current_time[0] = candle.timestamp
        session.pipeline.step(candle, warmup=True)
    session.pipeline.end_warmup()
    generator = SyntheticTickGenerator(None, method="ohlc")
    ticks = [q for candle in tape[tape.warmup_count:] for q in generator.iter_ticks(candle)]
    # A next-minute quote closes the final bar.
    ticks.append(_quote(tape[-1].timestamp + timedelta(minutes=1), tape[-1].ohlc.close.value))
    for quote in ticks:
        current_time[0] = quote.timestamp
        session.bus.publish(quote)
        if on_tick is not None:
            on_tick(Candle(
                instrument=quote.instrument,
                timeframe=Timeframe.M1,
                ohlc=OHLC(open=quote.ltp, high=quote.ltp, low=quote.ltp, close=quote.ltp),
                volume=quote.volume,
                timestamp=quote.timestamp,
            ))


def _run_paper_boot(
    tmp_path: Path,
    tape: _TapeWithWarmup,
    fill_path: str,
    make: Any = _bracket_strategy,
    *,
    tick_exits: bool = False,
) -> _ModeOutcome:
    db_path = tmp_path / f"paper-{fill_path}.db"
    current_time = [tape[0].timestamp]
    cfg = AppConfig(
        mode=Mode.PAPER,
        risk=_parity_risk_config(),
        persistence=PersistenceConfig(path=str(db_path)),
        execution=_PinnedExecution(
            fees_enabled=True,
            fill_path=fill_path,
            book_spread_bps=Decimal("0"),
            fill_reference="next_open",
            auto_register_examples=False,
            tick_exits=tick_exits,
        ),
        # Empty feed_instruments avoids wiring BarAggregator onto the bus while
        # driving completed candles directly via pipeline.push_candle() and
        # clock-aligned Quote marks via session.bus.publish(). With tick_exits
        # the session is driven by quotes alone and closes its own bars.
        feed_instruments=(_INSTRUMENT,) if tick_exits else (),
    )
    broker = PaperBroker(starting_cash=_INITIAL_CAPITAL, clock=lambda: current_time[0])
    session = startup.boot(
        cfg,
        broker=broker,
        paper_clock=lambda: current_time[0],
        wire_strategies=True,
    )
    fills: list[Any] = []
    session.bus.of_type(OrderFilled).subscribe(lambda ev: fills.append(ev.fill))
    try:
        session.pipeline.register_strategy(make())
        if tick_exits:
            _drive_session_ticks(session, tape, current_time)
        else:
            _drive_session_tape(session, tape, current_time, warmup=True)
        positions = _positions_snapshot(session.engine.cache.all_positions())
        cash = session.engine.cash_snapshot().cash
    finally:
        session.stop()
    return _ModeOutcome(
        fills=tuple(_fill_tuple(f) for f in sorted(fills, key=lambda f: f.timestamp)),
        positions=positions,
        cash=cash,
    )


class _DeterministicOrderStream:
    def __init__(self) -> None:
        self._handler: Any = None

    def subscribe_orders(self, handler: Any) -> Any:
        self._handler = handler
        return SimpleNamespace(dispose=lambda: None)

    def emit(self, order: Order) -> None:
        assert self._handler is not None
        self._handler(order)


class _DeterministicLiveBroker:
    """Mock live broker that fills entries at bar open and venue brackets via LiveFillBridge."""

    provider = BrokerId.DHAN
    owns_position_projection = False
    trading_cache = None

    def __init__(self, cash: Decimal, stream: _DeterministicOrderStream) -> None:
        self._cash = cash
        self._stream = stream
        self._seq = 0
        self._trade_seq = 0
        self._trades: list[dict[str, Any]] = []
        self._open_brackets: list[dict[str, Any]] = []
        self.capabilities = PaperBroker().capabilities

    def trade_book(self) -> list[dict[str, Any]]:
        return list(self._trades)

    def connect(self) -> None:
        return None

    def verify_connection(self) -> bool:
        return True

    def close(self) -> None:
        return None

    def get_account(self) -> Account:
        return Account(account_id=AccountId("live-mock"), balance=Money(amount=self._cash))

    def get_orderbook(self) -> list[Order]:
        return []

    def get_positions(self) -> list[Any]:
        return []

    def stream_backend(self) -> _DeterministicOrderStream:
        return self._stream

    def cancel_order(self, order_id: OrderId) -> None:
        return None

    def submit_order(self, request: OrderRequest) -> OrderId:
        self._seq += 1
        broker_oid = OrderId(value=f"mock-live-{self._seq}")
        # Defer emitting the order-stream fill until after ExecutionEngine
        # finishes publishing OrderPlaced and hydrating LiveFillBridge's index.
        self._pending_entry = (broker_oid, request)
        return broker_oid

    def submit_super_order(self, request: OrderRequest) -> OrderId:
        return self.submit_order(request)

    def cancel_super_order(self, order_id: OrderId) -> None:
        return None

    def flush_entry_fill(self, candle: Candle) -> None:
        pending = getattr(self, "_pending_entry", None)
        if pending is None:
            return
        self._pending_entry = None
        broker_oid, request = pending
        fill_price = candle.ohlc.open
        self._trade_seq += 1
        self._trades.append({
            "orderId": broker_oid.value,
            "tradeId": f"mock-trade-{self._trade_seq}",
            "tradedQuantity": str(request.quantity.value),
            "tradedPrice": str(fill_price.value),
            "time": candle.timestamp.isoformat(),
        })
        order = Order(
            order_id=broker_oid,
            instrument=request.instrument,
            side=request.side,
            order_type=request.order_type,
            quantity=request.quantity,
            price=fill_price,
            avg_price_traded=fill_price,
            time_in_force=request.time_in_force,
            status=OrderStatus.FILLED,
            correlation_id=request.correlation_id,
            filled_quantity=request.quantity,
            product_type=request.product_type,
            tag=request.tag,
            strategy_id=request.strategy_id,
            stop_loss_price=request.stop_loss_price,
            target_price=request.target_price,
        )
        self._stream.emit(order)
        if request.stop_loss_price is not None:
            self._open_brackets.append({
                "instrument": request.instrument,
                "side": request.side,
                "quantity": request.quantity,
                "stop": request.stop_loss_price.value,
                "target": request.target_price.value if request.target_price is not None else None,
                "strategy_id": request.strategy_id,
                "product_type": request.product_type,
            })

    def on_bar_brackets(self, candle: Candle) -> None:
        remaining: list[dict[str, Any]] = []
        for bracket in self._open_brackets:
            kind, level = protective_trigger(
                candle, bracket["side"], bracket["stop"], bracket["target"]
            )
            if kind is None or level is None:
                remaining.append(bracket)
                continue
            exit_price = protective_fill_price(
                _POLICY, kind, bracket["side"], level, candle, Decimal("25"),
                # the modelled tape opens each bar at second 0
                at_open=candle.timestamp.second == 0,
            )
            exit_side = OrderSide.SELL if bracket["side"] is OrderSide.BUY else OrderSide.BUY
            self._seq += 1
            exit_oid = OrderId(value=f"mock-live-exit-{self._seq}")
            self._trade_seq += 1
            self._trades.append({
                "orderId": exit_oid.value,
                "tradeId": f"mock-trade-{self._trade_seq}",
                "tradedQuantity": str(bracket["quantity"].value),
                "tradedPrice": str(exit_price),
                "time": candle.timestamp.isoformat(),
            })
            self._stream.emit(
                Order(
                    order_id=exit_oid,
                    instrument=bracket["instrument"],
                    side=exit_side,
                    order_type=OrderType.MARKET,
                    quantity=bracket["quantity"],
                    price=Price(value=exit_price),
                    avg_price_traded=Price(value=exit_price),
                    time_in_force=TimeInForce.DAY,
                    status=OrderStatus.FILLED,
                    filled_quantity=bracket["quantity"],
                    product_type=bracket["product_type"],
                    strategy_id=bracket["strategy_id"],
                )
            )
        self._open_brackets = remaining


def _run_live_boot(
    tmp_path: Path,
    tape: _TapeWithWarmup,
    monkeypatch: Any,
    strategy_id: str = "bracket_breakout",
    *,
    tick_exits: bool = False,
) -> _ModeOutcome:
    db_path = tmp_path / "live.db"
    current_time = [tape[0].timestamp]
    stream = _DeterministicOrderStream()
    broker = _DeterministicLiveBroker(_INITIAL_CAPITAL, stream)
    cfg = AppConfig(
        mode=Mode.LIVE,
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        live_orders_enabled=True,
        risk=_parity_risk_config(),
        persistence=PersistenceConfig(path=str(db_path)),
        execution=_PinnedExecution(
            fees_enabled=True,
            fill_reference="next_open",
            strategy_ids=(strategy_id,),
            tick_exits=tick_exits,
        ),
        feed_instruments=(_INSTRUMENT,),
    )
    monkeypatch.setattr(
        startup,
        "_run_startup_reconciliation",
        lambda _broker, _engine, session=None: False,
    )
    monkeypatch.setattr(
        startup,
        "_cold_start_feed",
        lambda _session, mf, _req, **_kw: startup._vacuous_ready(mf.supervisor),
    )
    session = startup.boot(
        cfg,
        broker=broker,
        paper_clock=lambda: current_time[0],
        cold_start_feed=True,
        wire_strategies=True,
    )
    fills: list[Any] = []
    session.bus.of_type(OrderFilled).subscribe(lambda ev: fills.append(ev.fill))
    try:
        if tick_exits:
            def _venue(tick: Candle) -> None:
                broker.flush_entry_fill(tick)
                broker.on_bar_brackets(tick)

            _drive_session_ticks(session, tape, current_time, on_tick=_venue)
        else:
            for idx in range(tape.warmup_count):
                candle = tape[idx]
                current_time[0] = candle.timestamp
                session.pipeline.step(candle, warmup=True)
            session.pipeline.end_warmup()
            for idx in range(tape.warmup_count, len(tape)):
                candle = tape[idx]
                # The first tick of bar `idx` closes bar `idx-1` in BarAggregator,
                # triggering push_candle(bar[idx-1]) and flushing any pending entry.
                current_time[0] = candle.timestamp
                session.bus.publish(_quote(candle.timestamp, candle.ohlc.open.value))
                if idx > tape.warmup_count:
                    prev = tape[idx - 1]
                    broker.flush_entry_fill(prev)
                    broker.on_bar_brackets(prev)
                for seconds, price in (
                    (15, candle.ohlc.high.value),
                    (30, candle.ohlc.low.value),
                    (45, candle.ohlc.close.value),
                ):
                    ts = candle.timestamp + timedelta(seconds=seconds)
                    current_time[0] = ts
                    session.bus.publish(_quote(ts, price))
            # Close the final bar with a sentinel next-minute open quote.
            last = tape[-1]
            end_ts = last.timestamp + timedelta(minutes=1)
            current_time[0] = end_ts
            session.bus.publish(_quote(end_ts, last.ohlc.close.value))
            broker.flush_entry_fill(last)
            broker.on_bar_brackets(last)
        positions = _positions_snapshot(session.engine.cache.all_positions())
        cash = session.engine.cash_snapshot().cash
    finally:
        session.stop()
    return _ModeOutcome(
        fills=tuple(_fill_tuple(f) for f in sorted(fills, key=lambda f: f.timestamp)),
        positions=positions,
        cash=cash,
    )


def _assert_modes_agree(
    bt: _ModeOutcome, replay: _ModeOutcome, others: dict[str, _ModeOutcome]
) -> None:
    runs = {"backtest": bt, "replay_with_seek": replay, **others}
    for name, outcome in runs.items():
        assert outcome.fills == bt.fills, (
            f"{name} fills diverged:\n  {name}={outcome.fills}\n  bt={bt.fills}"
        )
        assert outcome.positions == bt.positions, (
            f"{name} positions diverged: {outcome.positions} vs {bt.positions}"
        )
        # BacktestResult.equity_curve is list[float] (drivers.py), so compare
        # exact Decimal across replay/paper/live and within 1e-9 of float64 bt.
        if name != "backtest":
            assert outcome.cash == replay.cash, (
                f"{name} cash diverged from replay: {outcome.cash} vs {replay.cash}"
            )
        assert abs(outcome.cash - bt.cash) <= Decimal("1e-9"), (
            f"{name} cash diverged from backtest: {outcome.cash} vs {bt.cash}"
        )


@pytest.mark.parametrize("policy", ["stress", "ohlc"])
def test_four_modes_produce_identical_fills_with_brackets_and_warmup(
    tmp_path: Path, monkeypatch: Any, policy: str
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_POLICY", policy)
    tape = _build_bracket_tape()

    bt = _run_backtest(tape)
    replay = _run_replay_with_seek(tape)
    paper_slip = _run_paper_boot(tmp_path, tape, SLIPPAGE_MODEL)
    paper_book = _run_paper_boot(tmp_path, tape, BOOK_MATCHING)
    live = _run_live_boot(tmp_path, tape, monkeypatch)

    # Non-vacuousness: entry #1, stop #1, re-entry #2, target #2.
    assert len(bt.fills) == 4, f"expected 4 fills on reference backtest, got {bt.fills}"
    assert bt.positions == (), f"expected flat terminal book, got {bt.positions}"

    _assert_modes_agree(bt, replay, {
        "paper_slippage_model": paper_slip,
        "paper_book_matching": paper_book,
        "live_mock_broker": live,
    })


@pytest.mark.parametrize("policy", ["stress", "ohlc"])
def test_four_modes_fill_on_the_same_tick_with_tick_exits(
    tmp_path: Path, monkeypatch: Any, policy: str
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_POLICY", policy)
    tape = _build_bracket_tape()

    bt = _run_backtest(tape, tick_exits=True)
    _assert_modes_agree(bt, _run_replay_with_seek(tape, tick_exits=True), {
        "paper_slippage_model": _run_paper_boot(tmp_path, tape, SLIPPAGE_MODEL, tick_exits=True),
        "paper_book_matching": _run_paper_boot(tmp_path, tape, BOOK_MATCHING, tick_exits=True),
        "live_mock_broker": _run_live_boot(tmp_path, tape, monkeypatch, tick_exits=True),
    })

    # Bar 23 falls (open, high, low, close) and bar 27 rises (open, low, high,
    # close): each exit lands on the +40s tick that crossed, not on the +59s close.
    assert [(f[0], f[2], f[4]) for f in bt.fills] == [
        (tape[22].timestamp, "BUY", Decimal("101.00")),
        (tape[23].timestamp + timedelta(seconds=40), "SELL", Decimal("99.00")),
        (tape[26].timestamp, "BUY", Decimal("102.00")),
        (tape[27].timestamp + timedelta(seconds=40), "SELL", Decimal("105.53571428571429")),
    ]
    assert bt.positions == ()


def test_bracket_run_without_tick_exits_is_unchanged() -> None:
    """Values recorded from this run before ``tick_exits`` existed (078b60f4)."""
    tape = _build_bracket_tape()
    outcome = _run_backtest(tape)
    assert outcome.fills == tuple(
        (tape[bar].timestamp, "NSE:RELIANCE", side, Decimal(qty), Decimal(price), _STRATEGY_ID)
        for bar, side, qty, price in (
            (22, "BUY", "666", "101.00"),
            (23, "SELL", "666", "99.00"),
            (26, "BUY", "564", "102.00"),
            (27, "SELL", "564", "105.53571428571429"),
        )
    )
    assert outcome.positions == ()
    assert outcome.cash == Decimal("100524.12285714287")


def _halftrend_strategy(strategy_id: str = "halftrend_momentum:RELIANCE") -> Any:
    return HalfTrendMomentumStrategy(strategy_id=strategy_id, instrument=_INSTRUMENT)


def test_halftrend_momentum_fills_identically_in_every_mode(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Long, short and reversal, sized from an explicit quantity, with no bracket."""
    candles = [
        replace(c, timestamp=c.timestamp.replace(tzinfo=_IST).astimezone(UTC))
        for c in wave_sessions(_INSTRUMENT, days=3)
    ]
    tape = _TapeWithWarmup(candles, warmup_count=2 * 375)

    bt = _run_backtest(tape, _halftrend_strategy)
    assert {f[2] for f in bt.fills} == {"BUY", "SELL"}
    assert len(bt.fills) >= 6, f"the tape barely trades: {bt.fills}"
    assert bt.positions == ()

    replay = ReplayRun(
        "parity-replay",
        pipeline_factory=partial(
            _make_replay_pipeline, "halftrend_momentum:RELIANCE", _halftrend_strategy
        ),
        events=tape,
    )
    try:
        replay.play()
        replay_fills = tuple(
            _fill_tuple(f)
            for f in sorted(replay.pipeline.recorded_fill_objects, key=lambda f: f.timestamp)
        )
    finally:
        replay.pipeline.close()

    runs = {
        "replay": replay_fills,
        "paper_slippage_model": _run_paper_boot(
            tmp_path, tape, SLIPPAGE_MODEL, _halftrend_strategy
        ).fills,
        "paper_book_matching": _run_paper_boot(
            tmp_path, tape, BOOK_MATCHING, _halftrend_strategy
        ).fills,
        "live_mock_broker": _run_live_boot(
            tmp_path, tape, monkeypatch, "halftrend_momentum"
        ).fills,
    }
    for name, fills in runs.items():
        assert fills == bt.fills, f"{name} fills diverged:\n  {name}={fills}\n  bt={bt.fills}"


def test_paper_restart_preserves_open_bracket_parity_with_backtest(tmp_path: Path) -> None:
    tape = _build_bracket_tape()
    bt = _run_backtest(tape)

    db_path = tmp_path / "paper-restart.db"
    current_time = [tape[0].timestamp]

    def _boot_paper() -> Any:
        cfg = AppConfig(
            mode=Mode.PAPER,
            risk=_parity_risk_config(),
            persistence=PersistenceConfig(path=str(db_path)),
            execution=_PinnedExecution(
                fees_enabled=True,
                fill_path=SLIPPAGE_MODEL,
                fill_reference="next_open",
                auto_register_examples=False,
            ),
            feed_instruments=(),
        )
        broker = PaperBroker(starting_cash=_INITIAL_CAPITAL, clock=lambda: current_time[0])
        return startup.boot(
            cfg,
            broker=broker,
            paper_clock=lambda: current_time[0],
            wire_strategies=True,
        )

    all_fills: list[Any] = []

    # Leg 1: run through bar 22 so entry #1 fills and its bracket is open, then stop.
    s1 = _boot_paper()
    s1.bus.of_type(OrderFilled).subscribe(lambda ev: all_fills.append(ev.fill))
    try:
        strat1 = BracketBreakoutStrategy(strategy_id=_STRATEGY_ID, instrument=_INSTRUMENT)
        s1.pipeline.register_strategy(strat1)
        _drive_session_tape(s1, tape, current_time, warmup=True, start_idx=0, end_idx=23)
        assert len(all_fills) == 1, "expected entry #1 fill before restart"
        assert s1.pipeline.protection is not None
        assert len(s1.pipeline.protection._active_brackets) == 1
    finally:
        s1.stop()

    # Leg 2: reboot on the exact same SQLite DB; replay bar history with warmup=True
    # solely to prime strategy rolling bars while recovered open bracket stays live.
    s2 = _boot_paper()
    s2.bus.of_type(OrderFilled).subscribe(lambda ev: all_fills.append(ev.fill))
    try:
        assert s2.pipeline.protection is not None
        key = (_STRATEGY_ID, _INSTRUMENT.instrument_id)
        assert len(s2.pipeline.protection._active_brackets.get(key, [])) == 1

        strat2 = BracketBreakoutStrategy(strategy_id=_STRATEGY_ID, instrument=_INSTRUMENT)
        s2.pipeline.register_strategy(strat2)
        for candle in tape[:23]:
            current_time[0] = candle.timestamp
            s2.pipeline.step(candle, warmup=True)
        s2.pipeline.end_warmup()

        _drive_session_tape(s2, tape, current_time, warmup=False, start_idx=23, end_idx=len(tape))
        positions = _positions_snapshot(s2.engine.cache.all_positions())
        cash = s2.engine.cash_snapshot().cash
    finally:
        s2.stop()

    fills = tuple(_fill_tuple(f) for f in sorted(all_fills, key=lambda f: f.timestamp))
    assert fills == bt.fills
    assert positions == bt.positions
    assert abs(cash - bt.cash) <= Decimal("1e-9")


class _IndicatorProbeStrategy:
    """Minimal multi-strategy probe that records SMA views and emits one bracket entry."""

    def __init__(self, strategy_id: str, entry_bar: int, qty: str) -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self.instruments = [_INSTRUMENT.instrument_id]
        self._entry_bar = entry_bar
        self._qty = Decimal(qty)
        self._seen = 0
        self.signals: list[Signal] = []
        self.sma_by_ts: dict[datetime, Any] = {}

    @property
    def spec(self) -> StrategySpec:
        return StrategySpec(
            id=self.strategy_id,
            required_indicators=("sma:5",),
            warmup_bars=5,
            timeframes=(Timeframe.M1,),
        )

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        self._seen += 1
        view = getattr(context, "analytics", None)
        if view is not None:
            values = view.indicator("sma", period=5).get("value", [])
            self.sma_by_ts[candle.timestamp] = values[-1] if values else None
        if candle.timestamp == _SESSION_START.astimezone(UTC) + timedelta(minutes=self._entry_bar):
            close = candle.ohlc.close.value
            sig = Signal(
                instrument=_INSTRUMENT,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=self._qty),
                reason=f"{self.strategy_id}_entry",
                metadata={
                    "stop_loss_price": float(close - Decimal("2")),
                    "target_price": float(close + Decimal("3")),
                },
                timestamp=candle.timestamp,
            )
            self.signals.append(sig)
            return sig
        return None

    def on_quote(self, context: Any, quote: Quote) -> None:
        return None

    def on_depth(self, context: Any, depth: Any) -> None:
        return None

    def on_fill(self, context: Any, fill: Any) -> None:
        return None


def test_multi_strategy_pause_resume_and_bracket_isolation_parity(tmp_path: Path) -> None:
    bars = [
        _candle(0, "100.00", "100.50", "99.50", "100.00"),
        _candle(1, "100.00", "100.50", "99.50", "100.00"),
        _candle(2, "100.00", "100.50", "99.50", "100.00"),
        _candle(3, "100.00", "100.50", "99.50", "100.00"),
        _candle(4, "100.00", "101.00", "99.50", "101.00"),  # strat A enters (fills @ 5 open = 101)
        _candle(5, "101.00", "102.00", "100.50", "102.00"),  # strat B enters (fills @ 6 open = 102)
        _candle(6, "102.00", "102.50", "101.50", "102.00"),  # strat A paused here (bars 6..7)
        _candle(7, "102.00", "102.50", "98.50", "99.00"),  # pierces A's stop (99) & B's stop (100)
        _candle(8, "99.00", "100.00", "98.50", "99.50"),  # strat A resumed before bar 8
    ]
    tape = _TapeWithWarmup(bars, warmup_count=0)
    current_time = [bars[0].timestamp]

    def _run(
        pause_a: bool,
    ) -> tuple[list[FillTuple], dict[datetime, Any], dict[datetime, Any], dict[str, Decimal]]:
        db_name = f"multi-{'paused' if pause_a else 'ref'}.db"
        cfg = AppConfig(
            mode=Mode.PAPER,
            risk=_parity_risk_config(),
            persistence=PersistenceConfig(path=str(tmp_path / db_name)),
            execution=ExecutionConfig(
                fees_enabled=True,
                fill_path=SLIPPAGE_MODEL,
                fill_reference="next_open",
                auto_register_examples=False,
            ),
            feed_instruments=(),
        )
        broker = PaperBroker(starting_cash=_INITIAL_CAPITAL, clock=lambda: current_time[0])
        session = startup.boot(
            cfg,
            broker=broker,
            paper_clock=lambda: current_time[0],
            wire_strategies=True,
        )
        fills: list[Any] = []
        session.bus.of_type(OrderFilled).subscribe(lambda ev: fills.append(ev.fill))
        try:
            strat_a = _IndicatorProbeStrategy("strat_a", entry_bar=4, qty="5")
            strat_b = _IndicatorProbeStrategy("strat_b", entry_bar=5, qty="3")
            session.pipeline.register_strategy(strat_a)
            session.pipeline.register_strategy(strat_b)
            for idx, candle in enumerate(tape):
                current_time[0] = candle.timestamp
                if pause_a and idx == 6:
                    session.strategy_engine.pause_strategy("strat_a")
                if pause_a and idx == 8:
                    session.strategy_engine.resume_strategy("strat_a")
                session.bus.publish(_quote(candle.timestamp, candle.ohlc.open.value))
                session.pipeline.push_candle(candle)
            pos_by_strat: dict[str, Decimal] = {}
            for f in fills:
                signed = f.quantity.value if f.side is OrderSide.BUY else -f.quantity.value
                key = str(f.strategy_id)
                pos_by_strat[key] = pos_by_strat.get(key, Decimal("0")) + signed
            ordered_fills = sorted(fills, key=lambda f: (f.timestamp, str(f.strategy_id)))
            return (
                [_fill_tuple(f) for f in ordered_fills],
                strat_a.sma_by_ts,
                strat_b.sma_by_ts,
                pos_by_strat,
            )
        finally:
            session.stop()

    ref_fills, ref_sma_a, ref_sma_b, ref_pos = _run(pause_a=False)
    paused_fills, paused_sma_a, paused_sma_b, paused_pos = _run(pause_a=True)

    # Zero indicator drift after resume and throughout for the unpaused strategy.
    assert paused_sma_b == ref_sma_b
    assert bars[6].timestamp not in paused_sma_a
    assert bars[7].timestamp not in paused_sma_a
    assert paused_sma_a[bars[8].timestamp] == ref_sma_a[bars[8].timestamp]

    # Exact per-strategy fill and bracket isolation (A paused does not alter A's or B's bracket).
    assert paused_fills == ref_fills
    assert paused_pos == {"strat_a": Decimal("0"), "strat_b": Decimal("0")}
    assert paused_pos == ref_pos


class _TrailingIndicatorProbeStrategy:
    """Probe with SMA indicator and trailing-stop bracket entry for quote-driven parity."""

    def __init__(
        self,
        strategy_id: str,
        entry_bar: int,
        qty: str,
        *,
        trace: list[str] | None = None,
    ) -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self.instruments = [_INSTRUMENT.instrument_id]
        self._entry_bar = entry_bar
        self._qty = Decimal(qty)
        self._trace = trace
        self._seen = 0
        self.signals: list[Signal] = []
        self.sma_by_ts: dict[datetime, Any] = {}

    @property
    def spec(self) -> StrategySpec:
        return StrategySpec(
            id=self.strategy_id,
            required_indicators=("sma:5",),
            warmup_bars=5,
            timeframes=(Timeframe.M1,),
        )

    def on_bar(self, context: Any, candle: Candle) -> Signal | None:
        idx = self._seen
        self._seen += 1
        if self._trace is not None:
            self._trace.append(f"on_bar:{idx}")
        view = getattr(context, "analytics", None)
        if view is not None:
            values = view.indicator("sma", period=5).get("value", [])
            self.sma_by_ts[candle.timestamp] = values[-1] if values else None
        if idx == self._entry_bar:
            close = candle.ohlc.close.value
            sig = Signal(
                instrument=_INSTRUMENT,
                direction=OrderSide.BUY,
                strength=1.0,
                quantity=Quantity(value=self._qty),
                reason="trailing_entry",
                metadata={
                    "stop_loss_price": float(close - Decimal("3")),
                    "target_price": float(close + Decimal("20")),
                    "trailing_jump": 3.0,
                },
                timestamp=candle.timestamp,
            )
            self.signals.append(sig)
            return sig
        return None

    def on_quote(self, context: Any, quote: Quote) -> None:
        return None

    def on_depth(self, context: Any, depth: Any) -> None:
        return None

    def on_fill(self, context: Any, fill: Any) -> None:
        return None


def test_quote_driven_paper_bar_aggregator_matches_backtest_with_single_ingest_and_trailing_stop(
    tmp_path: Path,
) -> None:
    bars = [
        _candle(0, "100.00", "100.50", "99.50", "100.00"),
        _candle(1, "100.00", "100.50", "99.50", "100.00"),
        _candle(2, "100.00", "100.50", "99.50", "100.00"),
        _candle(3, "100.00", "100.50", "99.50", "100.00"),
        _candle(4, "100.00", "102.00", "100.00", "102.00"),  # entry signal (stop=99, trail=3)
        _candle(5, "102.00", "102.50", "101.50", "102.00"),  # fills at open 102.00
        _candle(6, "102.00", "107.00", "102.00", "106.00"),  # ratchets stop -> 104.00
        _candle(7, "106.00", "106.50", "103.50", "104.50"),  # low 103.50 hits ratcheted stop 104.00
        _candle(8, "104.50", "105.00", "104.00", "104.50"),  # settle flat
    ]

    # Reference uninterrupted BacktestEngine run.
    bt_strat = _TrailingIndicatorProbeStrategy("trail_probe", entry_bar=4, qty="5")
    bt_result = BacktestEngine(
        fee_calculator=FeeCalculator(),
        initial_capital=_INITIAL_CAPITAL,
        max_order_value=_MAX_ORDER_VALUE,
        risk_fraction=_RISK_FRACTION,
    ).run(bt_strat, bars)
    bt_fills = tuple(_fill_tuple(f) for f in bt_result.fill_records)
    bt_cash = Decimal(str(bt_result.equity_curve[-1]))
    assert len(bt_fills) == 2

    # Paper mode with real SessionBarAggregator wired via feed_instruments,
    # driven SOLELY via session.bus.publish(quote).
    current_time = [bars[0].timestamp]
    cfg = AppConfig(
        mode=Mode.PAPER,
        risk=_parity_risk_config(),
        persistence=PersistenceConfig(path=str(tmp_path / "paper-quote-driven.db")),
        execution=ExecutionConfig(
            fees_enabled=True,
            fill_path=SLIPPAGE_MODEL,
            book_spread_bps=Decimal("0"),
            fill_reference="next_open",
            auto_register_examples=False,
        ),
        feed_instruments=(_INSTRUMENT,),
    )
    broker = PaperBroker(starting_cash=_INITIAL_CAPITAL, clock=lambda: current_time[0])
    session = startup.boot(
        cfg,
        broker=broker,
        paper_clock=lambda: current_time[0],
        wire_strategies=True,
    )
    fills: list[Any] = []
    trace: list[str] = []
    ingest_calls = 0
    maybe_exit_calls = 0
    session.bus.of_type(OrderFilled).subscribe(lambda ev: fills.append(ev.fill))
    try:
        paper_strat = _TrailingIndicatorProbeStrategy(
            "trail_probe", entry_bar=4, qty="5", trace=trace
        )
        session.pipeline.register_strategy(paper_strat)

        assert session.pipeline.analytics is not None
        orig_ingest = session.pipeline.analytics.ingest

        def _counting_ingest(candle: Candle) -> Any:
            nonlocal ingest_calls
            ingest_calls += 1
            return orig_ingest(candle)

        session.pipeline.analytics.ingest = _counting_ingest  # type: ignore[method-assign]

        assert session.pipeline.protection is not None
        orig_maybe_exit = session.pipeline.protection.maybe_exit

        def _tracing_maybe_exit(candle: Candle) -> Any:
            nonlocal maybe_exit_calls
            idx = maybe_exit_calls
            maybe_exit_calls += 1
            trace.append(f"maybe_exit:{idx}")
            return orig_maybe_exit(candle)

        session.pipeline.protection.maybe_exit = _tracing_maybe_exit  # type: ignore[method-assign]

        for candle in bars:
            for seconds, price in (
                (0, candle.ohlc.open.value),
                (15, candle.ohlc.high.value),
                (30, candle.ohlc.low.value),
                (45, candle.ohlc.close.value),
            ):
                ts = candle.timestamp + timedelta(seconds=seconds)
                current_time[0] = ts
                session.bus.publish(_quote(ts, price))

        # Sentinel next-minute quote closes the final bar via SessionBarAggregator.
        sentinel_ts = bars[-1].timestamp + timedelta(minutes=1)
        current_time[0] = sentinel_ts
        session.bus.publish(_quote(sentinel_ts, bars[-1].ohlc.close.value))

        # Snapshot counts before session.stop() because the bar-aggregator
        # after-stop hook flushes the sentinel quote's open forming bar.
        ingest_before_stop = ingest_calls
        maybe_exit_before_stop = maybe_exit_calls
        trace_before_stop = list(trace)
        paper_fills = tuple(_fill_tuple(f) for f in sorted(fills, key=lambda f: f.timestamp))
        paper_positions = _positions_snapshot(session.engine.cache.all_positions())
        paper_cash = session.engine.cash_snapshot().cash
    finally:
        session.stop()

    assert ingest_before_stop == len(bars)
    assert maybe_exit_before_stop == len(bars)
    assert trace_before_stop == [
        item for i in range(len(bars)) for item in (f"on_bar:{i}", f"maybe_exit:{i}")
    ]
    assert paper_strat.sma_by_ts == bt_strat.sma_by_ts
    assert paper_strat.sma_by_ts[bars[4].timestamp] is not None
    assert paper_fills == bt_fills
    assert paper_positions == ()
    assert abs(paper_cash - bt_cash) <= Decimal("1e-9")
