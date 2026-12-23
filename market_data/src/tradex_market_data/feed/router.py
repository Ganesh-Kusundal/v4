"""Capability- and health-aware broker selection with failover."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from tradex_domain.errors import (
    AuthenticationError,
    BrokerUnavailableError,
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    ConnectionTimeoutError,
    InstrumentNotFoundError,
    RateLimitError,
    SDKError,
)

from tradex_market_data.config import GatewayConfig
from tradex_market_data.errors import (
    BrokerUnavailable,
    BudgetExhausted,
    CapabilityUnsupported,
    InstrumentNotFound,
    NoHealthyBroker,
    UnsupportedTimeframe,
)
from tradex_market_data.feed.broker_runtime import BrokerRuntime

log = logging.getLogger(__name__)

T = TypeVar("T")

# Ordered policy table: entries are matched in order and the first match wins,
# so the specific SDKError subclasses precede the SDKError catch-all (a rate
# limit keeps its 30 s window instead of collapsing into the generic 5 s). The
# SDKError entry must remain last: any entry added after it would be dead.
_POLICIES: tuple[tuple[tuple[type[BaseException], ...], float], ...] = (
    ((RateLimitError,), 30.0),
    ((ConnectionTimeoutError, BrokerUnavailableError), 15.0),
    ((AuthenticationError,), 60.0),
    ((SDKError,), 5.0),
)

_UNKNOWN_COOLDOWN = 5.0

#: Public alias for cross-package callers (runtime portfolio benching).
UNKNOWN_COOLDOWN = _UNKNOWN_COOLDOWN

#: Ceiling for a cooldown a provider asked for itself. A stated ``Retry-After``
#: is believed over the table, but an absurd one (``Retry-After: 100000``) would
#: bench the runtime for ~28 h and echo that wait to the caller; the clamp bounds
#: both, because the wire value is read back out of the health bookkeeping.
MAX_STATED_COOLDOWN = 300.0


def _cooldown_for(error: BaseException) -> float | None:
    """Cool-down seconds dictated by the policy table, or ``None`` if unmapped."""
    for kinds, seconds in _POLICIES:
        if isinstance(error, kinds):
            # A provider that states its own wait (``Retry-After``) is believed
            # over the table's generic window, never past ``MAX_STATED_COOLDOWN``.
            stated = getattr(error, "retry_after", None)
            if isinstance(stated, (int, float)) and stated > 0:
                return min(float(stated), MAX_STATED_COOLDOWN)
            return seconds
    return None


#: Public alias for cross-package callers (runtime portfolio benching).
cooldown_for = _cooldown_for


class MarketDataRouter:
    def __init__(
        self,
        config: GatewayConfig,
        runtimes: Mapping[str, BrokerRuntime],
        *,
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self._config = config
        self._runtimes = dict(runtimes)
        self._clock = clock
        self._event = on_event or (lambda _name: None)

    def order(
        self, capability: str, preferred: str | None = None, *, pin: bool = False
    ) -> list[BrokerRuntime]:
        """The runtimes to try for *capability*, most preferred first.

        ``pin`` narrows the answer to the runtime *preferred* names: no capability
        primary and no ``config.brokers`` tail after it. A caller that pins wants that
        session's data, so a peer answering instead is a wrong answer rather than a
        degraded one.
        """
        names: list[str] = []
        if preferred and preferred in self._runtimes:
            runtime = self._runtimes[preferred]
            if runtime.exclusive or pin:
                # An external source is not a broker: it is reached only when
                # asked for by name and never failed over to another runtime. A
                # ``pin`` is the same verdict for a broker, and a pinned runtime
                # that is benched or not booted leaves the order alone, so
                # ``call`` answers with its own wait instead of widening.
                return [runtime] if runtime.available else []
            if preferred in self._config.brokers:
                names.append(preferred)
        primary = self._config.primary_for(capability)
        for name in (primary, *self._config.brokers):
            if name not in names:
                names.append(name)
        # A broker runtime the config does not name (the single session broker
        # of the core app, e.g. ``paper``) still serves: without this the order
        # is empty and every call answers "no broker is configured".
        for name, runtime in self._runtimes.items():
            if not runtime.exclusive and name not in names:
                names.append(name)
        return [
            self._runtimes[name]
            for name in names
            if name in self._runtimes and self._runtimes[name].available
        ]

    def call(
        self,
        capability: str,
        fn: Callable[[Any], T],
        *,
        preferred: str | None = None,
        pin: bool = False,
    ) -> tuple[T, str]:
        ordered = self.order(capability, preferred, pin=pin)
        if not ordered:
            self._event("no_healthy_broker_total")
            raise NoHealthyBroker(f"no broker is configured for {capability}", retry_after=None)
        now = self._clock()
        last: BaseException | None = None
        attempted = False
        budget_retry_after: float | None = None
        for runtime in ordered:
            health = runtime.health
            if not health.available(capability, now):
                continue
            attempted = True
            try:
                result = fn(runtime.broker)
            except (BudgetExhaustedError, BudgetExhausted) as exc:
                # Nothing reached this broker, so there is nothing to bench. The
                # gateway-typed refusal is listed beside the SDK one because the
                # catch-all below would cool the runtime down for a generic 5 s and
                # answer 503 for a budget the gateway itself declared spent.
                last = exc
                if exc.retry_after is not None:
                    budget_retry_after = (
                        exc.retry_after
                        if budget_retry_after is None
                        else min(budget_retry_after, exc.retry_after)
                    )
                continue
            except (
                ValueError,
                InstrumentNotFoundError,
                CapabilityNotSupportedError,
            ) as exc:
                last = exc
                continue
            except Exception as exc:  # noqa: BLE001 - isolate broker failures
                cooldown = _cooldown_for(exc)
                if cooldown is None:
                    # Class name at warning, exactly as the health record below
                    # books it: an unmapped failure is what an SDK bump produces,
                    # at provider-failure rate, and the message it would format
                    # is the broker's own text — URLs and request tokens. The
                    # stack stays reachable at debug for whoever owns the table.
                    log.warning(
                        "unmapped broker failure on %s for %s: %s",
                        runtime.name,
                        capability,
                        type(exc).__name__,
                    )
                    log.debug("unmapped broker failure traceback", exc_info=exc)
                    cooldown = _UNKNOWN_COOLDOWN
                self._event("broker_failures_total")
                # Error class only: message text can carry URLs/provider
                # details and must not reach the health surface.
                # Checked first so calls already in flight do not log it again.
                if health.available(capability):
                    log.warning(
                        "benched %s for %s after %s: %.0fs",
                        runtime.name,
                        capability,
                        type(exc).__name__,
                        cooldown,
                    )
                health.record_failure(capability, cooldown, type(exc).__name__)
                last = exc
                continue
            health.record_success(capability)
            self._event("broker_success_total")
            return result, runtime.name

        retry_after = self._retry_after(capability, ordered, now)
        if not attempted:
            self._event("no_healthy_broker_total")
            raise NoHealthyBroker(
                f"all {capability} brokers are cooling down", retry_after=retry_after
            )
        if isinstance(last, (BudgetExhaustedError, BudgetExhausted)):
            # No ``MAX_STATED_COOLDOWN`` here, unlike a provider's ``Retry-After``:
            # only the gateway's own limiter and ``budget.Budget`` produce this wait,
            # so it is bounded by the request window that created it and is local by
            # construction. The clamp guards a header a stranger sent.
            waits = [wait for wait in (retry_after, budget_retry_after) if wait is not None]
            raise BudgetExhausted(
                f"the local request budget for every {capability} broker is spent",
                retry_after=min(waits) if waits else None,
            )
        if isinstance(last, ValueError):
            raise UnsupportedTimeframe("unsupported timeframe")
        if isinstance(last, InstrumentNotFoundError):
            # Canonical wire message: the broker's text names internal
            # resolution mechanics (provider keys) and must not reach the wire.
            raise InstrumentNotFound("unknown instrument")
        if isinstance(last, CapabilityNotSupportedError):
            raise CapabilityUnsupported("capability not supported by broker")
        if isinstance(
            last,
            (
                RateLimitError,
                AuthenticationError,
                ConnectionTimeoutError,
                BrokerUnavailableError,
            ),
        ):
            # Canonical wire message: broker exception text can carry URLs
            # and provider details; the full text stays in logs only.
            raise NoHealthyBroker(
                f"all {capability} brokers failed",
                retry_after=retry_after,
            ) from last
        raise BrokerUnavailable(
            f"all {capability} brokers failed",
            retry_after=retry_after,
        ) from last

    def _retry_after(
        self, capability: str, ordered: list[BrokerRuntime], now: float
    ) -> float | None:
        values = [
            runtime.health.retry_after(capability, now)
            for runtime in ordered
            if runtime.health.retry_after(capability, now) > 0
        ]
        return round(min(values), 3) if values else None
