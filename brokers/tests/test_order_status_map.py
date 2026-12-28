"""Table test for the unified venue status mapping (audit M1)."""

from __future__ import annotations

from tradex_domain import OrderStatus

from tradex_brokers.common.order_status import map_order_status

# Venue-terminal cancels that previously fell through to UNKNOWN.
TERMINAL_CANCELLED = [
    "CANCELLED",
    "AMO_CANCELLED",
    "EXPIRED",
    "CANCELLED_AFTER_MARGIN_CHECK",   # Dhan v2
    "CANCELLED_AFTER_MARKET_ORDER",  # Upstox "cancelled after market order"
]

# Still live at the venue, or a refused mutation of a live order.
STILL_LIVE = [
    "CANCEL_PENDING",
    "MODIFY_PENDING",
    "MODIFIED",
    "VALIDATION_PENDING",
    "MODIFY_VALIDATION_PENDING",
    "PUT_ORDER_REQ_RECEIVED",
    "NOT_CANCELLED",
    "NOT_MODIFIED",
]


def test_terminal_cancelled_statuses() -> None:
    for raw in TERMINAL_CANCELLED:
        assert map_order_status(raw) is OrderStatus.CANCELLED, raw


def test_still_live_statuses_map_to_ack() -> None:
    for raw in STILL_LIVE:
        assert map_order_status(raw) is OrderStatus.ACK, raw


def test_spaced_raw_strings_normalize() -> None:
    assert map_order_status("cancelled after market order") is OrderStatus.CANCELLED
    assert map_order_status("cancel pending") is OrderStatus.ACK
    assert map_order_status(" not cancelled ") is OrderStatus.ACK


def test_known_mapping_unchanged() -> None:
    assert map_order_status("COMPLETE") is OrderStatus.FILLED
    assert map_order_status("PART_TRADED") is OrderStatus.PARTIALLY_FILLED
    assert map_order_status("REJECTED") is OrderStatus.REJECTED
    assert map_order_status("TRIGGER PENDING") is OrderStatus.ACK


def test_upstox_raw_status_table() -> None:
    """Upstox's lowercase raw statuses feed the partial-fill promotion (S6).

    ``_order_from_row`` promotes ACK -> PARTIALLY_FILLED when filled_quantity
    is positive precisely because ``open`` maps to ACK — pin both halves of
    that derivation so neither can drift silently.
    """
    assert map_order_status("open") is OrderStatus.ACK
    assert map_order_status("complete") is OrderStatus.FILLED
    assert map_order_status("rejected") is OrderStatus.REJECTED
    assert map_order_status("cancelled") is OrderStatus.CANCELLED
