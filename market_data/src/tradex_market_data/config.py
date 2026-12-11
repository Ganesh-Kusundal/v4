"""Gateway configuration read from the environment."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_KNOWN_BROKERS = frozenset({"dhan", "upstox"})


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    return int(value)


def _as_float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    return float(value)


def _as_names(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return default
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


def _as_positive_int(value: str | None, default: int) -> int:
    """`_as_int` that degrades instead of raising: unparseable or <= 0 uses the default."""
    try:
        parsed = _as_int(value, default)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _as_positive_float(value: str | None, default: float) -> float:
    """`_as_float` that degrades instead of raising: only a finite number > 0 is accepted.

    ``math.isfinite`` is not incidental: ``FUND_CACHE_TTL_SECONDS="inf"`` (or ``"1e400"``) parses to
    a positive float that survives a plain ``> 0`` check, and an infinite TTL would make the Task 7
    provider cache never refetch. ``"nan"`` fails ``> 0`` by accident; both are rejected on purpose.
    """
    try:
        parsed = _as_float(value, default)
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) and parsed > 0 else default


def _as_float_ladder(value: str | None, default: tuple[float, ...]) -> tuple[float, ...]:
    """A comma list of seconds. Any unparseable entry degrades the whole list.

    Partial acceptance would silently shorten an escalation ladder, which is the
    opposite of what a ladder is for.
    """
    if value is None or value.strip() == "":
        return default
    try:
        parsed = tuple(float(part.strip()) for part in value.split(",") if part.strip())
    except ValueError:
        return default
    return parsed or default


@dataclass(frozen=True)
class GatewayConfig:
    host: str = "127.0.0.1"
    port: int = 8100
    api_key: str | None = None
    allow_anon: bool = False
    brokers: tuple[str, ...] = ("dhan", "upstox")
    primary_live: str = "dhan"
    primary_quotes: str = "upstox"
    primary_history: str = "upstox"
    primary_depth: str = "dhan"
    primary_chain: str = "dhan"
    rest_rate_per_second: float = 20.0
    rest_burst: int = 40
    rest_per_minute: int = 600
    max_subscriptions: int = 1000
    stale_after_seconds: float = 30.0
    halt_after_seconds: float = 60.0
    # C12 timing budget. These rows and the two above are one table: they are
    # reviewed together and validated against each other in ``validate``. Socket
    # liveness (ping 10s/10s) and the adapter reconnect ladder are deliberately
    # absent — the broker layer owns those, and mirroring them here would put a
    # second copy of a timer where the review found too many already.
    switch_delays_seconds: tuple[float, ...] = (10.0, 20.0, 40.0, 60.0)
    breaker_base_cooldown_seconds: float = 15.0
    breaker_max_cooldown_seconds: float = 120.0
    failback_dwell_seconds: float = 30.0
    broker_workers: int = 8
    request_timeout: float = 30.0
    quote_fallback_cap: int = 25
    quote_ttl_seconds: float = 1.0
    stale_if_error_seconds: float = 30.0
    max_ws_connections: int = 100
    master_cache_dir: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GatewayConfig:
        import os

        source = os.environ if env is None else env
        brokers = _as_names(source.get("GATEWAY_BROKERS"), ("dhan", "upstox"))
        primary_live = (source.get("GATEWAY_PRIMARY_LIVE") or "dhan").strip().lower()
        primary_quotes = (source.get("GATEWAY_PRIMARY_QUOTES") or "upstox").strip().lower()
        primary_history = (source.get("GATEWAY_PRIMARY_HISTORY") or "upstox").strip().lower()
        primary_depth = (source.get("GATEWAY_PRIMARY_DEPTH") or "dhan").strip().lower()
        primary_chain = (source.get("GATEWAY_PRIMARY_CHAIN") or "dhan").strip().lower()
        return cls(
            host=(source.get("GATEWAY_HOST") or "127.0.0.1").strip(),
            port=_as_int(source.get("GATEWAY_PORT"), 8100),
            api_key=(source.get("GATEWAY_API_KEY") or None),
            allow_anon=_as_bool(source.get("GATEWAY_ALLOW_ANON"), False),
            brokers=brokers,
            primary_live=primary_live,
            primary_quotes=primary_quotes,
            primary_history=primary_history,
            primary_depth=primary_depth,
            primary_chain=primary_chain,
            rest_rate_per_second=_as_float(source.get("GATEWAY_REST_RATE_PER_SECOND"), 20.0),
            rest_burst=_as_int(source.get("GATEWAY_REST_BURST"), 40),
            rest_per_minute=_as_int(source.get("GATEWAY_REST_PER_MINUTE"), 600),
            max_subscriptions=_as_int(source.get("GATEWAY_MAX_SUBSCRIPTIONS"), 1000),
            stale_after_seconds=_as_float(source.get("GATEWAY_STALE_AFTER_SECONDS"), 30.0),
            halt_after_seconds=_as_float(source.get("GATEWAY_HALT_AFTER_SECONDS"), 60.0),
            switch_delays_seconds=_as_float_ladder(
                source.get("GATEWAY_SWITCH_DELAYS_SECONDS"), (10.0, 20.0, 40.0, 60.0)
            ),
            breaker_base_cooldown_seconds=_as_positive_float(
                source.get("GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS"), 15.0
            ),
            breaker_max_cooldown_seconds=_as_positive_float(
                source.get("GATEWAY_BREAKER_MAX_COOLDOWN_SECONDS"), 120.0
            ),
            failback_dwell_seconds=_as_float(
                source.get("GATEWAY_FAILBACK_DWELL_SECONDS"), 30.0
            ),
            broker_workers=_as_int(source.get("GATEWAY_BROKER_WORKERS"), 8),
            request_timeout=_as_float(source.get("GATEWAY_REQUEST_TIMEOUT"), 30.0),
            quote_fallback_cap=_as_int(source.get("GATEWAY_QUOTE_FALLBACK_CAP"), 25),
            quote_ttl_seconds=_as_float(source.get("GATEWAY_QUOTE_TTL_SECONDS"), 1.0),
            stale_if_error_seconds=_as_float(source.get("GATEWAY_STALE_IF_ERROR_SECONDS"), 30.0),
            max_ws_connections=_as_int(source.get("GATEWAY_MAX_WS_CONNECTIONS"), 100),
            master_cache_dir=(source.get("GATEWAY_MASTER_CACHE_DIR") or None),
        )

    def validate(self) -> GatewayConfig:
        if not self.brokers:
            raise ValueError("GATEWAY_BROKERS must name at least one broker")
        unknown = sorted(set(self.brokers) - _KNOWN_BROKERS)
        if unknown:
            raise ValueError(f"unknown broker(s): {', '.join(unknown)}")
        if self.port <= 0 or self.port > 65535:
            raise ValueError(f"invalid port: {self.port}")
        if self.rest_rate_per_second <= 0:
            raise ValueError("GATEWAY_REST_RATE_PER_SECOND must be > 0")
        if self.rest_burst <= 0:
            raise ValueError("GATEWAY_REST_BURST must be > 0")
        if self.rest_per_minute < 0:
            raise ValueError("GATEWAY_REST_PER_MINUTE must be >= 0")
        if self.max_subscriptions <= 0:
            raise ValueError("GATEWAY_MAX_SUBSCRIPTIONS must be > 0")
        if self.stale_after_seconds <= 0:
            raise ValueError("GATEWAY_STALE_AFTER_SECONDS must be > 0")
        if self.halt_after_seconds < 0:
            raise ValueError("GATEWAY_HALT_AFTER_SECONDS must be >= 0")
        if self.halt_after_seconds < self.stale_after_seconds:
            # Timing coherence (C12): the halt grace must outlast a full
            # stale-detection window, or the feed would declare HALTED
            # before staleness could even be established.
            raise ValueError(
                "GATEWAY_HALT_AFTER_SECONDS must be >= GATEWAY_STALE_AFTER_SECONDS"
            )
        if self.broker_workers <= 0:
            raise ValueError("GATEWAY_BROKER_WORKERS must be > 0")
        if not self.switch_delays_seconds:
            raise ValueError("GATEWAY_SWITCH_DELAYS_SECONDS must name at least one delay")
        if any(delay <= 0 for delay in self.switch_delays_seconds):
            raise ValueError("GATEWAY_SWITCH_DELAYS_SECONDS entries must be > 0")
        if any(
            earlier > later
            for earlier, later in zip(
                self.switch_delays_seconds, self.switch_delays_seconds[1:], strict=False
            )
        ):
            # A descending ladder retries a switch sooner on the third failure
            # than on the first, which is the flap the anti-thrash gate exists to stop.
            raise ValueError("GATEWAY_SWITCH_DELAYS_SECONDS must be non-decreasing")
        if self.breaker_base_cooldown_seconds <= 0:
            raise ValueError("GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS must be > 0")
        if self.breaker_max_cooldown_seconds < self.breaker_base_cooldown_seconds:
            raise ValueError(
                "GATEWAY_BREAKER_MAX_COOLDOWN_SECONDS must be >= "
                "GATEWAY_BREAKER_BASE_COOLDOWN_SECONDS"
            )
        if self.failback_dwell_seconds < 0:
            raise ValueError("GATEWAY_FAILBACK_DWELL_SECONDS must be >= 0")
        if self.request_timeout <= 0:
            raise ValueError("GATEWAY_REQUEST_TIMEOUT must be > 0")
        if self.quote_fallback_cap <= 0:
            raise ValueError("GATEWAY_QUOTE_FALLBACK_CAP must be > 0")
        if self.quote_ttl_seconds < 0:
            raise ValueError("GATEWAY_QUOTE_TTL_SECONDS must be >= 0")
        if self.stale_if_error_seconds < 0:
            raise ValueError("GATEWAY_STALE_IF_ERROR_SECONDS must be >= 0")
        if self.max_ws_connections <= 0:
            raise ValueError("GATEWAY_MAX_WS_CONNECTIONS must be > 0")
        loopback = self.host in _LOOPBACK_HOSTS
        if not loopback and not self.api_key:
            raise ValueError("a non-loopback bind requires GATEWAY_API_KEY")
        if self.allow_anon and not loopback:
            raise ValueError("GATEWAY_ALLOW_ANON is only allowed on a loopback bind")
        if self.api_key is None and not self.allow_anon:
            raise ValueError(
                "GATEWAY_API_KEY is required (or set GATEWAY_ALLOW_ANON=true on loopback)"
            )
        # A primary that is not enabled silently falls back to the first broker.
        return replace(
            self,
            primary_live=self._enabled(self.primary_live),
            primary_quotes=self._enabled(self.primary_quotes),
            primary_history=self._enabled(self.primary_history),
            primary_depth=self._enabled(self.primary_depth),
            primary_chain=self._enabled(self.primary_chain),
        )

    def _enabled(self, name: str) -> str:
        return name if name in self.brokers else self.brokers[0]

    def primary_for(self, capability: str) -> str:
        return {
            "live": self.primary_live,
            "quotes": self.primary_quotes,
            "history": self.primary_history,
            "depth": self.primary_depth,
            "chain": self.primary_chain,
            "instruments": self.primary_history,
        }.get(capability, self.brokers[0])


@dataclass(frozen=True)
class FundamentalsConfig:
    """Reference-data (fundamentals) knobs; every default is safe, so no validate().

    Contract: a malformed, blank, non-finite or non-positive env value degrades to the default here
    and ``from_env`` never raises — the gateway must boot on a typo. An unrecognised ``*_ENABLED``
    value disables that flag (shared ``_as_bool`` semantics, as in ``GatewayConfig``).
    """

    provider: str = "auto"
    yahoo_enabled: bool = True
    nse_enabled: bool = True
    stale_after_days: int = 7
    cache_ttl_seconds: float = 3600.0
    store_dir: str | None = None
    batch_max: int = 100
    enabled: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FundamentalsConfig:
        import os

        source = os.environ if env is None else env
        provider = (source.get("FUND_PROVIDER") or "auto").strip().lower()
        if provider not in {"auto", "yahoo", "nse"}:
            provider = "auto"
        return cls(
            provider=provider,
            # _as_bool is the repo-wide helper: only 1/true/yes/on enable a flag, every other
            # value (including "garbage") disables it. Same contract GatewayConfig follows.
            yahoo_enabled=_as_bool(source.get("FUND_YAHOO_ENABLED"), True),
            nse_enabled=_as_bool(source.get("FUND_NSE_ENABLED"), True),
            stale_after_days=_as_positive_int(source.get("FUND_STALE_AFTER_DAYS"), 7),
            cache_ttl_seconds=_as_positive_float(source.get("FUND_CACHE_TTL_SECONDS"), 3600.0),
            store_dir=(source.get("FUND_STORE_DIR") or "").strip() or None,
            batch_max=_as_positive_int(source.get("FUND_BATCH_MAX"), 100),
            enabled=_as_bool(source.get("FUND_ENABLED"), True),
        )

    def provider_flags(self) -> tuple[bool, bool]:
        """(yahoo_enabled, nse_enabled) after applying the single-provider override."""
        if self.provider == "yahoo":
            return (True, False)
        if self.provider == "nse":
            return (False, True)
        return (self.yahoo_enabled, self.nse_enabled)


def load_local_env(path: str | Path = ".env.local") -> tuple[str, ...]:
    """Load a local credential file if it exists; never create or print it."""
    from tradex_config.env import load_env_file

    candidate = Path(path)
    if not candidate.is_file():
        return ()
    return load_env_file(candidate)
