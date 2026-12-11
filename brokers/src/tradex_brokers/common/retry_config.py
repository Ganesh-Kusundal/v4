"""HTTP retry and backoff configuration.

Centralizes retry/backoff parameters to avoid scattered values across
HTTP retry logic. (The WebSocket `WSRetryConfig`/`WS_RETRY_CONFIG` singleton
was dead — no callers — and was deleted in L0; reconnect backoff lives in
`ws_reconnect.py`.)
"""

from __future__ import annotations

import random
import urllib.error
from dataclasses import dataclass


@dataclass
class HTTPRetryConfig:
    """HTTP-specific retry configuration (more aggressive than WebSocket)."""

    max_attempts: int = 3
    base_delay: float = 0.1
    max_delay: float = 30.0
    exponential_base: float = 2.0
    jitter: bool = True
    retryable_exceptions: tuple[type[Exception], ...] = (
        ConnectionError,
        TimeoutError,
        urllib.error.URLError,
        urllib.error.HTTPError,
    )

    def delay_for_attempt(self, attempt: int) -> float:
        delay = min(
            self.base_delay * (self.exponential_base**attempt),
            self.max_delay,
        )
        if self.jitter:
            delay = delay * (0.5 + random.random())  # noqa: S311
        return delay


# Backward-compatible aliases for the consolidated single-class names.
RetryConfig = HTTPRetryConfig

# Singleton instance for easy import
HTTP_RETRY_CONFIG = HTTPRetryConfig()
