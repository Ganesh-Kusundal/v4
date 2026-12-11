"""W3D T5/T6 — replay-guard removal gate and run/day queries.

Owned by W3D-T567 (new file; W3D previously owned no test rows, INT moves
rows at merge). ``test_replay_does_not_block_live_orders`` is the exact-name
3c gate from the W3D brief (R8).
"""

from __future__ import annotations

import time
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient


class _OID:
    def __init__(self, value: str) -> None:
        self.value = value


class _Status:
    value = "ACK"


class _Receipt:
    message = "submitted"
    status = _Status()
    order_id = _OID("ord-1")


class _Order:
    from tradex_domain.enums import OrderSide, OrderType, TimeInForce
    from tradex_domain.execution import ProductType
    from tradex_domain.instruments import Equity as _Equity
    from tradex_domain.value_objects import Quantity as _Quantity

    instrument = _Equity.of("NSE", "RELIANCE")
    order_id = _OID("ord-1")
    status = _Status()
    price = None
    trigger_price = None
    quantity = _Quantity(Decimal("10"))
    side = OrderSide.BUY
    order_type = OrderType.LIMIT
    time_in_force = TimeInForce.DAY
    product_type = ProductType.INTRADAY
    stop_loss_price = None
    target_price = None


class _FakeEngine:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def orders_allowed(self):  # noqa: ANN202 — duck-typed OrderGate
        from tradex_execution.engine import OrderGate

        return OrderGate(True, None)

    def submit(self, request: object) -> _Receipt:
        self.calls.append("submit")
        return _Receipt()

    def modify(self, order_id: object, request: object) -> _Order:
        self.calls.append("modify")
        return _Order()

    def cancel(self, order_id: object, correlation_id: object | None = None) -> _Order:
        self.calls.append("cancel")
        return _Order()

    def get_order(self, order_id: object) -> _Order:
        return _Order()


def _fake_session():
    from tradex_reactive.bus import ReactiveBus

    return SimpleNamespace(
        mode="paper",
        bus=ReactiveBus(),
        engine=_FakeEngine(),
        broker=None,
        state="READY",
    )


def _install_replay_dataset(monkeypatch) -> None:
    """Same fake-datalake seam as trading/tests/interface/test_ws_bars_replay.py."""
    import tradex_domain
    import tradex_market_data.parquet_storage as parquet_storage
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    instrument = Equity.of("NSE", "TEST")
    candles = [
        Candle(
            instrument=instrument,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("100")),
                high=Price(Decimal("102")),
                low=Price(Decimal("99")),
                close=Price(Decimal("101")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=datetime(2026, 1, 5, 9, 15),
        ),
        Candle(
            instrument=instrument,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("101")),
                high=Price(Decimal("103")),
                low=Price(Decimal("100")),
                close=Price(Decimal("102")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=datetime(2026, 1, 5, 9, 16),
        ),
    ]

    class _DataFrame:
        empty = False

    class _FakeStore:
        def __init__(self, _base_path, **_kwargs) -> None:
            pass

        def read(self, *_args, **_kwargs):
            return _DataFrame()

        def date_range(self, _symbol):
            return None

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)
    monkeypatch.setattr(
        tradex_domain,
        "candles_from_dataframe",
        lambda *_a, **_k: candles,
    )


def _receive_until(ws, wanted: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = ws.receive_json()
        if msg.get("type") == wanted:
            return msg
    raise AssertionError(f"never received {wanted!r}")


def _start_paused_replay(ws) -> dict:
    ws.send_json({
        "type": "replay-start",
        "instrument": "NSE:TEST",
        "interval": "1m",
        "speed": 1.0,
        "ticks_per_bar": 2,
    })
    started = _receive_until(ws, "replay-started")
    ws.send_json({"type": "replay-pause"})
    _receive_until(ws, "replay-paused")
    return started


_ORDER_BODY = {
    "exchange": "NSE",
    "symbol": "RELIANCE",
    "side": "BUY",
    "order_type": "LIMIT",
    "quantity": "10",
    "price": "2500",
}


def test_replay_does_not_block_live_orders(monkeypatch) -> None:
    """3c gate (R8): live-session order mutations pass while a replay run is active.

    Replay runs in its own run scope (ReplayController/ReplayRun), so the
    process-wide guard is gone: place/modify/cancel on the bound session
    reach the engine. Cancel's pre-existing exemption is subsumed.
    """
    from tradex_interfaces.fastapi_app import create_app

    _install_replay_dataset(monkeypatch)
    session = _fake_session()
    client = TestClient(create_app(session=session))

    with client.websocket_connect("/ws/stream") as ws:
        ws._receive_timeout = 5  # noqa: SLF001 — TestClient WS knob, as in sibling tests
        _start_paused_replay(ws)

        post = client.post(
            "/orders", json=_ORDER_BODY, headers={"Idempotency-Key": "t5-place"}
        )
        assert post.status_code == 200, post.text

        put = client.put(
            "/orders/ord-1",
            json={"quantity": "20"},
            headers={"Idempotency-Key": "t5-modify"},
        )
        assert put.status_code == 200, put.text

        delete = client.delete(
            "/orders/ord-1", headers={"Idempotency-Key": "t5-cancel"}
        )
        assert delete.status_code == 200, delete.text

    assert session.engine.calls == ["submit", "modify", "cancel"]
