"""A data-only session must not pay the trading tape gate to start.

The gateway boots a live session purely to own the broker (its market feed is
unused — ``LiveHub`` owns subscriptions). Requiring that session to prove tape
continuity made the gateway's ability to serve quotes depend on intraday
datalake history for a tape it never reads. The gate stays for anything that
can submit orders.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from trading.tests.runtime.test_cash_reconciliation import _broker, _cfg


def test_data_only_boot_skips_the_tape_gate(monkeypatch, tmp_path) -> None:
    """No tape named, no history: a data-only boot still reaches READY."""
    from tradex_runtime import startup as sm
    from tradex_runtime.session_impl import SessionState

    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda *a, **k: _broker(Decimal("1000")),
    )
    cfg = _cfg(tmp_path)
    assert cfg.live_orders_enabled is False

    session = sm.boot(cfg, wire_strategies=False, cold_start_feed=False)
    try:
        assert session.state == SessionState.READY
        assert session.market_feed is not None
        assert not session.market_feed.active, (
            "the cold start subscribed the feed despite cold_start_feed=False"
        )
    finally:
        session.stop()


def test_orders_enabled_boot_refuses_to_skip_the_tape_gate(tmp_path) -> None:
    """A session that can submit live orders never gets the gate waived."""
    from tradex_runtime import startup as sm

    cfg = replace(_cfg(tmp_path), live_orders_enabled=True)
    with pytest.raises(ValueError, match="cold_start_feed"):
        sm.boot(cfg, wire_strategies=False, cold_start_feed=False)
