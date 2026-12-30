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


def _lake_frame(candles):
    """The rows ``ParquetStorage.read`` would return for *candles*."""
    import pandas as pd
    from tradex_market_data.parquet_storage import _BASE_COLUMNS

    rows = [
        {
            "symbol": c.instrument.symbol,
            "exchange": "NSE",
            "kind": "equity",
            "timeframe": "1m",
            "timestamp": c.timestamp,
            "open": float(c.ohlc.open.value),
            "high": float(c.ohlc.high.value),
            "low": float(c.ohlc.low.value),
            "close": float(c.ohlc.close.value),
            "volume": int(c.volume.value),
        }
        for c in candles
    ]
    return pd.DataFrame(rows, columns=_BASE_COLUMNS)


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
    trailing_jump = None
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

    class _FakeStore:
        def __init__(self, _base_path, **_kwargs) -> None:
            pass

        def read(self, *_args, **_kwargs):
            return _lake_frame(candles)

        def date_range(self, _symbol):
            return None

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)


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

    with client.websocket_connect("/api/stream") as ws:
        ws._receive_timeout = 5  # noqa: SLF001 — TestClient WS knob, as in sibling tests
        _start_paused_replay(ws)

        post = client.post(
            "/api/orders", json=_ORDER_BODY, headers={"Idempotency-Key": "t5-place"}
        )
        assert post.status_code == 200, post.text

        put = client.put(
            "/api/orders/ord-1",
            json={"quantity": "20"},
            headers={"Idempotency-Key": "t5-modify"},
        )
        assert put.status_code == 200, put.text

        delete = client.delete(
            "/api/orders/ord-1", headers={"Idempotency-Key": "t5-cancel"}
        )
        assert delete.status_code == 200, delete.text

    assert session.engine.calls == ["submit", "modify", "cancel"]


# --- T6: day-state / run job-status queries + replay-stop semantics --------


def test_day_state_query_reads_trading_day_machine() -> None:
    from datetime import date

    from tradex_domain.enums import DayState
    from tradex_interfaces.fastapi_app import create_app

    app = create_app(session=_fake_session())
    app.state.day_machine = SimpleNamespace(
        state=DayState.OPEN,
        day=SimpleNamespace(session_date=date(2026, 12, 12)),
        running_tasks=lambda: ("session-close",),
    )
    resp = TestClient(app).get("/api/system/day-state")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "OPEN"
    assert body["session_date"] == "2026-12-12"
    assert body["running_tasks"] == ["session-close"]


def test_day_state_query_reads_engine_probe() -> None:
    """Fallback resolution: the probe bound by engine.bind_day_gate."""
    from tradex_domain.enums import DayState
    from tradex_interfaces.fastapi_app import create_app

    session = _fake_session()
    session.engine._day_state_probe = lambda: DayState.CLOSED  # noqa: SLF001
    resp = TestClient(create_app(session=session)).get("/api/system/day-state")
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "CLOSED"


def test_day_state_query_unbound_is_503() -> None:
    from tradex_interfaces.fastapi_app import create_app

    resp = TestClient(create_app(session=_fake_session())).get("/api/system/day-state")
    assert resp.status_code == 503, resp.text


def test_run_status_query_unknown_run_is_404() -> None:
    from tradex_interfaces.fastapi_app import create_app

    resp = TestClient(create_app(session=_fake_session())).get(
        "/api/research/runs/run-that-never-ran/status"
    )
    assert resp.status_code == 404, resp.text


def test_replay_stop_releases_run_and_live_orders_unaffected(monkeypatch) -> None:
    """INT ruling: existing WS ``replay-stop`` IS the stop command (no REST).

    Stop releases the run (job-status flips running→stopped) and live
    orders on the bound session are unaffected before and after.
    """
    from tradex_interfaces.fastapi_app import create_app

    _install_replay_dataset(monkeypatch)
    session = _fake_session()
    client = TestClient(create_app(session=session))

    with client.websocket_connect("/api/stream") as ws:
        ws._receive_timeout = 5  # noqa: SLF001
        started = _start_paused_replay(ws)
        run_id = started.get("run_id")
        assert run_id, started

        status = client.get(f"/api/research/runs/{run_id}/status")
        assert status.status_code == 200, status.text
        assert status.json()["status"] == "running"

        ws.send_json({"type": "replay-stop"})
        _receive_until(ws, "replay-stopped")

        status = client.get(f"/api/research/runs/{run_id}/status")
        assert status.status_code == 200, status.text
        assert status.json()["status"] == "stopped"

        post = client.post(
            "/api/orders", json=_ORDER_BODY, headers={"Idempotency-Key": "t6-after-stop"}
        )
        assert post.status_code == 200, post.text

    assert session.engine.calls == ["submit"]


