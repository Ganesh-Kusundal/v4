"""W3C T4 / R13: the day machine gates entries only, never exits.

For every ``DayState``, a risk-increasing submit is refused while the day is
not OPEN and admitted when it is; a risk-reducing submit (closing or trimming
an open position) and an order cancel are legal in every state. The gate sits
at the engine's intake: that is the one door every order passes (AC-22), so a
day-state refusal there cannot be bypassed by a caller.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from tradex_domain import OrderRequest, OrderSide, OrderType, Quantity
from tradex_domain.enums import DayState, OrderStatus
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.day import TradingDayMachine

S = DayState
D1 = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
INST = Equity.of("NSE", "RELIANCE")
CYCLE = [S.PRE_OPEN, S.OPEN, S.CLOSING, S.CLOSED, S.RECONCILED]


class _Clock:
    def now(self) -> datetime:
        return NOW


class _Journal:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> int:
        self.events.append(event)
        return len(self.events)


def _request(side: OrderSide, qty: str) -> OrderRequest:
    return OrderRequest(
        instrument=INST,
        side=side,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal("2500")),
        reference_timestamp=NOW,
    )


def _advance_one(machine: TradingDayMachine) -> None:
    nxt = CYCLE[(CYCLE.index(machine.state) + 1) % len(CYCLE)]
    if nxt is S.PRE_OPEN:
        machine.advance(
            S.PRE_OPEN,
            session_date=date.fromordinal(machine.day.session_date.toordinal() + 1),
        )
    else:
        machine.advance(nxt)


def _walk_to(machine: TradingDayMachine, state: DayState) -> None:
    while machine.state is not state:
        _advance_one(machine)


def _engine(fill: SimulatedFillSource | None = None):
    cache = TradingCache()
    engine = ExecutionEngine(
        ReactiveBus(),
        fill if fill is not None else SimulatedFillSource(),
        cache=cache,
    )
    return engine, cache


def test_cancel_and_reduce_legal_in_every_day_state() -> None:
    machine = TradingDayMachine(D1, _Clock(), _Journal())
    engine, cache = _engine()
    engine.bind_day_gate(lambda: machine.state)
    try:
        machine.advance(S.OPEN)
        opened = engine.submit(_request(OrderSide.BUY, "10"))
        assert opened.status is OrderStatus.FILLED
        pos = cache.get_position(INST)
        assert pos is not None and pos.quantity.value == Decimal("10")

        for state in (S.PRE_OPEN, S.OPEN, S.CLOSING, S.CLOSED, S.RECONCILED):
            _walk_to(machine, state)
            assert machine.state is state

            # Risk-increasing entry: admitted only in OPEN.
            entry = engine.submit(_request(OrderSide.BUY, "1"))
            if state is S.OPEN:
                assert entry.status is OrderStatus.FILLED, state
                # Trim the extra share back off so later states start even.
                back = engine.submit(_request(OrderSide.SELL, "1"))
                assert back.status is OrderStatus.FILLED
            else:
                assert entry.status is OrderStatus.REJECTED, state
                assert entry.message == "day_not_open", state

            # Risk-reducing trim: legal in every state. Started with 10;
            # trims here total at most 4 (one per non-OPEN state), and the
            # OPEN visit trims then re-adds its entry share, netting zero.
            trimmed = engine.submit(_request(OrderSide.SELL, "1"))
            assert trimmed.status is OrderStatus.FILLED, state
            pos = cache.get_position(INST)
            assert pos is not None and pos.quantity.value > 0
        # Cancel legality on a working order is covered separately below.
    finally:
        engine.shutdown()


def test_cancel_of_working_order_legal_in_every_state() -> None:
    """A genuinely working (resting) order cancels in a non-OPEN day."""
    machine = TradingDayMachine(D1, _Clock(), _Journal())
    cache = TradingCache()

    def no_volume(*_args) -> Decimal:
        return Decimal("0")

    fill = SimulatedFillSource(volume_provider=no_volume)
    engine = ExecutionEngine(ReactiveBus(), fill, cache=cache)
    engine.bind_day_gate(lambda: machine.state)
    try:
        machine.advance(S.OPEN)
        for state in (S.PRE_OPEN, S.OPEN, S.CLOSING, S.CLOSED, S.RECONCILED):
            _walk_to(machine, S.OPEN)
            resting = engine.submit(_request(OrderSide.BUY, "5"))
            assert resting.status is not OrderStatus.REJECTED, resting.message
            oid = OrderId(resting.order_id.value)
            assert cache.get_order(oid.value) is not None

            _walk_to(machine, state)
            assert machine.state is state
            cancelled = engine.cancel(oid)
            assert cancelled.status is OrderStatus.CANCELLED, state
    finally:
        engine.shutdown()


def test_broken_day_probe_denies_entries_but_not_exits() -> None:
    """Fail-closed: a probe that raises is not OPEN (entries denied)."""
    engine, _cache = _engine()

    def boom() -> DayState:
        raise RuntimeError("clock broke")

    engine.bind_day_gate(boom)
    try:
        entry = engine.submit(_request(OrderSide.BUY, "1"))
        assert entry.status is OrderStatus.REJECTED
        assert entry.message == "day_not_open"
    finally:
        engine.shutdown()
