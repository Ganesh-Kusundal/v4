"""Generic rate-limiting primitives — token bucket, rolling window, multi-bucket.

Extracted from brokers.common.resilience so both brokers and market_data
can use them without a layering violation.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from tradex_domain.utils import as_decimal
from tradex_domain.value_objects import Price


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Immutable configuration for a single rate-limit bucket."""

    rate_per_second: float = 5.0
    capacity: int = 10
    min_interval: float = 0.0
    cooldown_seconds: float = 60.0
    #: When true, a cooldown makes acquire() block until it lifts instead of
    #: failing fast. Long-running batch jobs (historical backfill) want this so
    #: a 429 is absorbed rather than cascading; latency-sensitive paths
    #: (orders) keep the default fast-fail.
    wait_cooldown: bool = False


def bucket_for_path(path: str, method: str) -> str:
    """Classify a provider URL+method into the correct rate-limit bucket.

    Order endpoints -> ``orders``, historical/charts -> ``historical``,
    quote/ltp/marketfeed/market-quote/depth -> ``quotes``; GETs fall back to
    ``admin`` and other writes to ``orders``.
    """
    lower = path.lower()
    if any(part in lower for part in ("/order", "/super", "/forever", "/exit", "/edis")):
        return "orders"
    if "optionchain" in lower:
        return "option_chain"
    if any(part in lower for part in ("/historical", "/charts", "/candle")):
        return "historical"
    if any(part in lower for part in ("/quote", "/ltp", "/marketfeed", "/market-quote", "/depth")):
        return "quotes"
    return "admin" if method.upper() == "GET" else "orders"


class TokenBucketRateLimiter:
    """Thread-safe token-bucket rate limiter.

    Tokens are added at a fixed *rate* (tokens/second) up to a maximum *burst*
    size.  ``acquire()`` blocks until a token is available; ``try_acquire()``
    returns immediately with a boolean.

    Supports optional *min_interval* enforcement and 429 *cooldown* triggered
    externally via :meth:`trigger_cooldown`.
    """

    def __init__(
        self,
        rate: float | None = None,
        burst: int | None = None,
        *,
        config: RateLimitConfig | None = None,
        min_interval: float = 0.0,
        cooldown_seconds: float = 60.0,
    ) -> None:
        if config is not None:
            self._rate = config.rate_per_second
            self._burst = config.capacity
            self._min_interval = config.min_interval
            self._cooldown_seconds = config.cooldown_seconds
            self._wait_cooldown = config.wait_cooldown
        else:
            if rate is None or burst is None:
                raise ValueError("provide either (rate, burst) or config")
            if rate <= 0:
                raise ValueError("rate must be positive")
            if burst < 1:
                raise ValueError("burst must be >= 1")
            self._rate = rate
            self._burst = burst
            self._min_interval = min_interval
            self._cooldown_seconds = cooldown_seconds
            self._wait_cooldown = False

        self._tokens: float = float(self._burst)
        self._last_refill: float = time.monotonic()
        self._last_acquire: float = 0.0
        self._cooldown_until: float = 0.0
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        self._tokens = min(float(self._burst), self._tokens + elapsed * self._rate)
        self._last_refill = now

    @property
    def available_tokens(self) -> float:
        with self._lock:
            self._refill()
            return self._tokens

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def burst(self) -> int:
        return self._burst

    @property
    def cooldown_remaining(self) -> float:
        with self._lock:
            return max(0.0, self._cooldown_until - time.monotonic())

    @property
    def in_cooldown(self) -> bool:
        return self.cooldown_remaining > 0

    def _spaced(self, now: float) -> bool:
        return self._min_interval <= 0 or now - self._last_acquire >= self._min_interval

    def try_acquire(self, tokens: int = 1) -> bool:
        """Non-blocking acquire.  Returns ``True`` if tokens were available."""
        with self._lock:
            now = time.monotonic()
            if now < self._cooldown_until or not self._spaced(now):
                return False
            self._refill()
            if self._tokens < tokens:
                return False
            self._tokens -= tokens
            self._last_acquire = now
            return True

    def acquire(self, tokens: int = 1, timeout: float | None = None) -> None:
        """Blocking acquire.  Raises ``TimeoutError`` if timeout expires.

        ``min_interval`` is the gap between two takes. ``wait_cooldown``
        false fails at once while the bucket is cooling; true waits it out.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                now = time.monotonic()
                if now < self._cooldown_until:
                    if not self._wait_cooldown:
                        raise TimeoutError("rate limiter cooldown")
                elif self._spaced(now):
                    self._refill()
                    if self._tokens >= tokens:
                        self._tokens -= tokens
                        self._last_acquire = now
                        return
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("rate limiter acquire timed out")
            time.sleep(0.01)

    def reduce_rate(self, factor: float) -> None:
        """Reduce the refill rate by *factor* (e.g. 0.5 = half speed)."""
        with self._lock:
            self._rate *= factor

    def trigger_cooldown(self) -> None:
        """Enter cooldown until *cooldown_seconds* elapse."""
        with self._lock:
            self._cooldown_until = time.monotonic() + self._cooldown_seconds


class RollingWindowCounter:
    """Sliding-window rate counter.

    Tracks timestamps of events and rejects new ones when the count within
    the window exceeds *max_count*.
    """

    def __init__(self, max_count: int, window_seconds: float) -> None:
        if max_count < 1:
            raise ValueError("max_count must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self._max_count = max_count
        self._window = window_seconds
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    @property
    def max_count(self) -> int:
        return self._max_count

    @property
    def window_seconds(self) -> float:
        return self._window

    def retry_after(self) -> float:
        """Seconds until the oldest record leaves the window; 0.0 under the limit."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if len(self._timestamps) < self._max_count:
                return 0.0
            return max(0.0, self._window - (now - self._timestamps[0]))

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()

    def record(self) -> bool:
        """Record an event.  Returns ``True`` if under limit, ``False`` otherwise."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if len(self._timestamps) >= self._max_count:
                return False
            self._timestamps.append(now)
            return True

    @property
    def current_count(self) -> int:
        """Number of events in the current window (for diagnostics)."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            return len(self._timestamps)