# --- T7: FeedService-owned shared bar aggregators ---------------------------


def test_shared_bar_aggregator_one_instance_per_instrument_timeframe() -> None:
    """One underlying BarAggregator per (instrument, timeframe) on the feed."""
    from datetime import timedelta
    from types import SimpleNamespace as NS

    from tradex_interfaces.routes.stream_registry import (
        resolve_bar_aggregator_registry,
    )

    feed = NS()
    session = NS(market_feed=feed)
    app = NS(state=NS())
    registry = resolve_bar_aggregator_registry(app, session)
    # Registry lives on the feed object (FeedService-owned storage).
    assert resolve_bar_aggregator_registry(app, session) is registry
    assert feed.stream_bar_aggregators is registry

    frames_a: list = []
    frames_b: list = []
    h1 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=frames_a.append
    )
    h2 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=frames_b.append
    )
    assert h1.shared_aggregator is h2.shared_aggregator
    assert len(registry) == 1

    h1.on_quote(datetime(2026, 1, 5, 9, 15), 100.0, 10.0)
    assert frames_a and frames_b, (frames_a, frames_b)
    assert frames_a[0].instrument == frames_b[0].instrument == "NSE:TEST"

    # A different timeframe is a different shared instance.
    h3 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="5m", on_frame=frames_a.append
    )
    assert h3.shared_aggregator is not h1.shared_aggregator

    # Releasing one subscriber keeps the shared aggregator for the other.
    h1.dispose(flush=False)
    count_b = len(frames_b)
    h2.on_quote(datetime(2026, 1, 5, 9, 16) + timedelta(seconds=5), 101.0, 5.0)
    assert len(frames_b) > count_b

    h2.dispose(flush=False)
    h3.dispose(flush=False)
    assert len(registry) == 0


def test_shared_bar_aggregator_replay_run_is_separate_from_live() -> None:
    """Replay (run-scoped, SIM) aggregators never share the live instance."""
    from tradex_interfaces.routes.stream_registry import (
        SharedBarAggregatorRegistry,
    )

    registry = SharedBarAggregatorRegistry()
    live = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=lambda f: None
    )
    replay = registry.get_or_create(
        instrument_id="NSE:TEST",
        timeframe_value="1m",
        on_frame=lambda f: None,
        run_id="run-1",
    )
    assert replay.shared_aggregator is not live.shared_aggregator
    live.dispose(flush=False)
    replay.dispose(flush=False)


# --- T7 fix round: exactly-once feeding of the shared aggregator ------------


def _closed_frames(frames: list) -> list:
    return [f for f in frames if getattr(f, "closed", False)]


