"""Broker rejection reasons must survive into the raised error (audit S3)."""

from __future__ import annotations

import pytest


def test_dhan_rejection_reason_appended() -> None:
    from tradex_brokers.dhan.client import DhanApiClient

    body = {"remarks": {"error_code": "DH-904", "error_message": "Insufficient funds"}}
    with pytest.raises(ValueError) as exc:
        # Static helper, called exactly as the client's own mixins call it:
        # self._response_order_id(body, "Dhan") in _orders.py.
        DhanApiClient._response_order_id(body, "Dhan")
    assert "Insufficient funds" in str(exc.value)


def test_upstox_rejection_reason_appended() -> None:
    from tradex_brokers.upstox.client import UpstoxApiClient

    body = {"errors": [{"message": "Order rejected due to insufficient funds"}]}
    with pytest.raises(ValueError) as exc:
        UpstoxApiClient._response_order_id(body, "Upstox")
    assert "insufficient funds" in str(exc.value)


def test_missing_id_without_venue_text_keeps_plain_message() -> None:
    """A body with neither reject shape still raises the plain missing-id error."""
    from tradex_brokers.dhan.client import DhanApiClient

    with pytest.raises(ValueError) as exc:
        DhanApiClient._response_order_id({"unexpected": {}}, "Dhan")
    assert "missing order id" in str(exc.value)
    assert "Insufficient" not in str(exc.value)
