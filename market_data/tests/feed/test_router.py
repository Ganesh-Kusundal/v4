from __future__ import annotations

import logging

import pytest
from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_domain.errors import (
    AuthenticationError,
    BrokerUnavailableError,
    BudgetExhaustedError,
    ConnectionTimeoutError,
    InstrumentNotFoundError,
    RateLimitError,
    SDKError,
)
from tradex_market_data.errors import (
    BrokerUnavailable,
    BudgetExhausted,
    InstrumentNotFound,
    NoHealthyBroker,
)
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter


def _router(
    clock: FakeClock, *brokers: FakeBroker, primary_history: str = "upstox"
) -> MarketDataRouter:
    runtimes = {broker.name: BrokerRuntime(broker.name, broker, clock=clock) for broker in brokers}
    return MarketDataRouter(gateway_config(primary_history=primary_history), runtimes, clock=clock)


def test_primary_failure_fails_over_to_secondary():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def call(broker):
        if broker is dhan:
            raise RateLimitError("429")
        return "secondary"

    router = _router(clock, dhan, upstox, primary_history="dhan")
    result, name = router.call("history", call)
    assert result == "secondary"
    assert name == "upstox"
    # The primary is cooling down for the configured window.
    assert router.call("history", lambda _: "secondary")[1] == "upstox"


def test_all_brokers_failing_raises_no_healthy_broker():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def call(_):
        raise RateLimitError("429")

    router = _router(clock, dhan, upstox)
    with pytest.raises(NoHealthyBroker) as excinfo:
        router.call("history", call)
    assert excinfo.value.retry_after is not None


def test_instrument_not_found_does_not_cool_down():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    calls = {"count": 0}

    def call(_):
        calls["count"] += 1
        if calls["count"] == 1:
            raise InstrumentNotFoundError("unknown")
        return "ok"

    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(primary_history="dhan"), runtimes, clock=clock)
    result, name = router.call("history", call)
    assert result == "ok"
    assert name == "upstox"
    assert runtimes["dhan"].health.snapshot()["history"]["available"] is True


def test_broker_unavailable_maps_to_gateway_error():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def call(_):
        raise RuntimeError("boom")

    router = _router(clock, dhan, upstox)
    with pytest.raises(BrokerUnavailable):
        router.call("history", call)


@pytest.mark.parametrize(
    ("failure", "cooldown"),
    [
        (RateLimitError("429"), 30.0),
        (ConnectionTimeoutError("timeout"), 15.0),
        (BrokerUnavailableError("down"), 15.0),
        (AuthenticationError("denied"), 60.0),
        (SDKError("sdk"), 5.0),
        (RuntimeError("unexpected"), 5.0),
    ],
)
def test_failure_policy_cools_the_failed_broker_for_the_tabled_window(
    failure: Exception, cooldown: float
):
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(primary_history="dhan"), runtimes, clock=clock)

    def call(broker):
        if broker is dhan:
            raise failure
        return "ok"

    assert router.call("history", call) == ("ok", "upstox")
    snapshot = runtimes["dhan"].health.snapshot()["history"]
    assert snapshot["available"] is False
    assert snapshot["cooldown_seconds"] == cooldown


def test_unknown_instrument_message_is_canonical():
    clock = FakeClock()
    dhan = FakeBroker("dhan")
    upstox = FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(broker):
        raise InstrumentNotFoundError("no provider key for NSE:NONEXISTENT123")

    with pytest.raises(InstrumentNotFound) as excinfo:
        router.call("quotes", call)
    assert "provider key" not in excinfo.value.message
    assert excinfo.value.message == "unknown instrument"


def test_broker_failure_message_hides_exception_text():
    clock = FakeClock()
    dhan = FakeBroker("dhan")
    upstox = FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(broker):
        raise RateLimitError("https://api.example.com/secret?key=abc rate limited")

    with pytest.raises(NoHealthyBroker) as excinfo:
        router.call("quotes", call)
    assert "api.example.com" not in excinfo.value.message
    assert "secret" not in excinfo.value.message


class _UnmappedBrokerFailure(Exception):
    """A failure class the policy table does not name: what an SDK bump produces."""


