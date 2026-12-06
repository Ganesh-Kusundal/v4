from gateway_support import FakeBroker, FakeSession, gateway_config
from tradex_gateway.brokers import BrokerRuntime, build_runtimes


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
    from tradex_gateway.brokers import _session_config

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
    """The gateway boots via the light data-only entry (T19b severance).

    ``boot_data_only`` has no tape-continuity gate, no strategy wiring and
    no trading spine by construction, so there are no kwargs to pin: the
    pin is that _boot_session goes through data_only.boot_data_only with
    the serve config, never the full startup.boot.
    """
    from types import SimpleNamespace

    from tradex_gateway import brokers as gateway_brokers

    seen = {}

    class _Session:
        broker = object()

    def fake_boot_data_only(config):
        seen["config"] = config
        return _Session()

    monkeypatch.setattr("tradex_runtime.data_only.boot_data_only", fake_boot_data_only)
    monkeypatch.setattr(
        gateway_brokers,
        "_session_config",
        lambda name: SimpleNamespace(feed_instruments=None),
    )

    assert gateway_brokers._boot_session("dhan") is not None
    assert seen["config"] is not None
