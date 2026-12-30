"""Wire → domain order shaping lives in the application layer (no HTTP)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_application.orders import (
    build_modify_request,
    build_order_request,
    lookup_order,
    parse_price,
    parse_product,
)
from tradex_domain.enums import OrderSide, OrderType, ProductType, TimeInForce
from tradex_domain.execution import BracketOrderRequest, OrderRequest
from tradex_domain.value_objects import (
    CorrelationId,
    OrderId,
    Price,
    Quantity,
)

CID = CorrelationId(value="k1")


def test_parse_product_default_and_unknown() -> None:
    assert parse_product(None) is ProductType.INTRADAY
    assert parse_product("CNC") is ProductType.DELIVERY
    with pytest.raises(ValueError, match="unknown product"):
        parse_product("GARBAGE")


def test_parse_price_rejects_garbage_with_value_error() -> None:
    assert parse_price("10.5", "price").value == Decimal("10.5")
    with pytest.raises(ValueError, match="invalid price"):
        parse_price("abc", "price")


def test_build_order_request_plain() -> None:
    req = build_order_request(
        {"exchange": "NSE", "symbol": "RELIANCE", "side": "BUY", "quantity": 5}, CID
    )
    assert isinstance(req, OrderRequest)
    assert req.side is OrderSide.BUY and req.order_type is OrderType.MARKET
    assert req.price is None and req.correlation_id == CID


@pytest.mark.parametrize(
    "extra",
    [{"quantity": "abc"}, {"price": "abc"}, {"trigger_price": "abc"}],
)
def test_build_order_request_bad_decimals_are_value_errors(extra: dict) -> None:
    body = {"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1, **extra}
    with pytest.raises(ValueError):
        build_order_request(body, CID)


def test_build_order_request_missing_field_is_key_error() -> None:
    with pytest.raises(KeyError):
        build_order_request({"instrument_id": "NSE:X", "quantity": 1}, CID)


def _existing(**kw):
    base = dict(
        side=OrderSide.BUY, order_type=OrderType.LIMIT, quantity=Quantity(Decimal(1)), price=None,
        trigger_price=None, product_type=ProductType.INTRADAY,
        time_in_force=TimeInForce.DAY, instrument="inst",
        stop_loss_price=None, target_price=None, trailing_jump=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_build_modify_request_plain_branch() -> None:
    req = build_modify_request(
        _existing(), {"quantity": 3, "price": "99"}, "inst", CID
    )
    assert type(req) is OrderRequest
    assert req.price.value == Decimal("99")


def test_build_modify_request_dense_none_payload_preserves_existing() -> None:
    """Route-shaped payload: model_dump() sends None, not absent keys.

    Every omitted field must default to the existing order's value (as the
    bracket branch already does), not crash on OrderSide(None) or silently
    retype the order.
    """
    existing = _existing(
        order_type=OrderType.STOP,
        quantity=Quantity(Decimal(10)),
        price=Price(Decimal("100")),
        trigger_price=Price(Decimal("95")),
    )
    dense_none = {
        "instrument_id": None, "exchange": None, "symbol": None,
        "side": None, "order_type": None, "quantity": None,
        "price": None, "trigger_price": None, "time_in_force": None,
        "product": None, "stop_loss_price": None, "target_price": None,
        "trailing_jump": None,
    }
    req = build_modify_request(existing, dense_none, "inst", CID)
    assert type(req) is OrderRequest
    assert req.side is OrderSide.BUY
    assert req.order_type is OrderType.STOP
    assert req.quantity.value == Decimal("10")
    assert req.price.value == Decimal("100")
    assert req.trigger_price.value == Decimal("95")
    assert req.time_in_force is TimeInForce.DAY


def test_build_modify_request_sparse_market_modify_keeps_market() -> None:
    """Sparse {"quantity": 10} on a MARKET order must not silently LIMIT it."""
    existing = _existing(order_type=OrderType.MARKET, price=None)
    req = build_modify_request(existing, {"quantity": 10}, "inst", CID)
    assert type(req) is OrderRequest
    assert req.order_type is OrderType.MARKET
    assert req.side is OrderSide.BUY
    assert req.quantity.value == Decimal("10")
    assert req.price is None
    assert req.trigger_price is None
    assert req.time_in_force is TimeInForce.DAY


def test_build_modify_request_stop_trigger_preserved_and_updatable() -> None:
    existing = _existing(
        order_type=OrderType.STOP,
        price=Price(Decimal("100")),
        trigger_price=Price(Decimal("95")),
    )
    kept = build_modify_request(existing, {"quantity": 5}, "inst", CID)
    assert kept.order_type is OrderType.STOP
    assert kept.trigger_price.value == Decimal("95")

    moved = build_modify_request(
        existing, {"quantity": 5, "trigger_price": "96"}, "inst", CID
    )
    assert moved.trigger_price.value == Decimal("96")


def test_build_modify_request_plain_product_explicit_and_preserved() -> None:
    """Product is shaped like every other field (route key: ``product``).

    Explicit CNC becomes the DELIVERY enum; omitted/None keeps the
    existing order's product instead of silently defaulting INTRADAY
    (the venue payload sends request.product_type while the OMS keeps
    the old one — an unshaped product desyncs the two).
    """
    intraday = _existing()
    explicit = build_modify_request(
        intraday, {"quantity": 5, "product": "CNC"}, "inst", CID
    )
    assert type(explicit) is OrderRequest
    assert explicit.product_type is ProductType.DELIVERY

    delivery = _existing(product_type=ProductType.DELIVERY)
    dense_none = build_modify_request(
        delivery, {"quantity": 5, "product": None}, "inst", CID
    )
    assert dense_none.product_type is ProductType.DELIVERY
    sparse = build_modify_request(delivery, {"quantity": 5}, "inst", CID)
    assert sparse.product_type is ProductType.DELIVERY


def _bracket_existing(**kw):
    base = dict(
        price=Price(Decimal("100")),
        stop_loss_price=Price(Decimal("90")),
        target_price=Price(Decimal("120")),
        trailing_jump=Price(Decimal("0")),
    )
    base.update(kw)
    return _existing(**base)


def test_build_modify_request_bracket_product_explicit_and_preserved() -> None:
    explicit = build_modify_request(
        _bracket_existing(), {"product": "CNC"}, "inst", CID
    )
    assert isinstance(explicit, BracketOrderRequest)
    assert explicit.product_type is ProductType.DELIVERY

    delivery = _bracket_existing(product_type=ProductType.DELIVERY)
    kept = build_modify_request(delivery, {"product": None}, "inst", CID)
    assert kept.product_type is ProductType.DELIVERY
    sparse = build_modify_request(delivery, {}, "inst", CID)
    assert sparse.product_type is ProductType.DELIVERY


def test_build_modify_request_bracket_trigger_preserved_and_updatable() -> None:
    existing = _bracket_existing(trigger_price=Price(Decimal("95")))
    kept = build_modify_request(existing, {"target_price": "130"}, "inst", CID)
    assert isinstance(kept, BracketOrderRequest)
    assert kept.trigger_price.value == Decimal("95")

    moved = build_modify_request(
        existing, {"target_price": "130", "trigger_price": "96"}, "inst", CID
    )
    assert moved.trigger_price.value == Decimal("96")


def test_build_modify_request_picks_bracket_when_legs_exist() -> None:
    from tradex_domain.value_objects import Price

    existing = _existing(
        price=Price(Decimal("100")),
        stop_loss_price=Price(Decimal("90")),
        target_price=Price(Decimal("120")),
        trailing_jump=Price(Decimal("0")),
    )
    req = build_modify_request(existing, {"target_price": "130"}, "inst", CID)
    assert isinstance(req, BracketOrderRequest)
    assert req.target_price.value == Decimal("130")


def test_lookup_order_falls_back_to_broker() -> None:
    oid = OrderId(value="o1")
    engine = SimpleNamespace(get_order=lambda _o: None)
    broker = SimpleNamespace(get_order=lambda o: ("from-broker", o))
    assert lookup_order(engine, broker, oid) == ("from-broker", oid)
    engine2 = SimpleNamespace(get_order=lambda _o: "from-engine")
    assert lookup_order(engine2, broker, oid) == "from-engine"


def test_build_modify_request_stop_only_order_stays_plain_and_keeps_its_stop() -> None:
    existing = _existing(
        stop_loss_price=Price(Decimal("90")), trailing_jump=Price(Decimal("2"))
    )
    kept = build_modify_request(existing, {"quantity": 3}, "inst", CID)
    assert type(kept) is OrderRequest
    assert kept.stop_loss_price == Price(Decimal("90"))
    assert kept.trailing_jump == Price(Decimal("2"))

    moved = build_modify_request(existing, {"stop_loss_price": "92"}, "inst", CID)
    assert moved.stop_loss_price == Price(Decimal("92"))

    bare = build_modify_request(_existing(), {"stop_loss_price": "92"}, "inst", CID)
    assert bare.stop_loss_price is None
