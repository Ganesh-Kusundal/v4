"""Sync-door affordability proof must run before the durable append.

``ExecutionEngine._apply_fill_to_book`` used to append ``OrderFilled`` to
the event log first and only then prove affordability inside
``CashLedger.apply_fill``. A fee-inclusive unaffordable fill therefore
raised on the live door (no position booked) yet was already durable,
so ``recover_trading_cache`` folded it into a position the live book
never had, at a negative cash balance. The inbound door
(``_apply_fill``) already proves before it appends; this pins the same
ordering on the synchronous ``submit()`` door.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.events import OrderFilled
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import (
    CorrelationId,
    OrderId,
    Price,
    Quantity,
)
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore, recover_trading_cache
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")
_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
NOTIONAL = Decimal("1000")


def _engine(cash: Decimal, store: InMemoryEventStore) -> ExecutionEngine:
    return ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=SimulatedFillSource(),
        cache=TradingCache(),
        event_store=store,
        cash=cash,
        fee_calculator=FeeCalculator(),
    )


def _buy() -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal("10")),
        order_type=OrderType.MARKET,
        price=Price(value=Decimal("100")),
        correlation_id=CorrelationId("sync-proof-1"),
        reference_timestamp=_TS,
    )


def _logged_fills(store: InMemoryEventStore) -> list[OrderFilled]:
    return [e for e in store.replay("orders") if isinstance(e, OrderFilled)]


def test_unaffordable_sync_fill_is_not_logged_or_recovered() -> None:
    # Cash exactly covers the notional but not the fee: unaffordable
    # only fee-inclusively, which is the case the proof must catch.
    fee = FeeCalculator().calculate(
        Fill(
            order_id=OrderId("o1"),
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("100")),
        ),
    ).amount
    assert fee > Decimal("0"), "no fee means this control proves nothing"

    store = InMemoryEventStore()
    engine = _engine(NOTIONAL, store)
    try:
        with pytest.raises(ValueError, match="insufficient buying power"):
            engine.submit(_buy())

        assert engine.cache.all_positions() == []
        assert engine.cash_snapshot().cash == NOTIONAL
        assert engine.cash_snapshot().total_fees == Decimal("0")
        assert _logged_fills(store) == [], (
            "a refused sync fill in the log is folded by recovery into a "
            "position the live book never had"
        )
    finally:
        engine.shutdown()

    recovered_cache = TradingCache()
    outcome = recover_trading_cache(store, recovered_cache)
    assert recovered_cache.all_positions() == []
    assert outcome.cash is not None
    assert outcome.cash.cash == NOTIONAL
    assert outcome.cash.total_fees == Decimal("0")


def test_affordable_sync_fill_still_books_and_logs() -> None:
    store = InMemoryEventStore()
    engine = _engine(NOTIONAL * 2, store)
    try:
        engine.submit(_buy())

        assert [p.quantity.value for p in engine.cache.all_positions()] == [
            Decimal("10")
        ]
        assert len(_logged_fills(store)) == 1
        live_cash = engine.cash_snapshot().cash
        assert live_cash < NOTIONAL * 2
    finally:
        engine.shutdown()

    recovered_cache = TradingCache()
    outcome = recover_trading_cache(store, recovered_cache)
    assert [p.quantity.value for p in recovered_cache.all_positions()] == [
        Decimal("10")
    ]
    assert outcome.cash is not None
    assert outcome.cash.cash == live_cash
