"""W3D T1/T2/T3 — stream split, one envelope, snapshot+resume (OPEN-2 ruling).

Covers: serializer envelope (bare legacy fields + additive envelope, per-stream
seq), subscription registry (idempotent subscribe, fingerprint, detach-grace
refcount/teardown), and the socket-level resume protocol
(``test_resume_from_seq_has_no_gap`` gate + fingerprint-mismatch re-snapshot).
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes import stream as stream_module
from tradex_interfaces.routes import stream_registry
from tradex_interfaces.routes.stream_connection import run_writer
from tradex_interfaces.routes.stream_registry import (
    LogicalStream,
    StreamRegistry,
)
from tradex_interfaces.routes.stream_serializer import (
    StreamSerializer,
    classify_drop,
    validate_envelope,
)
from tradex_reactive.bus import ReactiveBus

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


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


def _quote_frame(iid: str = "NSE:RELIANCE", ltp: str = "100") -> dict:
    return {"type": "quote", "instrument": iid, "ltp": ltp, "bid": None, "ask": None}


def _bus_app(grace: float = 30.0):
    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    session.mode = "paper"
    app = create_app(session=session)
    app.state.stream_detach_grace_seconds = grace
    return app, bus


def _publish_quote(bus: ReactiveBus, iid: str = "RELIANCE", ltp: str = "100") -> None:
    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    bus.publish(
        Quote(
            instrument=Equity.of("NSE", iid),
            ltp=Price(Decimal(ltp)),
            timestamp=datetime.now(UTC),
        )
    )
    time.sleep(0.05)


def _read_until(ws, pred, *, max_frames: int = 50) -> dict:
    for _ in range(max_frames):
        frame = ws.receive_json()
        if pred(frame):
            return frame
    raise AssertionError("condition not met within frame budget")


def _types_until_stats(ws) -> list[str]:
    ws.send_json({"type": "stats"})
    types: list[str] = []
    _read_until(ws, lambda f: types.append(f["type"]) or f["type"] == "stats")
    return types


def _wait_for(condition, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# T2 serializer unit tests
# ---------------------------------------------------------------------------


def test_legacy_frames_keep_bare_fields_and_gain_envelope() -> None:
    ser = StreamSerializer()
    bare = _quote_frame()
    wire = ser.stamp(bare, default_stream="client-1", default_source="live")

    assert wire["type"] == "quote"
    assert wire["instrument"] == "NSE:RELIANCE"
    assert wire["ltp"] == "100"
    assert wire["payload"] == bare
    env = validate_envelope(wire)
    assert env.v == 1
    assert env.stream == "client-1"
    assert env.seq == 1
    assert env.source == "live"
    assert env.type == "quote"


def test_seq_is_per_stream_not_global() -> None:
    a, b = StreamSerializer(), StreamSerializer()
    seqs_a = [a.stamp(_quote_frame(), default_stream="a")["seq"] for _ in range(3)]
    seqs_b = [b.stamp(_quote_frame(), default_stream="b")["seq"] for _ in range(2)]
    assert seqs_a == [1, 2, 3]
    assert seqs_b == [1, 2]
    # replay run space is independent inside one serializer too
    run = a.stamp(
        {"type": "replay-started", "run_id": "abc"}, default_stream="a"
    )
    assert run["stream"] == "run:abc"
    assert run["seq"] == 1
    assert run["source"] == "replay"
    assert a.stamp(_quote_frame(), default_stream="a")["seq"] == 4


def test_drop_classification_supersedable_vs_not() -> None:
    assert classify_drop({"type": "quote"}) is True
    assert classify_drop({"type": "depth"}) is True
    assert classify_drop({"type": "bar", "closed": False}) is True
    assert classify_drop({"type": "bar", "closed": True}) is False
    assert classify_drop({"type": "indicator"}) is False
    assert classify_drop({"type": "bar", "closed": False, "run_id": "r1"}) is False


# ---------------------------------------------------------------------------
# T1 registry unit tests
# ---------------------------------------------------------------------------


class _ManualScheduler:
    def __init__(self) -> None:
        self.calls: list[tuple[float, object]] = []

    def __call__(self, delay, cb):
        handle = MagicMock()
        self.calls.append((delay, cb))
        return handle


def test_double_subscribe_is_idempotent() -> None:
    stream = LogicalStream("s1", outbound_max=16)
    stream.wanted["NSE:RELIANCE"] = MagicMock()
    stream.depth_mode["NSE:RELIANCE"] = "off"
    fp1 = stream.fingerprint
    stream.wanted["NSE:RELIANCE"] = MagicMock()
    stream.depth_mode["NSE:RELIANCE"] = "off"
    assert stream.fingerprint == fp1
    assert len(stream.wanted) == 1


def test_last_detach_teardown_after_grace() -> None:
    sched = _ManualScheduler()
    reg = StreamRegistry(detach_grace_seconds=5.0, scheduler=sched)
    stream, _created = reg.get_or_create("s1", outbound_max=16)
    torn: list[str] = []
    stream.teardown_callback = lambda: torn.append("x")  # noqa: E731

    reg.attach(stream)
    reg.attach(stream)
    reg.detach(stream)
    assert sched.calls == []  # one attachment remains: no eviction scheduled
    assert reg.get("s1") is stream

    reg.detach(stream)
    assert len(sched.calls) == 1
    assert sched.calls[0][0] == pytest.approx(5.0)
    assert reg.get("s1") is stream  # still retained during grace

    sched.calls[0][1]()  # fire the grace timer
    assert reg.get("s1") is None
    assert torn == ["x"]


def test_resume_after_buffer_eviction_forces_resnapshot() -> None:
    stream = LogicalStream("s1", outbound_max=16, buffer_frames=3)
    ser = stream.serializer
    for _ in range(5):
        ser.stamp(_quote_frame(), default_stream="s1")
    kind, payload = stream.resume_decision(1)
    assert kind == "resync"
    assert payload == "buffer_evicted"
    kind, frames = stream.resume_decision(4)
    assert kind == "replay"
    assert [f["seq"] for f in frames] == [5]


def test_fingerprint_mismatch_forces_resnapshot() -> None:
    stream = LogicalStream("s1", outbound_max=16)
    stream.wanted["NSE:RELIANCE"] = MagicMock()
    stream.depth_mode["NSE:RELIANCE"] = "off"
    stream.note_selection_change()
    # stamp the ack at seq 1 (effective seq of the change)
    stream.serializer.stamp(
        {"type": "subscribed", "instruments": ["NSE:RELIANCE"]}, default_stream="s1"
    )
    kind, _ = stream.resume_decision(1)
    assert kind == "replay"

    stream.wanted["NSE:TCS"] = MagicMock()
    stream.depth_mode["NSE:TCS"] = "off"
    stream.note_selection_change()
    kind, payload = stream.resume_decision(1)
    assert kind == "resync"
    assert payload == "selection_changed"


# ---------------------------------------------------------------------------
# T3 socket-level resume
# ---------------------------------------------------------------------------


def test_resume_from_seq_has_no_gap() -> None:
    app, bus = _bus_app()
    seen: list[int] = []
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=client1") as ws:
            ws.send_json(
                {
                    "type": "subscribe",
                    "instruments": ["NSE:RELIANCE", "NSE:TCS"],
                    "depth": "off",
                }
            )
            ack = _read_until(ws, lambda f: f["type"] == "subscribed")
            seen.append(ack["seq"])
            _publish_quote(bus, "RELIANCE", "100")
            q1 = _read_until(ws, lambda f: f["type"] == "quote")
            seen.append(q1["seq"])
            last = q1["seq"]
        # detached; producers are registry-owned and keep running during grace
        time.sleep(0.1)
        with client.websocket_connect(f"/api/stream?stream=client1&from_seq={last}") as ws:
            _publish_quote(bus, "TCS", "200")
            opened = _read_until(ws, lambda f: f["type"] in ("stream_opened", "quote"))
            assert opened["type"] == "stream_opened"
            assert opened["resumed"] is True
            assert opened["seq"] == last + 1
            q2 = _read_until(ws, lambda f: f["type"] == "quote")
            assert q2["seq"] == last + 2
            assert q2["stream"] == "client1"
            seen.append(q2["seq"])
        assert seen == sorted(seen)
        assert len(seen) == len(set(seen))  # no dup


def _subscribe_and_quote(ws, bus: ReactiveBus) -> tuple[int, int]:
    """Subscribe, take one quote; returns (ack seq, quote seq)."""
    ws.send_json({"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"})
    ack = _read_until(ws, lambda f: f["type"] == "subscribed")
    _publish_quote(bus)
    return ack["seq"], _read_until(ws, lambda f: f["type"] == "quote")["seq"]


@pytest.mark.parametrize("replay", [True, False])
def test_takeover_loses_no_frame(replay: bool) -> None:
    app, bus = _bus_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=to") as old:
        ack, last = _subscribe_and_quote(old, bus)
        query = f"&from_seq={ack}" if replay else ""
        with client.websocket_connect(f"/api/stream?stream=to{query}") as new:
            _publish_quote(bus, ltp="101")
            _publish_quote(bus, ltp="102")  # so a lost frame fails instead of blocking
            if replay:
                assert new.receive_json()["seq"] == last
            opened = new.receive_json()
            assert (opened["type"], opened["seq"]) == ("stream_opened", last + 1)
            assert opened["resumed"] is True
            quote = new.receive_json()
            assert (quote["type"], quote["seq"]) == ("quote", last + 2)


def test_takeover_keeps_the_stream_with_no_grace(caplog) -> None:  # noqa: ANN001
    app, bus = _bus_app(grace=0)
    with caplog.at_level("INFO"), TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=g0") as old:
            _subscribe_and_quote(old, bus)
            stream = app.state.stream_registry.get("g0")
            caplog.clear()
            with client.websocket_connect("/api/stream?stream=g0") as new:
                closed = old.receive()
                assert (closed["code"], closed["reason"]) == (1000, "superseded")
                old.close()
                deadline = time.monotonic() + 2
                while stream.attach_count > 1 and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert stream.attach_count == 1
                assert app.state.stream_registry.get("g0") is stream
                _publish_quote(bus, ltp="101")
                _publish_quote(bus, ltp="102")
                _read_until(new, lambda f: f["type"] == "quote" and f["ltp"] == "102")
                assert "stream detached" not in caplog.text
                assert caplog.text.count("stream superseded client=g0#") == 1
                assert caplog.text.index("stream superseded") < caplog.text.index("stream opened")


def test_takeover_does_not_wait_for_a_stalled_close() -> None:
    app, bus = _bus_app()
    release, closed = threading.Event(), threading.Event()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=st") as old:
        _subscribe_and_quote(old, bus)
        old_ws = app.state.stream_registry.get("st").attached_ws

        async def _stalled_close(**_kwargs) -> None:  # noqa: ANN003
            await asyncio.to_thread(release.wait, 2)
            closed.set()

        old_ws.close = _stalled_close
        try:
            with client.websocket_connect("/api/stream?stream=st") as new:
                new.send_json({"type": "stats"})  # so a lost frame fails instead of blocking
                opened = _read_until(new, lambda f: f["type"] in ("stream_opened", "stats"))
                assert opened["type"] == "stream_opened"
                assert opened["resumed"] is True
                _read_until(new, lambda f: f["type"] == "stats")  # inbound is read too
                assert not closed.is_set()
        finally:
            release.set()


def test_takeover_survives_a_dead_old_socket() -> None:
    app, bus = _bus_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=dd") as old:
        _subscribe_and_quote(old, bus)

        async def _dead_close(**_kwargs) -> None:  # noqa: ANN003
            raise WebSocketDisconnect(code=1006)  # what starlette raises on a dead peer

        app.state.stream_registry.get("dd").attached_ws.close = _dead_close
        with client.websocket_connect("/api/stream?stream=dd") as new:
            new.send_json({"type": "stats"})
            _read_until(new, lambda f: f["type"] == "stats")


def test_takeover_logs_an_unexpected_close_error(caplog) -> None:  # noqa: ANN001
    app, bus = _bus_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=ue") as old:
        _subscribe_and_quote(old, bus)

        async def _broken_close(**_kwargs) -> None:  # noqa: ANN003
            raise ValueError("boom")

        app.state.stream_registry.get("ue").attached_ws.close = _broken_close
        with client.websocket_connect("/api/stream?stream=ue") as new:
            new.send_json({"type": "stats"})
            _read_until(new, lambda f: f["type"] == "stats")
    assert "superseded socket close failed" in caplog.text


@pytest.mark.parametrize("kind", ["drop", "takeover"])
def test_unsent_resume_marker_never_reaches_the_next_client(kind: str, monkeypatch) -> None:  # noqa: ANN001
    app, bus = _bus_app()
    blocked = threading.Event()
    real_send = WebSocket.send_json

    async def _send(ws, data, mode="text") -> None:  # noqa: ANN001
        if data.get("replayed") and not blocked.is_set():
            blocked.set()
            await asyncio.Event().wait()  # a full transport: the replay never gets further
        await real_send(ws, data, mode)

    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=um") as ws:
            ack, _ = _subscribe_and_quote(ws, bus)
        url = f"/api/stream?stream=um&from_seq={ack}"
        monkeypatch.setattr(WebSocket, "send_json", _send)
        mid = client.websocket_connect(url)
        mid.__enter__()
        assert blocked.wait(2)
        mid.send_json({"type": "stats"})
        control = app.state.stream_registry.get("um").control
        deadline = time.monotonic() + 2
        while control.qsize() < 2 and time.monotonic() < deadline:  # marker and answer
            time.sleep(0.01)
        assert control.qsize() == 2
        if kind == "drop":
            mid.__exit__(None, None, None)
        with client.websocket_connect(url) as new:
            untagged = []

            def _collect(frame: dict) -> None:
                if not frame.get("replayed"):
                    untagged.append(frame["type"])

            _read_until(
                new, lambda f: _collect(f) or "stats" in untagged and f["type"] == "stream_opened"
            )
            _publish_quote(bus, ltp="999")
            _read_until(new, lambda f: _collect(f) or f.get("ltp") == "999")
        if kind == "takeover":
            mid.__exit__(None, None, None)
    assert untagged.count("stream_opened") == 1
    assert untagged.index("stats") < untagged.index("stream_opened")


def test_only_the_current_resume_marker_is_not_tagged_replayed() -> None:
    app, bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=rm") as ws:
            _, last = _subscribe_and_quote(ws, bus)
        url = f"/api/stream?stream=rm&from_seq={last}"
        with client.websocket_connect(url):
            time.sleep(0.1)  # the marker is stamped, then the client drops without reading it
        with client.websocket_connect(url) as ws:
            old, new = ws.receive_json(), ws.receive_json()
    assert (old["type"], old["seq"], old.get("replayed")) == ("stream_opened", last + 1, True)
    assert (new["type"], new["seq"]) == ("stream_opened", last + 2)
    assert "replayed" not in new


# ---------------------------------------------------------------------------
# run_writer: a cancelled writer keeps what it took
# ---------------------------------------------------------------------------


class _Socket:
    def __init__(self, *, blocked: bool = False) -> None:
        self.blocked = blocked

    async def send_json(self, _frame) -> None:  # noqa: ANN001
        if self.blocked:
            await asyncio.Event().wait()


async def _steps(n: int) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def _start_writer(socket: _Socket, **kwargs):
    lanes = {name: asyncio.Queue(maxsize=8) for name in ("ticks", "control", "barrier")}
    stamped: list[str] = []

    def _stamp(payload: dict) -> dict:
        stamped.append(payload["type"])
        return payload

    task = asyncio.create_task(
        run_writer(socket, **lanes, control_overflow=[False], stamp=_stamp, **kwargs)
    )
    return task, lanes, stamped


async def _stop(task) -> None:  # noqa: ANN001
    task.cancel()
    await asyncio.wait({task})


def _queued(queue: asyncio.Queue) -> list[str]:
    return [queue.get_nowait()["type"] for _ in range(queue.qsize())]


def test_cancel_during_a_blocked_send_stamps_the_whole_batch() -> None:
    async def _run() -> list[str]:
        task, lanes, stamped = _start_writer(_Socket(blocked=True))
        for name in ("a", "b", "c"):
            lanes["control"].put_nowait({"type": name})
        await _steps(5)
        await _stop(task)
        return stamped

    assert asyncio.run(_run()) == ["a", "b", "c"]


@pytest.mark.parametrize("steps", range(5))
def test_cancel_as_a_frame_arrives_loses_nothing(steps: int) -> None:
    async def _run() -> list[str]:
        task, lanes, stamped = _start_writer(_Socket())
        await _steps(5)  # parked on the three getters
        lanes["control"].put_nowait({"type": "fill"})
        await _steps(steps)
        await _stop(task)
        return stamped + _queued(lanes["control"])

    assert asyncio.run(_run()) == ["fill"]


@pytest.mark.parametrize("steps", range(5))
def test_cancel_never_puts_a_barrier_before_a_bar(steps: int) -> None:
    async def _run() -> tuple[list[str], list[str], list[str]]:
        task, lanes, stamped = _start_writer(_Socket())
        await _steps(5)
        lanes["barrier"].put_nowait({"type": "stepped"})
        for name in ("bar1", "bar2"):
            lanes["ticks"].put_nowait({"type": name})
        await _steps(steps)
        await _stop(task)
        return stamped, _queued(lanes["ticks"]), _queued(lanes["barrier"])

    stamped, ticks, barrier = asyncio.run(_run())
    assert sorted(stamped + ticks + barrier) == ["bar1", "bar2", "stepped"]
    if "stepped" in stamped:
        assert stamped == ["bar1", "bar2", "stepped"]


def test_cancel_during_a_blocked_resync_keeps_its_snapshot() -> None:
    async def _run() -> tuple[list[str], list[str]]:
        pending = [{"type": "resync_required"}]
        task, lanes, stamped = _start_writer(
            _Socket(blocked=True),
            take_pending_resync=lambda: pending.pop() if pending else None,
            emit_snapshot=lambda: lanes["barrier"].put_nowait({"type": "snapshot_complete"}),
        )
        await _steps(5)
        await _stop(task)
        return stamped, _queued(lanes["barrier"])

    assert asyncio.run(_run()) == (["resync_required"], ["snapshot_complete"])


def _publish_fill(bus: ReactiveBus, quantity: int) -> None:
    from tradex_domain.enums import OrderSide
    from tradex_domain.events import OrderFilled
    from tradex_domain.execution import Fill
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import OrderId, Price, Quantity

    bus.publish(
        OrderFilled(
            fill=Fill(
                order_id=OrderId("o1"),
                instrument=Equity.of("NSE", "RELIANCE"),
                side=OrderSide.BUY,
                quantity=Quantity(Decimal(quantity)),
                price=Price(Decimal("100")),
            )
        )
    )


@pytest.mark.timeout(10)  # a missing resync would block the read for good
@pytest.mark.parametrize("with_from_seq", [True, False])
def test_control_overflow_costs_one_resync(with_from_seq: bool, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(stream_registry, "CONTROL_QUEUE_MAX", 3)
    app, bus = _bus_app()

    def _url(seq: int) -> str:
        return "/api/stream?stream=ov" + (f"&from_seq={seq}" if with_from_seq else "")

    with TestClient(app) as client:
        with client.websocket_connect(_url(0)) as ws:
            _, last = _subscribe_and_quote(ws, bus)
        stream = app.state.stream_registry.get("ov")
        assert _wait_for(lambda: stream.attach_count == 0)
        for quantity in (1, 2, 3, 4):
            _publish_fill(bus, quantity)
        assert _wait_for(lambda: stream.control_overflow_cell[0])

        frames: list[dict] = []
        with client.websocket_connect(_url(last)) as ws:
            _read_until(ws, lambda f: frames.append(f) or f["type"] == "snapshot_complete")
            _types_until_stats(ws)  # still open
        assert [f["seq"] for f in frames] == list(range(last + 1, last + 1 + len(frames)))
        assert [f["quantity"] for f in frames[:3]] == ["1", "2", "3"]
        assert [f["type"] for f in frames[3:] if f["type"] != "quote"] == [
            "stream_opened",
            "resync_required",
            "snapshot_complete",
        ]
        assert [f["reason"] for f in frames if "reason" in f] == ["control_overflow"]

        head = stream.serializer.head("ov")
        with client.websocket_connect(_url(head)) as ws:
            assert _types_until_stats(ws) == ["stream_opened", "stats"]


def test_resume_with_changed_selection_forces_resnapshot() -> None:
    app, bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=fp1") as ws:
            ws.send_json(
                {"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"}
            )
            ack = _read_until(ws, lambda f: f["type"] == "subscribed")
            ack_seq = ack["seq"]
        with client.websocket_connect("/api/stream?stream=fp1") as ws:
            ws.send_json(
                {"type": "subscribe", "instruments": ["NSE:TCS"], "depth": "off"}
            )
            _read_until(ws, lambda f: f["type"] == "subscribed")
            _publish_quote(bus, "TCS", "200")  # tap a TCS quote for the snapshot
            _read_until(ws, lambda f: f["type"] == "quote")
        with client.websocket_connect(f"/api/stream?stream=fp1&from_seq={ack_seq}") as ws:
            resync = _read_until(ws, lambda f: f["type"] == "resync_required")
            assert resync["reason"] == "selection_changed"
            # tap-first snapshot follows, sequenced contiguously
            snap_quote = _read_until(ws, lambda f: f["type"] == "quote")
            assert snap_quote["seq"] == resync["seq"] + 1
            done = _read_until(ws, lambda f: f["type"] == "snapshot_complete")
            assert done["seq"] == snap_quote["seq"] + 1


def test_unknown_stream_from_seq_gets_fresh_epoch() -> None:
    app, _bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=nosuch&from_seq=5") as ws:
            opened = ws.receive_json()
            assert opened["type"] == "stream_opened"
            assert opened["epoch"] == 1
            resync = ws.receive_json()
            assert resync["type"] == "resync_required"
            assert resync["reason"] == "unknown_stream"


def test_double_subscribe_over_socket_delivers_one_quote() -> None:
    app, bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=dup1") as ws:
            for _ in range(2):
                ws.send_json(
                    {"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"}
                )
                _read_until(ws, lambda f: f["type"] == "subscribed")
            _publish_quote(bus, "RELIANCE", "100")
            q = _read_until(ws, lambda f: f["type"] == "quote")
            ws.send_json({"type": "stats"})
            stats = _read_until(ws, lambda f: f["type"] == "stats")
            assert q["instrument"] == "NSE:RELIANCE"
            assert stats["seq"] > q["seq"]


def test_replaced_socket_ends_without_a_traceback(caplog) -> None:  # noqa: ANN001
    """The old handler is busy when superseded, then goes back to receive."""
    app, _bus = _bus_app()
    entered, release = threading.Event(), threading.Event()

    def _slow_batch(_instruments):  # noqa: ANN001, ANN202
        entered.set()
        release.wait(5)
        return {}

    broker = app.state.session.broker
    broker.quote_batch.side_effect = _slow_batch
    broker.get_quote.return_value = None
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=dupe") as old:
            old.send_json(
                {
                    "type": "subscribe",
                    "instruments": ["NSE:RELIANCE"],
                    "depth": "off",
                    "snapshot": True,
                }
            )
            assert entered.wait(5)
            with client.websocket_connect("/api/stream?stream=dupe") as new:
                new.send_json({"type": "stats"})
                _read_until(new, lambda f: f["type"] == "stats")
                release.set()
                time.sleep(0.2)
    assert "Traceback" not in caplog.text


def test_indicator_request_is_answered_after_a_resume() -> None:
    app, bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=ind") as ws:
            _subscribe_and_quote(ws, bus)
        with client.websocket_connect("/api/stream?stream=ind") as ws:
            item = {"instrument": "NSE:RELIANCE", "interval": "1m", "ids": ["sma"]}
            ws.send_json({"type": "indicator-sub", "indicators": [item]})
            assert _types_until_stats(ws) == ["stream_opened", "indicator-subscribed", "stats"]


@pytest.mark.parametrize("attached", ["before_the_cleanup", "during_the_cleanup"])
def test_replaced_session_does_not_stop_the_new_replay(attached: str, monkeypatch) -> None:  # noqa: ANN001
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    price = Price(Decimal("100"))
    candle = Candle(
        instrument=Equity.of("NSE", "TEST"),
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=price, high=price, low=price, close=price),
        volume=Quantity(Decimal("10")),
        timestamp=datetime(2026, 1, 5, 9, 15),
    )
    monkeypatch.setattr(stream_module, "_load_replay_candles", lambda *_a, **_k: (candle,))
    entered, release = threading.Event(), threading.Event()

    def _hold(*_args) -> dict:  # noqa: ANN002
        entered.set()
        release.wait(5)
        return {}

    app, bus = _bus_app()
    app.state.session.broker.quote_batch.side_effect = _hold
    app.state.session.broker.get_quote.return_value = None
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=rp") as old:
        _subscribe_and_quote(old, bus)
        stream = app.state.stream_registry.get("rp")
        if attached == "before_the_cleanup":
            old.send_json({"type": "snapshot"})
        else:
            close = stream.replay_controller.close

            async def _slow_close() -> None:
                await asyncio.to_thread(_hold)
                await close()

            stream.replay_controller.close = _slow_close
            old.close()
        assert entered.wait(2)
        with client.websocket_connect("/api/stream?stream=rp") as new:
            new.send_json(
                {"type": "replay-start", "instrument": "NSE:TEST", "interval": "1m", "paused": True}
            )
            _read_until(new, lambda f: f["type"] == "replay-started")
            release.set()
            assert _wait_for(lambda: stream.attach_count == 1)  # the old session has ended
            new.send_json({"type": "replay-resume"})
            answer = _read_until(new, lambda f: f["type"] in ("replay-resumed", "replay-error"))
            assert answer["type"] == "replay-resumed"


# ---------------------------------------------------------------------------
# T2 socket-level: live + replay against one schema
# ---------------------------------------------------------------------------


def test_replay_and_live_streams_validate_against_one_schema(monkeypatch) -> None:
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
        def __init__(self, _base_path, **_kw) -> None:
            pass

        def read(self, *_a, **_k):
            return _lake_frame(candles)

        def date_range(self, _symbol):
            return None

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)

    app, bus = _bus_app()
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=schema1") as ws:
            ws._receive_timeout = 5
            ws.send_json(
                {"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"}
            )
            ack = _read_until(ws, lambda f: f["type"] == "subscribed")
            validate_envelope(ack)
            _publish_quote(bus, "RELIANCE", "100")
            quote = _read_until(ws, lambda f: f["type"] == "quote")
            env = validate_envelope(quote)
            assert env.type == "quote"
            assert env.stream == "schema1"

            ws.send_json(
                {
                    "type": "replay-start",
                    "instrument": "NSE:TEST",
                    "interval": "1m",
                    "speed": 1.0,
                    "ticks_per_bar": 2,
                }
            )
            started = _read_until(ws, lambda f: f["type"] == "replay-started")
            renv = validate_envelope(started)
            assert renv.source == "replay"
            assert renv.stream == f"run:{started['run_id']}"
            assert renv.seq == 1  # independent run seq space
            bar = _read_until(ws, lambda f: f["type"] == "bar")
            benv = validate_envelope(bar)
            assert benv.stream == renv.stream
            assert benv.seq >= 2
            ws.send_json({"type": "replay-stop"})
