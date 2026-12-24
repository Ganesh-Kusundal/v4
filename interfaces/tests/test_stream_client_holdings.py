"""Each stream releases only its own feed holdings, and failures are not silent."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes import stream as stream_module
from tradex_market_data.feed.service import MarketFeed
from tradex_runtime.metrics import MetricsRegistry

from interfaces.tests.test_stream_registry_resume import (
    _publish_quote,
    _read_until,
    _types_until_stats,
    _wait_for,
)
from runtime.tests.test_market_feed import _FakeBroker, _make


def _feed_app(grace: float = 30.0) -> tuple[FastAPI, MarketFeed]:
    feed, _, bus = _make(_FakeBroker(has_depth_30=True))
    session = MagicMock()
    session.state, session.bus, session.mode, session.market_feed = "READY", bus, "paper", feed
    app = create_app(session=session)
    app.state.stream_detach_grace_seconds = grace
    return app, feed


def _subscribe(ws, depth: str) -> dict:
    ws.send_json({"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": depth})
    return _read_until(ws, lambda f: f["type"] in ("subscribed", "error"))


def _next(ws, wanted: str) -> dict:
    """The next frame of this type, or the stats answer if none came first."""
    ws.send_json({"type": "stats"})
    return _read_until(ws, lambda f: f["type"] in (wanted, "stats"))


def test_depth_survives_a_quote_client_and_its_grace_period() -> None:
    app, feed = _feed_app(grace=0.05)
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=book") as book:
        _subscribe(book, "30")
        with client.websocket_connect("/api/stream?stream=prices") as prices:
            _subscribe(prices, "off")
        time.sleep(0.4)
        assert feed.depth_enabled is True


def test_refused_resubscribe_keeps_the_stream(monkeypatch, caplog) -> None:
    app, feed = _feed_app()
    url = "/api/stream?stream=a"
    with caplog.at_level("INFO"), TestClient(app) as client, client.websocket_connect(url) as ws:
        _subscribe(ws, "off")
        monkeypatch.setattr(feed, "subscribe", MagicMock(side_effect=RuntimeError("down")))
        assert _subscribe(ws, "30")["type"] == "error"
        assert caplog.text.count("stream subscribed") == 1
        _publish_quote(app.state.session.bus, "RELIANCE", "101")
        assert _next(ws, "quote").get("ltp") == "101"


def test_failed_release_is_logged(monkeypatch, caplog) -> None:
    app, _ = _feed_app(grace=0.05)
    with TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=a") as ws:
            _subscribe(ws, "off")
            monkeypatch.setattr(
                app.state.feed_registry, "unsubscribe", MagicMock(side_effect=RuntimeError("boom"))
            )
        time.sleep(0.4)
    assert "stream release failed client=a#" in caplog.text
    assert "stream released" not in caplog.text


def test_blocked_registry_does_not_freeze_the_loop_on_eviction() -> None:
    app, feed = _feed_app(grace=0.05)
    held, free, gave_up = threading.Event(), threading.Event(), threading.Event()

    def _hold_lock() -> None:  # another client stuck in a broker call
        with app.state.feed_registry._lock:
            held.set()
            if not free.wait(2.0):
                gave_up.set()

    holder = threading.Thread(target=_hold_lock)
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=b") as other:
        with client.websocket_connect("/api/stream?stream=a") as ws:
            _subscribe(ws, "off")
            holder.start()
            assert held.wait(1.0)
        try:
            time.sleep(0.2)  # the grace expires while the lock is held
            assert _next(other, "stats")["type"] == "stats"
            assert not gave_up.is_set()
        finally:
            free.set()
            holder.join()
        deadline = time.monotonic() + 2.0
        while feed.instruments and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not feed.instruments


def test_late_release_spares_a_new_stream_of_the_same_name(monkeypatch) -> None:
    app, feed = _feed_app(grace=0.05)
    entered, gate, done = threading.Event(), threading.Event(), threading.Event()
    with TestClient(app) as client:
        release = app.state.feed_registry.unsubscribe

        def _late(*args, **kwargs) -> None:
            entered.set()
            gate.wait(2.0)
            release(*args, **kwargs)
            done.set()

        monkeypatch.setattr(app.state.feed_registry, "unsubscribe", _late)
        with client.websocket_connect("/api/stream?stream=a") as ws:
            _subscribe(ws, "off")
        assert entered.wait(2.0)
        with client.websocket_connect("/api/stream?stream=a") as ws:
            _subscribe(ws, "off")
            gate.set()
            assert done.wait(2.0)
            assert feed.instruments


def test_clients_are_told_when_depth_stops(monkeypatch) -> None:
    monkeypatch.setattr(stream_module, "FEED_STATUS_POLL_SECONDS", 0.05)
    app, feed = _feed_app()
    with TestClient(app) as client, client.websocket_connect("/api/stream?stream=a") as ws:
        _subscribe(ws, "30")
        time.sleep(0.2)
        feed.stop_depth()
        time.sleep(0.2)
        frame = _next(ws, "feed_status")
        assert frame["type"] == "feed_status"
        assert frame["depth_active"] is False


def test_log_names_the_client(caplog) -> None:
    app, _ = _feed_app(grace=0.05)
    app.state.session.metrics = metrics = MetricsRegistry()
    with caplog.at_level("INFO"), TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=orderflow-book") as ws:
            _subscribe(ws, "30")
            assert metrics.get("stream_clients") == 1
            ws.send_json({"type": "unsubscribe", "instruments": ["NSE:RELIANCE"]})
            _read_until(ws, lambda f: f["type"] == "unsubscribed")
        time.sleep(0.4)
    assert metrics.get("stream_clients") == 0
    for event in ("opened", "subscribed", "unsubscribed", "detached", "released"):
        assert f"stream {event} client=orderflow-book" in caplog.text


def test_takeover_is_logged_and_the_old_socket_does_not_detach(caplog) -> None:
    app, _ = _feed_app()
    app.state.session.metrics = metrics = MetricsRegistry()
    with caplog.at_level("INFO"), TestClient(app) as client:
        with client.websocket_connect("/api/stream?stream=a") as old:
            _subscribe(old, "off")
            with client.websocket_connect("/api/stream?stream=a") as new:
                _next(new, "stats")
                old.close()
                time.sleep(0.2)  # the old socket's cleanup runs
                assert "stream superseded client=a#" in caplog.text
                assert "resumed=True" in caplog.text
                assert "stream detached" not in caplog.text
                assert metrics.get("stream_clients") == 1


def _hold_first_subscribe(app: FastAPI, monkeypatch, *, fails: bool):
    """The first registry subscribe waits for ``release``, then fails or goes through."""
    entered, release = threading.Event(), threading.Event()
    real = app.state.feed_registry.subscribe

    def _held(*args, **kwargs):
        if entered.is_set():
            return real(*args, **kwargs)
        entered.set()
        release.wait(5)
        if fails:
            raise RuntimeError("down")
        return real(*args, **kwargs)

    monkeypatch.setattr(app.state.feed_registry, "subscribe", _held)
    return entered, release


def test_late_failure_of_a_replaced_session_keeps_the_new_selection(monkeypatch) -> None:
    app, feed = _feed_app(grace=0.05)
    url = "/api/stream?stream=a"
    with TestClient(app) as client:
        with client.websocket_connect(url) as old:
            entered, release = _hold_first_subscribe(app, monkeypatch, fails=True)
            old.send_json({"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"})
            assert entered.wait(2)
            stream = app.state.stream_registry.get("a")
            with client.websocket_connect(url) as new:
                assert _subscribe(new, "off")["type"] == "subscribed"
                release.set()
                assert _wait_for(lambda: stream.attach_count == 1)  # the old session has ended
                _publish_quote(app.state.session.bus, "RELIANCE", "101")
                ltp = _next(new, "quote").get("ltp")
        released = _wait_for(lambda: not feed.instruments)
    assert (ltp, released) == ("101", True)


@pytest.mark.parametrize("fails", [True, False])
def test_late_answer_of_a_replaced_session_is_not_sent(fails: bool, monkeypatch) -> None:
    app, _ = _feed_app()
    url = "/api/stream?stream=a"
    with TestClient(app) as client, client.websocket_connect(url) as old:
        entered, release = _hold_first_subscribe(app, monkeypatch, fails=fails)
        old.send_json({"type": "subscribe", "instruments": ["NSE:RELIANCE"], "depth": "off"})
        assert entered.wait(2)
        stream = app.state.stream_registry.get("a")
        with client.websocket_connect(url) as new:
            assert new.receive_json()["type"] == "stream_opened"
            release.set()
            assert _wait_for(lambda: stream.attach_count == 1)  # the old session has ended
            assert _types_until_stats(new) == ["stats"]
            # Nobody asked for the instrument again, so a failure still takes it out.
            assert bool(stream.wanted) is bool(stream.depth_mode) is not fails
