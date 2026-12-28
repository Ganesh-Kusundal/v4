"""Upstox has no partial status; open + filled>0 must promote (audit S6).

Upstox's wire status for a resting order is always ``open`` — 0 < filled <
quantity is indistinguishable from a fresh ACK at the status field alone.
``UpstoxApiClient._order_from_row`` carries the promotion (raw ``open`` maps
to ACK via ``map_order_status``, then ``filled_quantity > 0`` promotes to
PARTIALLY_FILLED); without it a partial collapses into the terminal fill and
the fill bridge reports one lump delta instead of granular partials.

There is no standalone ``_derive_order_status`` helper — the branch lives in
``_order_from_row`` — so the pin calls that helper directly, exactly as the
``complete``/5-of-5 test in ``test_upstox_client.py`` exercises it via
``get_order``.
"""

from __future__ import annotations

from support.fake_fetch import FakeFetch
from tradex_domain import OrderStatus
from tradex_domain.value_objects import InstrumentId
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.upstox.client import UpstoxApiClient


def _make_client() -> UpstoxApiClient:
    """Client over a fake fetch; ``_order_from_row`` needs only the registry."""
    registry = InstrumentRegistry()
    iid = InstrumentId.equity("NSE", "RELIANCE")
    registry.register(iid, {"key": "NSE_EQ|INE002A01018", "asset_class": "EQUITY"})
    registry.add_alias("NSE_EQ|INE002A01018", iid)
    registry.add_alias("RELIANCE", iid)
    return UpstoxApiClient.from_fetch(
        fetch=FakeFetch(), registry=registry, access_token="test-token"
    )


def _row(status: str, filled: int, quantity: int = 10) -> dict[str, object]:
    return {
        "order_id": "42",
        "instrument_token": "NSE_EQ|INE002A01018",
        "status": status,
        "transaction_type": "BUY",
        "order_type": "MARKET",
        "quantity": quantity,
        "filled_quantity": filled,
    }


def test_open_with_fills_is_partially_filled() -> None:
    client = _make_client()
    derived = client._order_from_row(_row("open", 5))
    assert derived.status is OrderStatus.PARTIALLY_FILLED


def test_open_without_fills_stays_ack() -> None:
    client = _make_client()
    derived = client._order_from_row(_row("open", 0))
    assert derived.status is OrderStatus.ACK


def test_complete_is_filled() -> None:
    """The ``complete``/5-of-5 pin from test_upstox_client stays terminal."""
    client = _make_client()
    derived = client._order_from_row(_row("complete", 5, quantity=5))
    assert derived.status is OrderStatus.FILLED