@dataclass(frozen=True, slots=True)
class AcquireResult:
    """Outcome of one ``acquire_detail`` call."""

    admitted: bool
    reason: str
    retry_after: float


class MultiBucketRateLimiter:
    """Manages multiple named rate-limit buckets backed by token-bucket limiters.

    Each bucket is configured via a :class:`RateLimitConfig`.  Optional
    *extra_windows* add rolling-window counters on top of the token bucket
    for a given category.  A full window refuses the request at once unless
    the category is in *pace_windows*, when the request waits for room.
    """

    def __init__(
        self,
        default: RateLimitConfig,
        buckets: dict[str, RateLimitConfig] | None = None,
        extra_windows: dict[str, list[tuple[int, float]]] | None = None,
        pace_windows: set[str] | None = None,
    ) -> None:
        self._default_cfg = default
        self._buckets: dict[str, TokenBucketRateLimiter] = {
            name: TokenBucketRateLimiter(config=cfg)
            for name, cfg in (buckets or {}).items()
        }
        self._rolling: dict[str, list[RollingWindowCounter]] = {
            name: [RollingWindowCounter(max_req, window_s) for max_req, window_s in windows]
            for name, windows in (extra_windows or {}).items()
        }
        self._pace = frozenset(pace_windows or ())
        self._counts: dict[tuple[str, str], int] = {}
        self._count_lock = threading.Lock()

    def categories(self) -> list[str]:
        """Return the names of all configured buckets."""
        return list(self._buckets)

    def get_bucket(self, category: str) -> TokenBucketRateLimiter:
        """Return the limiter for *category*, creating a default one if needed."""
        return self._resolve(category)

    def acquire_detail(
        self,
        category: str,
        tokens: int = 1,
        timeout: float | None = None,
        max_window_wait: float | None = None,
    ) -> AcquireResult:
        deadline = None if timeout is None else time.monotonic() + timeout
        paced = False
        while True:
            wait = self._window_wait(category)
            if wait > 0:
                if category not in self._pace or wait > self._wait_budget(
                    deadline, max_window_wait
                ):
                    self._count(category, "refused")
                    return AcquireResult(False, "window", wait)
                time.sleep(min(wait, 0.05))
                paced = True
                continue
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            bucket = self._resolve(category)
            try:
                bucket.acquire(tokens, timeout=remaining)
            except TimeoutError:
                self._count(category, "refused")
                cooling = bucket.cooldown_remaining
                return AcquireResult(False, "cooldown" if cooling else "tokens", cooling)
            # Re-checked after the token wait: a window that filled meanwhile refuses the
            # request at the cost of the token; only a check-then-record race remains,
            # which the table's 5% margin absorbs.
            wait = self._window_wait(category)
            if wait > 0:
                self._count(category, "refused")
                return AcquireResult(False, "window", wait)
            for counter in self._rolling.get(category, ()):
                counter.record()
            outcome = "paced" if paced else "ok"
            self._count(category, outcome)
            return AcquireResult(True, outcome, 0.0)

    def acquire(
        self,
        category: str,
        tokens: int = 1,
        timeout: float | None = None,
        max_window_wait: float | None = None,
    ) -> bool:
        """Acquire *tokens* from *category*.  Returns ``True`` on success."""
        return self.acquire_detail(category, tokens, timeout, max_window_wait).admitted

    def _window_wait(self, category: str) -> float:
        return max(
            (counter.retry_after() for counter in self._rolling.get(category, ())),
            default=0.0,
        )

    def _wait_budget(self, deadline: float | None, max_window_wait: float | None) -> float:
        if max_window_wait is not None:
            return max_window_wait
        if deadline is None:
            return float("inf")
        return max(0.0, deadline - time.monotonic())

    def _count(self, category: str, outcome: str) -> None:
        with self._count_lock:
            key = (category, outcome)
            self._counts[key] = self._counts.get(key, 0) + 1

    def budget_snapshot(self) -> dict[str, dict[str, Any]]:
        """Per-bucket admission counts and rolling-window usage."""
        with self._count_lock:
            counts = dict(self._counts)
        out: dict[str, dict[str, Any]] = {}
        for category in sorted(set(self._buckets) | set(self._rolling)):
            out[category] = {
                "admitted": counts.get((category, "ok"), 0),
                "paced": counts.get((category, "paced"), 0),
                "refused": counts.get((category, "refused"), 0),
                "windows": [
                    {
                        "limit": counter.max_count,
                        "window_seconds": counter.window_seconds,
                        "used": counter.current_count,
                        "retry_after": round(counter.retry_after(), 3),
                    }
                    for counter in self._rolling.get(category, ())
                ],
            }
        return out

    def reduce_rate(self, category: str, factor: float) -> None:
        """Reduce the rate for *category* by *factor*."""
        self._resolve(category).reduce_rate(factor)

    def trigger_cooldown(self, category: str) -> None:
        """Trigger cooldown for *category*."""
        self._resolve(category).trigger_cooldown()

    def _resolve(self, category: str) -> TokenBucketRateLimiter:
        bucket = self._buckets.get(category)
        if bucket is None:
            bucket = TokenBucketRateLimiter(config=self._default_cfg)
            self._buckets[category] = bucket
        return bucket