def test_shared_aggregator_fed_exactly_once_with_two_subscribers() -> None:
    """Two handles feeding the same quote must count its volume once.

    Regression (review Critical): each stream's `_on_bar_quote` loop fed the
    shared aggregator through its handle, so N subscribers counted every
    tick N times (volume 20 vs baseline 10).
    """
    from datetime import timedelta

    from tradex_interfaces.routes.stream_registry import (
        SharedBarAggregatorRegistry,
    )

    registry = SharedBarAggregatorRegistry()
    frames_a: list = []
    frames_b: list = []
    h1 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=frames_a.append
    )
    h2 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=frames_b.append
    )
    base = datetime(2026, 1, 5, 9, 15)

    def feed_both(ts, price, vol):
        # What two streams' _on_bar_quote loops do with one bus quote.
        h1.on_quote(ts, price, vol)
        h2.on_quote(ts, price, vol)

    feed_both(base + timedelta(seconds=5), 100.0, 10.0)
    feed_both(base + timedelta(seconds=30), 101.0, 5.0)
    feed_both(base + timedelta(minutes=1, seconds=5), 102.0, 1.0)  # closes 09:15

    closed = _closed_frames(frames_a)
    assert closed, frames_a
    assert closed[0].volume == 15.0, closed[0]
    assert _closed_frames(frames_b)[0].volume == 15.0

    # Detach subscriber A: B still receives bars, still exactly once.
    h1.dispose(flush=False)
    a_count = len(frames_a)
    h2.on_quote(base + timedelta(minutes=1, seconds=30), 103.0, 7.0)
    h2.on_quote(base + timedelta(minutes=2, seconds=5), 104.0, 1.0)  # closes 09:16
    closed_b = _closed_frames(frames_b)
    # 09:16 bucket: the 09:16:05 quote that closed 09:15 (vol 1) + vol 7.
    assert closed_b[-1].volume == 8.0, closed_b
    assert len(frames_a) == a_count

    # Teardown + resubscribe: fresh entry, feeds and fans out again.
    h2.dispose(flush=False)
    assert len(registry) == 0
    frames_c: list = []
    h3 = registry.get_or_create(
        instrument_id="NSE:TEST", timeframe_value="1m", on_frame=frames_c.append
    )
    h3.on_quote(base + timedelta(minutes=3, seconds=5), 105.0, 3.0)
    assert frames_c, frames_c
    h3.dispose(flush=False)


def test_two_live_subscribers_share_one_aggregator_volume_once() -> None:
    """Integration: two sockets, one bus tick stream, volume counted once."""
    from datetime import timedelta
    from decimal import Decimal
    from unittest.mock import MagicMock
    from zoneinfo import ZoneInfo

    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price, Quantity
    from tradex_interfaces.fastapi_app import create_app
    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    client = TestClient(create_app(session=session))
    ist = ZoneInfo("Asia/Kolkata")
    base = datetime(2026, 1, 5, 10, 0).replace(tzinfo=ist)
    inst = Equity.of("NSE", "TEST")

    def publish(ts, price, vol):
        bus.publish(Quote(
            instrument=inst,
            ltp=Price(Decimal(str(price))),
            timestamp=ts,
            volume=Quantity(Decimal(str(vol))),
        ))
        time.sleep(0.05)

    def receive_type(ws, wanted: str, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = ws.receive_json()
            if msg.get("type") == wanted:
                return msg
        raise AssertionError(f"never received {wanted!r}")

    def receive_closed(ws, bucket: datetime, timeout: float = 5.0):
        want = int(bucket.timestamp())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = ws.receive_json()
            if msg.get("type") == "bar" and msg.get("closed") and msg.get("time") == want:
                return msg
        raise AssertionError(f"no closed bar for bucket {want}")

    with (
        client.websocket_connect("/api/stream") as ws1,
        client.websocket_connect("/api/stream") as ws2,
    ):
        for ws in (ws1, ws2):
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "1m"}],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"

        # A quote's volume is the day's running total.
        publish(base + timedelta(seconds=5), 100, 1000)
        publish(base + timedelta(seconds=30), 101, 1015)
        publish(base + timedelta(minutes=1, seconds=5), 102, 1016)  # closes 10:00

        closed1 = receive_closed(ws1, base)
        assert closed1["volume"] == 15.0, closed1

        # Detach ws1: ws2 still receives bars exactly once.
        ws1.send_json({"type": "unsubscribe_bars", "bars": ["NSE:TEST|1m"]})
        receive_type(ws1, "unsubscribed_bars")  # forming bars may precede the ack
        publish(base + timedelta(minutes=1, seconds=30), 103, 1023)
        publish(base + timedelta(minutes=2, seconds=5), 104, 1024)  # closes 10:01
        closed2 = receive_closed(ws2, base + timedelta(minutes=1))
        # 10:01 bucket: 1 from the quote that closed 10:00, then 7, counted once.
        assert closed2["volume"] == 8.0, closed2


def test_stream_module_has_no_direct_baraggregator_construction() -> None:
    """Source gate: stream.py constructs no BarAggregator (T7)."""
    import pathlib

    from tradex_interfaces.routes import stream as stream_module

    text = pathlib.Path(stream_module.__file__).read_text(encoding="utf-8")
    assert "BarAggregator(" not in text
