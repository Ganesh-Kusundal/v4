from __future__ import annotations

from gateway_support import FakeClock
from tradex_gateway.auth import SlidingWindow, identity_for


def test_identity_prefers_key_then_client_id_then_host():
    assert identity_for("secret", "10.0.0.1", "renkosup") == "key:secret"
    assert identity_for(None, "10.0.0.1", "renkosup") == "client:renkosup"
    assert identity_for(None, "10.0.0.1", "bad id!") == "ip:10.0.0.1"
    assert identity_for(None, None, None) == "ip:unknown"


def test_sliding_window_caps_one_caller_without_touching_another():
    clock = FakeClock(0.0)
    window = SlidingWindow(max_requests=3, window_seconds=60.0, clock=clock)
    assert [window.consume("client:a")[0] for _ in range(3)] == [True, True, True]
    allowed, retry_after = window.consume("client:a")
    assert allowed is False
    assert retry_after == 60.0
    assert window.consume("client:b")[0] is True
    clock.advance(60.0)
    assert window.consume("client:a")[0] is True