_REGISTRY: dict[str, MultiBucketRateLimiter] = {}
_REGISTRY_LOCK = threading.Lock()


def register_limiter(provider: str, limiter: MultiBucketRateLimiter) -> MultiBucketRateLimiter:
    """Publish a provider's limiter so the gateway can report its budget."""
    with _REGISTRY_LOCK:
        _REGISTRY[provider.strip().lower()] = limiter
    return limiter


def registered_limiter(provider: str) -> MultiBucketRateLimiter | None:
    return _REGISTRY.get((provider or "").strip().lower())


def clear_registered_limiters() -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.clear()


def limiter_from_table(
    table: Mapping[str, Mapping[str, object]],
) -> MultiBucketRateLimiter:
    """Build a :class:`MultiBucketRateLimiter` from a provider rate table.

    Each bucket row supports ``rate_per_second``, ``capacity``,
    ``min_interval`` (seconds), ``cooldown_seconds``, and optional
    ``extra_windows`` (``((max_requests, window_seconds), ...)``) enforced by
    rolling-window counters.
    """
    buckets: dict[str, RateLimitConfig] = {}
    extra_windows: dict[str, list[tuple[int, float]]] = {}
    pace: set[str] = set()
    for name, row in table.items():
        if not isinstance(row, Mapping):
            continue
        config = RateLimitConfig(
            rate_per_second=float(str(row.get("rate_per_second", 5.0))),
            capacity=int(str(row.get("capacity", 10))),
            min_interval=float(str(row.get("min_interval", 0.0))),
            cooldown_seconds=float(str(row.get("cooldown_seconds", 60.0))),
            wait_cooldown=bool(row.get("wait_cooldown", False)),
        )
        buckets[name] = config
        raw_windows = row.get("extra_windows")
        if isinstance(raw_windows, tuple):
            extra_windows[name] = [
                (int(max_req), float(window_s)) for max_req, window_s in raw_windows
            ]
        if row.get("pace_windows"):
            pace.add(name)
    return MultiBucketRateLimiter(
        default=RateLimitConfig(),
        buckets=buckets,
        extra_windows=extra_windows if extra_windows else None,
        pace_windows=pace,
    )


__all__ = [
    "AcquireResult",
    "MultiBucketRateLimiter",
    "RateLimitConfig",
    "RollingWindowCounter",
    "TokenBucketRateLimiter",
    "as_decimal",
    "as_price",
    "bucket_for_path",
    "clear_registered_limiters",
    "limiter_from_table",
    "register_limiter",
    "registered_limiter",
]


# ---------------------------------------------------------------------------
# Value coercion helpers (moved from brokers.common.instruments)
# ---------------------------------------------------------------------------


def as_price(value: object, default: str = "0") -> Price:
    """Convert a value to ``Price`` safely."""
    if value is None or value == "":
        return Price(value=Decimal(default))
    return Price(value=as_decimal(str(value)))
