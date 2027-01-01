"""AC-12: every broker WebSocket connect carries a ping/pong keepalive.

A TCP half-open socket blocks ``recv()`` forever with no exception, so the
library-level keepalive is the only thing that turns a silently dead socket
into a reconnect. Both providers expose exactly one ``default_ws_factory``
that every one of their sockets (Dhan order/market/depth, Upstox
portfolio/market) routes through, so asserting on the factory pins the whole
set.

The assertion is on the kwargs actually handed to ``websockets.sync.client
.connect`` — not on a constant — so a later edit that drops the ping params
fails here rather than silently shipping a socket with no heartbeat.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from tradex_brokers.common.ws_shared import WS_PING_INTERVAL, WS_PING_TIMEOUT
from tradex_brokers.dhan import ws_streams as dhan_ws
from tradex_brokers.upstox import ws_streams as upstox_ws


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False

    def send(self, data: str) -> None:
        self.sent.append(data)

    def recv(self, *args: Any, **kwargs: Any) -> str:
        return "{}"

    def ping(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def recorded_connect(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Patch ``websockets.sync.client.connect`` and record every call's kwargs.

    The broker factories do ``from websockets.sync.client import connect``
    *inside* the function body, so patching the module attribute is enough
    for the import to pick up the double.
    """
    calls: list[dict[str, Any]] = []

    def _connect(url: str, **kwargs: Any) -> _FakeSocket:
        calls.append({"url": url, **kwargs})
        return _FakeSocket()

    client = types.ModuleType("websockets.sync.client")
    client.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "websockets.sync.client", client)
    return calls


@pytest.mark.parametrize(
    "factory",
    [dhan_ws.default_ws_factory, upstox_ws.default_ws_factory],
    ids=["dhan", "upstox"],
)
def test_default_ws_factory_sends_ping_and_timeout(
    factory: Any, recorded_connect: list[dict[str, Any]]
) -> None:
    factory("wss://example.invalid/feed")

    assert len(recorded_connect) == 1
    call = recorded_connect[0]
    assert call["ping_interval"] == WS_PING_INTERVAL == 10.0
    assert call["ping_timeout"] == WS_PING_TIMEOUT == 30.0


@pytest.mark.parametrize(
    "factory",
    [dhan_ws.default_ws_factory, upstox_ws.default_ws_factory],
    ids=["dhan", "upstox"],
)
def test_default_ws_factory_keeps_max_size(
    factory: Any, recorded_connect: list[dict[str, Any]]
) -> None:
    """The heartbeat must be additive — the existing frame cap stays."""
    factory("wss://example.invalid/feed")

    assert recorded_connect[0]["max_size"] == 2**20


@pytest.mark.parametrize(
    "factory",
    [dhan_ws.default_ws_factory, upstox_ws.default_ws_factory],
    ids=["dhan", "upstox"],
)
def test_default_ws_factory_does_not_silence_heartbeat(
    factory: Any, recorded_connect: list[dict[str, Any]]
) -> None:
    """Negative control: ping_timeout=0/None would disable pong checking.

    ``ping_timeout=None`` tells the library to wait forever for a pong — the
    exact half-open behaviour this lane exists to prevent — so the positive
    value is pinned explicitly rather than merely "present".
    """
    factory("wss://example.invalid/feed")

    call = recorded_connect[0]
    assert call["ping_timeout"] not in (None, 0)
    assert call["ping_interval"] not in (None, 0)


def test_guard_ping_teardown_acquires_protocol_mutex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """acknowledge_pending_pings must acquire protocol_mutex like ping/acknowledge_pings."""
    import threading
    import time

    from tradex_brokers.common.ws_shared import _guard_ping_teardown

    class _FakeTeardownSocket:
        def __init__(self) -> None:
            self.protocol_mutex = threading.Lock()
            self.pong_waiters: dict[bytes, tuple[threading.Event, float, bool]] = {}
            self.observed_locked_states: list[bool] = []

        def ping(self, data: bytes) -> threading.Event:
            with self.protocol_mutex:
                ev = threading.Event()
                self.pong_waiters[data] = (ev, time.monotonic(), True)
                return ev

        def acknowledge_pings(self, data: bytes) -> None:
            with self.protocol_mutex:
                if data in self.pong_waiters:
                    ev, _, _ = self.pong_waiters.pop(data)
                    ev.set()

        def acknowledge_pending_pings(self) -> None:
            self.observed_locked_states.append(self.protocol_mutex.locked())
            for ev, _, ack_on_close in self.pong_waiters.values():
                if ack_on_close:
                    ev.set()
            self.pong_waiters.clear()

    sock = _FakeTeardownSocket()
    wrapped = _guard_ping_teardown(sock)
    assert wrapped is sock

    ev = sock.ping(b"1234")
    sock.acknowledge_pending_pings()
    assert sock.observed_locked_states == [True]
    assert ev.is_set()
    assert sock.pong_waiters == {}

    # Concurrent ping/acknowledge_pings alongside acknowledge_pending_pings must not race.
    errors: list[BaseException] = []
    stop = threading.Event()

    def _pinger() -> None:
        try:
            i = 0
            while not stop.is_set() and i < 200:
                payload = i.to_bytes(4, "big")
                sock.ping(payload)
                sock.acknowledge_pings(payload)
                i += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _closer() -> None:
        try:
            for _ in range(200):
                sock.acknowledge_pending_pings()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=_pinger)
    t2 = threading.Thread(target=_closer)
    t1.start()
    t2.start()
    t2.join()
    stop.set()
    t1.join()

    assert errors == []
    assert all(sock.observed_locked_states)

    # Also verify default_ws_factory applies _guard_ping_teardown to returned sockets.
    client = types.ModuleType("websockets.sync.client")
    returned = _FakeTeardownSocket()
    client.connect = lambda url, **kwargs: returned  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "websockets.sync.client", client)

    from tradex_brokers.common.ws_shared import default_ws_factory

    ws = default_ws_factory("wss://example.invalid/feed")
    ws.acknowledge_pending_pings()
    assert returned.observed_locked_states == [True]
