"""W3B T4/C10: one broker session — core adapter reused, no second boot."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from tradex_market_data.config import GatewayConfig
from tradex_market_data.feed.broker_runtime import _boot_session, build_runtimes


def test_one_broker_session_after_merge() -> None:
    core_broker = MagicMock(name="core_dhan_adapter")
    factory = MagicMock(side_effect=AssertionError("second session boot attempted"))
    runtimes = build_runtimes(
        GatewayConfig(brokers=("dhan",)),
        brokers={"dhan": core_broker},
        session_factory=factory,
    )
    assert runtimes["dhan"].broker is core_broker
    factory.assert_not_called()

    session = SimpleNamespace(broker=core_broker)
    runtimes2 = build_runtimes(
        GatewayConfig(brokers=("dhan",)), sessions={"dhan": session}
    )
    assert runtimes2["dhan"].broker is core_broker
    assert runtimes2["dhan"]._session is session


def test_boot_session_uses_injected_data_only_boot(monkeypatch) -> None:
    seen = {}

    def fake_boot(config):
        seen["config"] = config
        return SimpleNamespace(broker=object())

    monkeypatch.setenv("TRADEX_LIVE_ORDERS_ENABLED", "true")
    session = _boot_session("dhan", boot=fake_boot)
    assert session.broker is not None
    assert seen["config"].live_orders_enabled is False
