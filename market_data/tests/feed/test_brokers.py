import subprocess
import sys

from gateway_support import FakeBroker, FakeSession, gateway_config
from tradex_market_data.feed import broker_runtime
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


def test_runtime_construction_rejects_incompatible_contracts(tmp_path):
    source = tmp_path / "contracts.py"
    source.write_text(
        '''\
from typing import assert_type

from tradex_brokers.common.base import BaseBroker
from tradex_brokers.dhan.adapter import DhanBroker
from tradex_brokers.paper.adapter import PaperBroker
from tradex_brokers.upstox.adapter import UpstoxBroker
from tradex_config.schema import AppConfig
from tradex_domain.capabilities import BrokerCapabilities
from tradex_domain.protocols import BrokerAdapter
from tradex_domain.wire import InstrumentRegistry
from tradex_market_data.config import GatewayConfig
from tradex_market_data.feed.broker_runtime import BrokerRuntime, build_runtimes
from tradex_market_data.yahoo import YahooBroker, YahooRuntime
from tradex_runtime.session_impl import TradingSession

def real_adapters(dhan: DhanBroker, upstox: UpstoxBroker, paper: PaperBroker,
                  yahoo: YahooBroker, session: TradingSession, adapter: BrokerAdapter) -> None:
    BrokerRuntime("dhan", dhan, session=session)
    BrokerRuntime("upstox", upstox)
    BrokerRuntime("paper", paper)
    YahooRuntime("yahoo", yahoo)
    assert_type(dhan.registry, InstrumentRegistry)
    assert_type(upstox.registry, InstrumentRegistry)
    assert_type(paper.registry, InstrumentRegistry)
    assert_type(adapter.registry, InstrumentRegistry)
    assert_type(YahooRuntime("yahoo", yahoo).broker, YahooBroker | None)

class Broker:
    def close(self) -> None:
        pass

class Session:
    broker = Broker()
    def stop(self) -> None:
        pass

config = GatewayConfig(brokers=("dhan",))
broker = Broker()
session = Session()
BrokerRuntime("dhan", broker, session=session)
build_runtimes(config, brokers={"dhan": broker}, sessions={"dhan": session})
build_runtimes(config, session_factory=lambda name: session)

def boot(config: AppConfig) -> Session:
    return session

build_runtimes(config, boot=boot)
BaseBroker(capabilities=BrokerCapabilities(), registry=object())  # type: ignore[arg-type]
BrokerRuntime("dhan", object())  # type: ignore[arg-type]
BrokerRuntime("dhan", broker, session=object())  # type: ignore[arg-type]
build_runtimes(config, brokers={"dhan": object()})  # type: ignore[dict-item]
build_runtimes(config, sessions={"dhan": object()})  # type: ignore[dict-item]

def bad_factory(name: str) -> object:
    return object()

def bad_boot(config: AppConfig) -> object:
    return object()

build_runtimes(config, session_factory=bad_factory)  # type: ignore[arg-type]
build_runtimes(config, boot=bad_boot)  # type: ignore[arg-type]
''',
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--follow-imports=silent",
         "--ignore-missing-imports", "--warn-unused-ignores", "--no-incremental",
         "--cache-dir", str(tmp_path / "cache"), broker_runtime.__file__, str(source)],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
