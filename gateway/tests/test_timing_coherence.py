"""C12 timing-budget coherence + C11 status contract (workstream T32).

The incident's root cause was five independently-chosen timers. These tests
pin the ordering invariants across components so a future edit cannot
silently reintroduce timescale incoherence (e.g. halt firing before the
stale window that feeds it has even elapsed).
"""

from __future__ import annotations

import pytest

from tradex_brokers.common.ws_shared import WS_PING_INTERVAL, WS_PING_TIMEOUT
from tradex_gateway.config import GatewayConfig


def test_production_defaults_are_coherent():
    cfg = GatewayConfig.from_env({"GATEWAY_ALLOW_ANON": "true"}).validate()
    # Halt grace must outlast a full stale-detection window.
    assert cfg.halt_after_seconds >= cfg.stale_after_seconds
    # Dead-socket detection (ping + timeout) must not exceed 2x the stale
    # window the supervisor uses — otherwise the supervisor always switches
    # before the broker layer can even notice a dead socket.
    assert WS_PING_INTERVAL + WS_PING_TIMEOUT <= 2 * cfg.stale_after_seconds


def test_incoherent_halt_window_is_rejected_at_boot():
    with pytest.raises(ValueError, match="GATEWAY_HALT_AFTER_SECONDS"):
        GatewayConfig.from_env(
            {
                "GATEWAY_ALLOW_ANON": "true",
                "GATEWAY_STALE_AFTER_SECONDS": "30",
                "GATEWAY_HALT_AFTER_SECONDS": "10",
            }
        ).validate()


def test_negative_halt_window_is_rejected():
    with pytest.raises(ValueError, match="GATEWAY_HALT_AFTER_SECONDS"):
        GatewayConfig(halt_after_seconds=-1.0, api_key="k").validate()
