"""R12: the flap guard measures socket lifetime (open -> death), not the gap
between two opens. With base_delay >= grace the old check reset on every cycle."""
from __future__ import annotations

import threading
import time

import pytest

from tradex_brokers.common.ws_reconnect import AutoReconnectMixin, WSReconnectManager


@pytest.fixture(autouse=True)
def _no_refusal_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests pin the grace-period flap guard. The refusal rule (896ba3c9)
    # is pinned in test_stream_reconnect_harness.py.
    monkeypatch.setattr("tradex_brokers.common.ws_reconnect._REFUSED_SECONDS", 0.0)


class _Sock:
    def close(self) -> None:
        pass


class _Backend(AutoReconnectMixin):
    def __init__(self, grace: float) -> None:
        self._ws = None
        self._closing = False
        self._state_lock = threading.RLock()
        self._connect_lock = threading.Lock()
        self._ws_factory = object()
        self._init_reconnect(grace_seconds=grace)
        self._reconnect = WSReconnectManager(
            max_retries=1, base_delay=0.1, max_delay=1.0, jitter=False
        )

    def _open_socket(self):
        return _Sock()

    def _resubscribe(self, ws) -> None:
        pass

    def drop(self) -> None:
        with self._state_lock:
            self._ws = None
        self._schedule_reconnect()
        t = self._reconnect_thread
        if t is not None:
            t.join(5)


def test_instantly_dying_socket_keeps_escalating_when_delay_exceeds_grace():
    b = _Backend(grace=0.05)  # base_delay 0.1 > grace
    for _ in range(4):
        b.drop()
    assert b._reconnect.attempt_count == 4


def test_socket_that_outlives_grace_resets_backoff():
    b = _Backend(grace=0.05)
    b.drop()
    b.drop()
    assert b._reconnect.attempt_count == 2
    time.sleep(0.1)  # this socket lives past grace before dying
    b.drop()
    assert b._reconnect.attempt_count == 0  # reset by the worker
