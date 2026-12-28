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
    # Inner collections are insertion-ordered id -> None, not sets.
    assert pending[str(a.instrument_id)] == {oid_a.value: None}
    assert pending[str(b.instrument_id)] == {oid_b.value: None}

    broker.cancel_order(oid_a)
    # An emptied instrument is dropped from the index entirely: the index
    # equals "currently pending" exactly, no empty skeletons.
    assert str(a.instrument_id) not in pending
    # The untouched instrument keeps its entry.
    assert pending[str(b.instrument_id)] == {oid_b.value: None}


def test_filled_order_leaves_the_index() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    oid = broker.submit_order(_limit(inst, "100.00"))
    broker.set_quote(inst, bid=Price(Decimal("100.00")), ask=Price(Decimal("100.10")))

    assert broker.get_order(oid).status is OrderStatus.FILLED
    assert all(oid.value not in ids for ids in broker._pending_by_instrument.values())


def test_pending_orders_for_returns_submission_order() -> None:
    """The S5 index must preserve submission order.

    A set-based index iterates in hash order, which varies per interpreter
    run for string keys — so which pending order the quote/depth scans walk
    first was run-dependent.  The index is insertion-ordered
    (``dict[str, dict[str, None]]``) so the scan walks ids in exactly the
    submission order the old ``self._orders.values()`` walk gave for free.
    """
    broker = PaperBroker(auto_fill=False, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    submitted = [broker.submit_order(_limit(inst, f"{100 + i}.00")) for i in range(4)]

    scanned = [o.order_id.value for o in broker._pending_orders_for(inst)]
    assert scanned == [oid.value for oid in submitted]


def test_book_liquidity_fills_first_submitted_order() -> None:
    """Two resting buys competing for one ask level: the first-submitted wins.

    ``_try_fill_against_book`` consumes the level it fills against and buys
    are cash-gated, so scan order decides WHICH order fills and which is
    left resting.  With the set-based index that winner was hash-order
    random run to run for identical inputs; submission order keeps paper
    fill sequences reproducible (replays and symmetry tests depend on it).
    """
    broker = PaperBroker(auto_fill=False, order_book=True, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    first = broker.submit_order(_limit(inst, "100.00"))
    second = broker.submit_order(_limit(inst, "100.00"))
    # Exactly one order's worth of liquidity at the strike: whoever scans
    # first takes the whole level, the other finds the book dry.
    broker.set_depth(
        inst,
        bids=[(Price(Decimal("99.90")), Quantity(Decimal("100")))],
        asks=[(Price(Decimal("100.00")), Quantity(Decimal("10")))],
    )
    assert broker.get_order(first).status is OrderStatus.FILLED
    assert broker.get_order(second).status is OrderStatus.ACK


def test_quote_fill_still_works_with_index_in_place() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    inst = Equity.of("NSE", "RELIANCE")
    oid = broker.submit_order(_limit(inst, "100.00"))
    broker.set_quote(
        inst,
        bid=Price(Decimal("100.00")),
        ask=Price(Decimal("100.10")),
    )
    assert broker.get_order(oid).status is OrderStatus.FILLED
