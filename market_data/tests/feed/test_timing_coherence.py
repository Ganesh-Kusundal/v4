"""C12 timing-budget coherence + C11 status contract (workstream T32).

The incident's root cause was five independently-chosen timers. These tests
pin the ordering invariants across components so a future edit cannot
silently reintroduce timescale incoherence (e.g. halt firing before the
stale window that feeds it has even elapsed).
"""

from __future__ import annotations

import pytest

from tradex_brokers.common.ws_shared import WS_PING_INTERVAL, WS_PING_TIMEOUT
from tradex_market_data.config import GatewayConfig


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


# --- the rest of the C12 table (T32 remainder) ----------------------------
#
# The switch ladder and the breaker ladder were class constants inside the hub,
# so the budget could not be read, reviewed or retuned as one table — which is
# how five timers came to disagree during the 19:48 flap. They are config now.
#
# The card also asked for `halt_after > max breaker cooldown`. That one is
# deliberately not enforced: the 15→120s ladder outliving the 60s halt grace is
# correct, because HALTED is a client-visible degradation while a cooldown is a
# broker bench expiry. Requiring halt to outlast the ceiling would have forced
# the shipped Phase 0 grace above 120s, i.e. a behaviour change to a mitigation
# this workstream must not re-litigate. Recorded as a contract amendment.


def test_c12_budget_ships_as_one_reviewed_table():
    cfg = GatewayConfig(api_key="k")
    assert cfg.switch_delays_seconds == (10.0, 20.0, 40.0, 60.0)
    assert cfg.breaker_base_cooldown_seconds == 15.0
    assert cfg.breaker_max_cooldown_seconds == 120.0


def test_c12_budget_rows_read_from_the_environment():
    cfg = GatewayConfig.from_env(
        {
            "GATEWAY_ALLOW_ANON": "true",
            "GATEWAY_SWITCH_DELAYS_SECONDS": "4, 9, 25",
            "GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS": "20",
            "GATEWAY_BREAKER_MAX_COOLDOWN_SECONDS": "90",
        }
    ).validate()
    assert cfg.switch_delays_seconds == (4.0, 9.0, 25.0)
    assert cfg.breaker_base_cooldown_seconds == 20.0
    assert cfg.breaker_max_cooldown_seconds == 90.0


def test_unset_budget_rows_keep_the_defaults():
    """A partial environment must not zero a rung of the ladder."""
    cfg = GatewayConfig.from_env(
        {"GATEWAY_ALLOW_ANON": "true", "GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS": "20"}
    ).validate()
    assert cfg.switch_delays_seconds == (10.0, 20.0, 40.0, 60.0)
    assert cfg.breaker_base_cooldown_seconds == 20.0
    assert cfg.breaker_max_cooldown_seconds == 120.0


def test_unparseable_switch_ladder_falls_back_to_the_default():
    cfg = GatewayConfig.from_env(
        {"GATEWAY_ALLOW_ANON": "true", "GATEWAY_SWITCH_DELAYS_SECONDS": "fast,slow"}
    ).validate()
    assert cfg.switch_delays_seconds == (10.0, 20.0, 40.0, 60.0)


def test_shipped_budget_is_coherent_across_the_layers():
    """Ordering is asserted over production defaults, not over any config.

    A test-only rule rather than a boot rejection, because the harness builds
    synthetic configs (a 3600s stale window) that are deliberately incoherent
    against production timing so tests can step without sleeping. What must not
    regress is the table the gateway actually boots with.
    """
    cfg = GatewayConfig(api_key="k").validate()
    # Dead-socket detection must fit inside the stale window that judges it.
    assert WS_PING_INTERVAL + WS_PING_TIMEOUT <= 2 * cfg.stale_after_seconds
    # The first switch retry must not arrive so early that it pre-empts the
    # stale window; the incident retried at 10s against a 15s window.
    assert cfg.switch_delays_seconds[0] >= cfg.stale_after_seconds / 3
    # Escalation must actually escalate.
    ladder = cfg.switch_delays_seconds
    assert all(a <= b for a, b in zip(ladder, ladder[1:]))
    assert cfg.breaker_base_cooldown_seconds <= cfg.breaker_max_cooldown_seconds
    assert cfg.halt_after_seconds >= cfg.stale_after_seconds


@pytest.mark.parametrize(
    ("field", "value", "env_name"),
    [
        ("switch_delays_seconds", (), "GATEWAY_SWITCH_DELAYS_SECONDS"),
        ("switch_delays_seconds", (0.0, 10.0), "GATEWAY_SWITCH_DELAYS_SECONDS"),
        ("switch_delays_seconds", (40.0, 10.0), "GATEWAY_SWITCH_DELAYS_SECONDS"),
        ("breaker_base_cooldown_seconds", 0.0, "GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS"),
        ("breaker_max_cooldown_seconds", 10.0, "GATEWAY_BREAKER_MAX_COOLDOWN_SECONDS"),
    ],
)
def test_incoherent_budget_rung_is_rejected_at_boot(field, value, env_name):
    """``breaker_max`` of 10 is the fifth case only against the shipped base of 15."""
    with pytest.raises(ValueError, match=env_name):
        GatewayConfig(api_key="k", **{field: value}).validate()
