from gateway_support import FakeBroker, FakeSession, gateway_config
from tradex_market_data.feed.broker_runtime import BrokerRuntime, build_runtimes


def test_build_runtimes_uses_session_factory_and_exposes_session_broker():
    broker = FakeBroker("dhan")
    session = FakeSession(broker)
    runtimes = build_runtimes(
        gateway_config(brokers=("dhan",)), session_factory=lambda name: session
    )
    assert runtimes["dhan"].broker is broker
    assert runtimes["dhan"].available


def test_runtime_close_stops_the_session():
    broker = FakeBroker("dhan")
    session = FakeSession(broker)
    runtime = BrokerRuntime("dhan", broker, session=session)
    runtime.close()
    assert session.stopped


def test_failed_session_boot_leaves_broker_unavailable():
    def boom(name):
        raise RuntimeError("boot failed")

    runtimes = build_runtimes(gateway_config(brokers=("dhan",)), session_factory=boom)
    assert runtimes["dhan"].available is False
    assert runtimes["dhan"].error is not None


def test_session_config_forces_order_operations_off(monkeypatch):
    from tradex_market_data.feed.broker_runtime import _session_config

    monkeypatch.setenv("TRADEX_LIVE_ORDERS_ENABLED", "true")
    assert _session_config("dhan").live_orders_enabled is False


def test_runtime_reports_its_registered_limiter_budget():
    from tradex_domain.rate_limiting import (
        MultiBucketRateLimiter,
        RateLimitConfig,
        clear_registered_limiters,
        register_limiter,
    )

    clear_registered_limiters()
    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000)
    limiter = register_limiter(
        "upstox", MultiBucketRateLimiter(default=cfg, buckets={"quotes": cfg})
    )
    limiter.acquire("quotes")
    runtime = BrokerRuntime("upstox", FakeBroker("upstox"))
    assert runtime.budget()["quotes"]["admitted"] == 1
    assert BrokerRuntime("dhan", FakeBroker("dhan")).budget() is None
    clear_registered_limiters()


def test_gateway_session_boot_skips_the_tape_continuity_gate(monkeypatch):
    """W3B T4: market_data must not import runtime.data_only.

    The boot half is injected by the composition root (runtime owns it);
    ``_boot_session`` only supplies the data-only serve config to the
    injected callable, never the full ``startup.boot``.
    """
    from types import SimpleNamespace

    from tradex_market_data.feed import broker_runtime as gateway_brokers

    seen = {}

    class _Session:
        broker = object()

    def fake_boot_data_only(config):
        seen["config"] = config
        return _Session()

    monkeypatch.setattr(
        gateway_brokers,
        "_session_config",
        lambda name: SimpleNamespace(feed_instruments=None),
    )

    assert gateway_brokers._boot_session("dhan", boot=fake_boot_data_only) is not None
    assert seen["config"] is not None
