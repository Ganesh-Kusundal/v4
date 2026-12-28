"""PaperBroker fills must scan only that instrument's pending orders (audit S5)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from tradex_domain import Equity, OrderRequest, OrderSide, OrderStatus, OrderType, Price, Quantity

from tradex_brokers.paper.adapter import PaperBroker


def _clock() -> datetime:
    """Pinned in-session instant; PaperBroker's session gate needs 09:15-15:30 IST."""
    return datetime(2026, 7, 15, 10, 30)


def _limit(inst: Equity, price: str) -> OrderRequest:
    return OrderRequest(
        instrument=inst,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(Decimal("10")),
        price=Price(Decimal(price)),
    )


def test_pending_index_tracks_lifecycle() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    a, b = Equity.of("NSE", "RELIANCE"), Equity.of("NSE", "TCS")
    oid_a = broker.submit_order(_limit(a, "100.00"))
    oid_b = broker.submit_order(_limit(b, "200.00"))

    pending = broker._pending_by_instrument
    # The index is keyed exactly like the paper book itself: str(instrument_id).
    assert pending[str(a.instrument_id)] == {oid_a.value}
    assert pending[str(b.instrument_id)] == {oid_b.value}

    broker.cancel_order(oid_a)
    assert oid_a.value not in pending[str(a.instrument_id)]
    # The untouched instrument keeps its entry.
    assert pending[str(b.instrument_id)] == {oid_b.value}


def test_filled_order_leaves_the_index() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    oid = broker.submit_order(_limit(inst, "100.00"))
    broker.set_quote(inst, bid=Price(Decimal("100.00")), ask=Price(Decimal("100.10")))

    assert broker.get_order(oid).status is OrderStatus.FILLED
    assert all(oid.value not in ids for ids in broker._pending_by_instrument.values())


def test_quote_fill_still_works_with_index_in_place() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    oid = broker.submit_order(_limit(inst, "100.00"))
    broker.set_quote(
        inst,
        bid=Price(Decimal("100.00")),
        ask=Price(Decimal("100.10")),
    )
    assert broker.get_order(oid).status.value == "FILLED"
