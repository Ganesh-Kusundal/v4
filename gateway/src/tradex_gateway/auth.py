"""API-key auth and consumer admission control."""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

from tradex_http import keys_match

from tradex_gateway.config import GatewayConfig
from tradex_gateway.errors import Unauthorized


def check_api_key(provided: str | None, config: GatewayConfig) -> None:
    if config.api_key is None:
        if config.allow_anon:
            return
        raise Unauthorized("gateway API key is not configured")
    if provided is None or not keys_match(provided, config.api_key):
        raise Unauthorized("invalid API key")


@dataclass
class _Bucket:
    tokens: float
    last: float


@dataclass
class TokenBucket:
    """Per-key token bucket; refills continuously at *rate* per second."""

    rate: float
    burst: int
    max_keys: int = 10_000
    clock: Callable[[], float] = time.monotonic
    _buckets: OrderedDict[str, _Bucket] = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def consume(self, key: str, tokens: float = 1.0) -> tuple[bool, float]:
        now = float(self.clock())
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            bucket = _Bucket(tokens=float(self.burst), last=now)
            self._buckets[key] = bucket
        else:
            self._buckets.move_to_end(key)
        elapsed = max(0.0, now - bucket.last)
        bucket.tokens = min(float(self.burst), bucket.tokens + elapsed * self.rate)
        bucket.last = now
        if bucket.tokens >= tokens:
            bucket.tokens -= tokens
            return True, 0.0
        missing = tokens - bucket.tokens
        return False, missing / self.rate if self.rate > 0 else 1.0


_CLIENT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def identity_for(api_key: str | None, host: str | None, client_id: str | None = None) -> str:
    if api_key:
        return f"key:{api_key}"
    if client_id and _CLIENT_ID.match(client_id):
        return f"client:{client_id}"
    return f"ip:{host or 'unknown'}"


class SlidingWindow:
    """Per-key cap on requests inside a sliding window."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: float = 60.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_requests = max_requests
        self._window = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._stamps: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def consume(self, key: str) -> tuple[bool, float]:
        now = float(self._clock())
        with self._lock:
            stamps = self._stamps.setdefault(key, deque())
            self._stamps.move_to_end(key)
            while stamps and stamps[0] <= now - self._window:
                stamps.popleft()
            if len(stamps) >= self._max_requests:
                return False, max(0.0, stamps[0] + self._window - now)
            stamps.append(now)
            if len(self._stamps) > self._max_keys:
                self._stamps.popitem(last=False)
            return True, 0.0