def test_an_unmapped_broker_failure_logs_the_class_name_not_its_text(caplog):
    """The wire is canonical (test above), so the log is the only place this text goes.

    An unmapped failure fires at provider-failure rate for exactly the exceptions the
    table has never heard of, and such an exception's message is the broker's own —
    endpoint and request token included.
    """
    clock = FakeClock()
    runtimes = _runtimes(FakeBroker("dhan"), clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(_broker):
        raise _UnmappedBrokerFailure(
            "429 https://api.example.com/v2/quote?access_token=SECRETFAKE rate limited"
        )

    with caplog.at_level(logging.WARNING, logger="tradex_market_data.feed.router"):
        with pytest.raises(BrokerUnavailable):
            router.call("quotes", call)
    assert "_UnmappedBrokerFailure" in caplog.text
    assert "SECRETFAKE" not in caplog.text
    assert "api.example.com" not in caplog.text
    # The class name is still what the health surface carries, and still benches.
    snapshot = runtimes["dhan"].health.snapshot()["quotes"]
    assert snapshot["last_error"] == "_UnmappedBrokerFailure"
    assert snapshot["available"] is False


def test_benching_a_broker_is_logged_by_class_name(caplog):
    clock = FakeClock()
    runtimes = _runtimes(FakeBroker("dhan"), clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(_broker):
        raise RateLimitError("secret-token")

    with caplog.at_level(logging.WARNING, logger="tradex_market_data.feed.router"):
        with pytest.raises(NoHealthyBroker):
            router.call("quotes", call)
        # Refused while benched: no second bench, no second line.
        with pytest.raises(NoHealthyBroker):
            router.call("quotes", call)
    assert caplog.text.count("RateLimitError") == 1
    assert "benched dhan for quotes after RateLimitError: 30s" in caplog.text
    assert "secret-token" not in caplog.text


def _runtimes(*brokers: FakeBroker, clock: FakeClock) -> dict:
    return {broker.name: BrokerRuntime(broker.name, broker, clock=clock) for broker in brokers}


class _StatedRateLimit(RateLimitError):
    """A rate limit that declares its own wait, as an adapter reading ``Retry-After`` does."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _stated_wait(seconds: float) -> RateLimitError:
    return _StatedRateLimit("429", seconds)


def test_a_stated_retry_after_benches_no_longer_than_the_clamp():
    """A provider's ``Retry-After`` is believed, up to ``MAX_STATED_COOLDOWN``.

    One header is the provider's word, not the gateway's policy: an absurd value
    would bench the runtime for days and answer the caller with the same wait,
    because the wire ``retry_after`` is read back out of the health bookkeeping.
    """
    clock = FakeClock()
    runtimes = _runtimes(FakeBroker("dhan"), FakeBroker("upstox"), clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)
    failure = _stated_wait(100_000.0)

    def call(_broker: FakeBroker) -> str:
        raise failure

    with pytest.raises(NoHealthyBroker) as excinfo:
        router.call("quotes", call)
    assert excinfo.value.retry_after == 300.0
    for runtime in runtimes.values():
        snapshot = runtime.health.snapshot()["quotes"]
        assert snapshot["cooldown_seconds"] == 300.0
        assert snapshot["last_error"] == "_StatedRateLimit"  # the class, never the text


def test_a_stated_retry_after_inside_the_clamp_still_overrides_the_table():
    clock = FakeClock()
    runtimes = _runtimes(FakeBroker("dhan"), FakeBroker("upstox"), clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)
    failure = _stated_wait(12.0)

    def call(_broker: FakeBroker) -> str:
        raise failure

    with pytest.raises(NoHealthyBroker):
        router.call("quotes", call)
    assert runtimes["dhan"].health.snapshot()["quotes"]["cooldown_seconds"] == 12.0


def test_spent_budget_does_not_bench_the_broker():
    clock = FakeClock()
    runtimes = {
        name: BrokerRuntime(name, FakeBroker(name), clock=clock) for name in ("dhan", "upstox")
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(_):
        raise BudgetExhaustedError("budget", retry_after=42.0)

    with pytest.raises(BudgetExhausted) as excinfo:
        router.call("quotes", call)
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after == 42.0
    for runtime in runtimes.values():
        assert runtime.health.available("quotes") is True
        assert runtime.health.snapshot()["quotes"]["consecutive_failures"] == 0


def test_spent_budget_fails_over_to_the_other_broker():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(broker):
        if broker is upstox:
            raise BudgetExhaustedError("budget", retry_after=12.5)
        return "secondary"

    assert router.call("quotes", call) == ("secondary", "dhan")
