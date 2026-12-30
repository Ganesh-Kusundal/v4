"""Bracket legs: invalid or incomplete legs degrade to unprotected, loudly.

A stop may stand alone; a lone target is dropped
loudly, an invalid level degrades to an unprotected order rather than raising
mid-run, and nothing is ever inferred from a missing level. A strategy
declaration mistake must not discard a whole backtest or drop a live order.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from tradex_domain.enums import OrderSide
from tradex_domain.instruments import Equity
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_strategy.core.brackets import protective_request
from tradex_strategy.core.signal_builder import build_signal


def _signal(stop: str | None, target: str | None) -> Signal:
    metadata = {}
    if stop is not None:
        metadata["stop_loss_price"] = Price(value=Decimal(stop))
    if target is not None:
        metadata["target_price"] = Price(value=Decimal(target))
    return Signal(
        instrument=Equity.of("NSE", "TEST"),
        direction=OrderSide.BUY,
        strength=1.0,
        reason="test",
        metadata=metadata,
    )


def test_invalid_bracket_degrades_to_unprotected(caplog) -> None:
    """A pair that does not bracket the entry submits unprotected, with a warning."""
    signal = _signal(stop="90", target="95")  # target below entry
    with caplog.at_level(logging.WARNING):
        req = protective_request(
            signal=signal,
            entry=Price(value=Decimal("100")),
            quantity=Quantity(value=Decimal("10")),
        )
    assert req.__class__.__name__ == "OrderRequest"
    assert req.stop_loss_price is None
    assert req.target_price is None
    assert "do not bracket the entry" in caplog.text


def test_a_lone_stop_is_carried(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        req = protective_request(
            signal=_signal(stop="90", target=None),
            entry=Price(value=Decimal("100")),
            quantity=Quantity(value=Decimal("10")),
        )
    assert req.__class__.__name__ == "OrderRequest"
    assert req.stop_loss_price == Price(value=Decimal("90"))
    assert req.target_price is None
    assert not caplog.text


def test_a_lone_target_is_dropped_loudly(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        req = protective_request(
            signal=_signal(stop=None, target="110"),
            entry=Price(value=Decimal("100")),
            quantity=Quantity(value=Decimal("10")),
        )
    assert req.stop_loss_price is None
    assert req.target_price is None
    assert "only a target" in caplog.text


def test_valid_bracket_returns_bracket_request() -> None:
    signal = _signal(stop="90", target="110")
    req = protective_request(
        signal=signal,
        entry=Price(value=Decimal("100")),
        quantity=Quantity(value=Decimal("10")),
    )
    assert req.__class__.__name__ == "BracketOrderRequest"
    assert req.stop_loss_price.value == Decimal("90")
    assert req.target_price.value == Decimal("110")


def test_a_reduce_only_signal_carries_no_leg() -> None:
    signal = build_signal(
        Equity.of("NSE", "RELIANCE"), OrderSide.SELL, "exit", stop=110.0, reduce_only=True,
        metadata={"trailing_jump": 2.0},
    )
    req = protective_request(
        signal=signal,
        entry=Price(value=Decimal("100")),
        quantity=Quantity(value=Decimal("10")),
    )
    assert req.stop_loss_price is None
    assert req.trailing_jump is None
