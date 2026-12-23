from __future__ import annotations

import threading
import time

import pytest
from tradex_domain.rate_limiting import (
    AcquireResult,
    MultiBucketRateLimiter,
    RateLimitConfig,
    clear_registered_limiters,
    limiter_from_table,
    register_limiter,
    registered_limiter,
)

from tradex_brokers.common.rate_table import DHAN_RATE_TABLE
from tradex_brokers.common.resilience import limiter_for_provider


def _fast() -> RateLimitConfig:
    return RateLimitConfig(rate_per_second=1000.0, capacity=1000, cooldown_seconds=60.0)


def _windowed(pace: bool) -> MultiBucketRateLimiter:
    return MultiBucketRateLimiter(
        default=_fast(),
        buckets={"quotes": _fast()},
        extra_windows={"quotes": [(2, 0.2)]},
        pace_windows={"quotes"} if pace else None,
    )


def test_full_window_is_paced_when_it_can_wait() -> None:
    limiter = _windowed(pace=True)
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    started = time.monotonic()
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    assert time.monotonic() - started >= 0.15
    row = limiter.budget_snapshot()["quotes"]
    assert (row["admitted"], row["paced"], row["refused"]) == (2, 1, 0)
    assert row["windows"][0]["limit"] == 2


def test_full_window_is_refused_when_the_wait_exceeds_the_budget() -> None:
    limiter = _windowed(pace=True)
    assert limiter.acquire("quotes", max_window_wait=0.01) is True
    assert limiter.acquire("quotes", max_window_wait=0.01) is True
    outcome = limiter.acquire_detail("quotes", max_window_wait=0.01)
    assert outcome.admitted is False
    assert outcome.reason == "window"
    assert 0.0 < outcome.retry_after <= 0.2
    assert limiter.budget_snapshot()["quotes"]["refused"] == 1


def test_unpaced_window_still_fails_fast() -> None:
    limiter = _windowed(pace=False)
    assert limiter.acquire("quotes", max_window_wait=5.0) is True
    assert limiter.acquire("quotes", max_window_wait=5.0) is True
    started = time.monotonic()
    assert limiter.acquire("quotes", max_window_wait=5.0) is False
    assert time.monotonic() - started < 0.05


def test_failed_acquire_does_not_consume_a_window() -> None:
    slow = RateLimitConfig(rate_per_second=1.0, capacity=1, cooldown_seconds=60.0)
    limiter = MultiBucketRateLimiter(
        default=slow, buckets={"quotes": slow}, extra_windows={"quotes": [(5, 60.0)]}
    )
    assert limiter.acquire("quotes", timeout=0.0) is True
    assert limiter.acquire_detail("quotes", timeout=0.0).reason == "tokens"
    assert limiter.budget_snapshot()["quotes"]["windows"][0]["used"] == 1


def test_cooldown_refusal_reports_cooldown() -> None:
    limiter = _windowed(pace=True)
    limiter.trigger_cooldown("quotes")
    assert limiter.acquire_detail("quotes", timeout=5.0).reason == "cooldown"


def test_cooldown_refusal_says_how_long() -> None:
    limiter = _windowed(pace=True)
    limiter.trigger_cooldown("quotes")
    outcome = limiter.acquire_detail("quotes", timeout=5.0)
    assert 0.0 < outcome.retry_after <= _fast().cooldown_seconds


def test_window_filled_while_waiting_for_tokens_refuses_the_request() -> None:
    slow = RateLimitConfig(rate_per_second=1.0, capacity=2, cooldown_seconds=60.0)
    limiter = MultiBucketRateLimiter(
        default=slow,
        buckets={"quotes": slow},
        extra_windows={"quotes": [(2, 30.0)]},
        pace_windows={"quotes"},
    )
    assert limiter.acquire_detail("quotes", timeout=1.0).admitted is True

    in_token_wait = threading.Event()
    bucket = limiter.get_bucket("quotes")
    original_acquire = bucket.acquire

    def signalling_acquire(tokens: int = 1, timeout: float | None = None) -> None:
        in_token_wait.set()
        original_acquire(tokens, timeout)

    bucket.acquire = signalling_acquire
    outcomes: list[AcquireResult] = []
    waiter = threading.Thread(
        target=lambda: outcomes.append(
            limiter.acquire_detail("quotes", tokens=2, timeout=5.0, max_window_wait=5.0)
        )
    )
    waiter.start()
    assert in_token_wait.wait(1.0) is True
    assert limiter.acquire_detail("quotes", timeout=1.0).admitted is True
    waiter.join(5.0)
    assert not waiter.is_alive()

    assert len(outcomes) == 1
    assert outcomes[0].admitted is False
    assert outcomes[0].reason == "window"
    assert outcomes[0].retry_after > 0.0
    row = limiter.budget_snapshot()["quotes"]
    assert row["refused"] == 1
    assert row["windows"][0]["used"] == 2


def test_table_pacing_flag_reaches_the_limiter() -> None:
    limiter = limiter_from_table(
        {
            "quotes": {
                "rate_per_second": 8.0,
                "capacity": 8,
                "cooldown_seconds": 60.0,
                "extra_windows": ((3, 0.2),),
                "pace_windows": True,
            }
        }
    )
    for _ in range(4):
        assert limiter.acquire("quotes", max_window_wait=1.0) is True
    assert limiter.budget_snapshot()["quotes"]["paced"] == 1


def test_registered_limiter_round_trip() -> None:
    clear_registered_limiters()
    limiter = _windowed(pace=True)
    assert register_limiter("Upstox", limiter) is limiter
    assert registered_limiter("upstox") is limiter
    assert registered_limiter("dhan") is None
    clear_registered_limiters()
    assert registered_limiter("upstox") is None


def test_limiter_for_provider_registers_for_budget_reporting() -> None:
    clear_registered_limiters()
    limiter = limiter_for_provider("upstox")
    assert registered_limiter("upstox") is limiter
    clear_registered_limiters()


@pytest.mark.parametrize("bucket", ["quotes", "option_chain", "options_historical"])
def test_dhan_data_cooldown_is_short(bucket: str) -> None:
    assert DHAN_RATE_TABLE[bucket]["cooldown_seconds"] == 5.0


@pytest.mark.parametrize("bucket", ["orders", "admin"])
def test_dhan_order_and_admin_cooldown_is_unchanged(bucket: str) -> None:
    assert DHAN_RATE_TABLE[bucket]["cooldown_seconds"] == 130.0
