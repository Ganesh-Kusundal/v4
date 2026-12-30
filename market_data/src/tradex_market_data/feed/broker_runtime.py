"""Broker runtimes and per-capability health bookkeeping."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

from tradex_config.schema import AppConfig
from tradex_domain.instruments import Instrument, instrument_from_id
from tradex_domain.rate_limiting import registered_limiter
from tradex_domain.value_objects import InstrumentId

from tradex_market_data.config import GatewayConfig

#: Capability keys a health snapshot carries from boot. Every one of them is a
#: surface the gateway can bench a runtime on, ``portfolio`` included: the account
#: route keeps its own bench because it calls the adapter instead of the router.
CAPABILITIES = (
    "live",
    "quotes",
    "history",
    "depth",
    "chain",
    "instruments",
    "expired",
    "news",
    "portfolio",
)


def _coerce_lot_size(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else None


@dataclass
class _HealthState:
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    last_error: str | None = None
    last_success: float | None = None


class BrokerHealth:
    """Per-broker, per-capability cooldown state used by the router."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._states: dict[str, _HealthState] = {
            capability: _HealthState() for capability in CAPABILITIES
        }
        self._lock = threading.Lock()

    def state(self, capability: str) -> _HealthState:
        with self._lock:
            return self._states.setdefault(capability, _HealthState())

    def available(self, capability: str, now: float | None = None) -> bool:
        state = self.state(capability)
        return (self._clock() if now is None else now) >= state.cooldown_until

    def retry_after(self, capability: str, now: float | None = None) -> float:
        state = self.state(capability)
        moment = self._clock() if now is None else now
        return max(0.0, state.cooldown_until - moment)

    def record_success(self, capability: str) -> None:
        with self._lock:
            state = self._states.setdefault(capability, _HealthState())
            state.cooldown_until = 0.0
            state.consecutive_failures = 0
            state.last_error = None
            state.last_success = self._clock()

    def record_failure(self, capability: str, seconds: float, message: str) -> None:
        with self._lock:
            state = self._states.setdefault(capability, _HealthState())
            state.consecutive_failures += 1
            state.last_error = message
            state.cooldown_until = max(state.cooldown_until, self._clock() + max(0.0, seconds))

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                capability: {
                    "available": self._clock() >= state.cooldown_until,
                    "cooldown_seconds": round(max(0.0, state.cooldown_until - self._clock()), 3),
                    "consecutive_failures": state.consecutive_failures,
                    "last_error": state.last_error,
                    "last_success": state.last_success,
                }
                for capability, state in self._states.items()
            }


class RuntimeBroker(Protocol):
    def close(self) -> None: ...


class RuntimeRegistry(Protocol):
    def resolve(self, name: str) -> InstrumentId | None: ...

    def meta(self, instrument_id: InstrumentId) -> Mapping[str, object]: ...


@runtime_checkable
class RegisteredBroker(Protocol):
    @property
    def registry(self) -> RuntimeRegistry | None: ...


@runtime_checkable
class SearchableBroker(Protocol):
    def search(self, query: str) -> Sequence[Instrument]: ...


class RuntimeSession(Protocol):
    @property
    def broker(self) -> RuntimeBroker: ...

    def stop(self) -> None: ...


class BrokerRuntime[BrokerT: RuntimeBroker]:
    """One broker adapter plus its health and registry helpers.

    The adapter comes from a booted :class:`TradingSession` (``session.broker``),
    which owns broker mapping, token generation, and the instrument registry.
    ``close()`` stops the session when one is present, else closes the broker.
    """

    def __init__(
        self,
        name: str,
        broker: BrokerT | None,
        *,
        session: RuntimeSession | None = None,
        error: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.broker = broker
        self._session = session
        self.error = error
        self.health = BrokerHealth(clock)

    #: An exclusive runtime (an external source such as Yahoo) serves only the
    #: instruments that resolve to it, and nothing fails over to or from it.
    exclusive: bool = False

    @property
    def available(self) -> bool:
        return self.broker is not None

    @property
    def capabilities(self) -> object:
        return getattr(self.broker, "capabilities", None)

    @property
    def registry(self) -> RuntimeRegistry | None:
        return self.broker.registry if isinstance(self.broker, RegisteredBroker) else None

    def serves(self, capability: str) -> bool:
        """Whether the adapter declares *capability* (unlisted means unknown, so yes)."""
        declared = self.capabilities
        return not isinstance(declared, (list, tuple, set, frozenset)) or capability in declared

    def instrument(self, instrument_id: InstrumentId) -> Instrument | None:
        if self.broker is None:
            return None
        registry = self.registry
        resolved: InstrumentId | None = None
        if registry is not None:
            try:
                resolved = registry.resolve(str(instrument_id))
            except Exception:  # noqa: BLE001 - registry resolution is best effort
                resolved = None
        try:
            return instrument_from_id(resolved or instrument_id)
        except Exception:  # noqa: BLE001 - malformed ID must not crash the gateway
            return None

    def search(self, query: str) -> list[Instrument]:
        if not isinstance(self.broker, SearchableBroker):
            return []
        try:
            return list(self.broker.search(query))
        except Exception:  # noqa: BLE001 - search is best effort
            return []

    def lot_size(self, instrument_id: InstrumentId) -> int | None:
        if self.broker is None:
            return None
        registry = self.registry
        if registry is None:
            return None
        try:
            meta = registry.meta(instrument_id)
            return _coerce_lot_size(meta.get("lot_size"))
        except Exception:  # noqa: BLE001 - metadata is best effort
            return None

    def tick_size(self, instrument_id: InstrumentId) -> float | None:
        registry = self.registry
        if registry is None:
            return None
        try:
            value = float(str(registry.meta(instrument_id)["tick_size"]))
        except (KeyError, ValueError):  # no tick size, or not a number
            return None
        return value if value > 0 else None

    def known(self, instrument_id: InstrumentId) -> bool:
        """Whether the broker's own registry has this instrument registered."""
        if self.broker is None:
            return False
        registry = self.registry
        if registry is None:
            return False
        try:
            return bool(registry.meta(instrument_id))
        except Exception:  # noqa: BLE001 - registry metadata is best effort
            return False

    def budget(self) -> dict[str, Any] | None:
        """Request-budget state of this broker's outbound limiter, if registered."""
        limiter = registered_limiter(self.name)
        return None if limiter is None else limiter.budget_snapshot()

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.stop()
            except Exception:  # noqa: BLE001 - shutdown is best effort
                pass
            return
        if self.broker is None:
            return
        try:
            self.broker.close()
        except Exception:  # noqa: BLE001 - shutdown is best effort
            pass


def _session_config(name: str) -> AppConfig:
    """Serve config with order operations forced off: the gateway is data-only,
    whatever TRADEX_LIVE_ORDERS_ENABLED says."""
    from tradex_config.env import from_env, serve_config
    from tradex_domain import BrokerId

    config = serve_config(from_env(), broker_id=BrokerId(name.upper()), mode="live")
    return replace(config, live_orders_enabled=False)


def _boot_session(
    name: str, *, boot: Callable[[AppConfig], RuntimeSession] | None = None,
) -> RuntimeSession:
    """Boot one data-only session via an injected ``boot`` callable.

    The boot half (``tradex_runtime.data_only.boot_data_only``) is runtime
    code and must not be imported from ``market_data`` (import-linter:
    market_data layer). The composition root passes it in — see the
    ``data_only.py`` diff handed to W3A in the W3B report. Without an
    injected boot this raises, so ``build_runtimes`` leaves the broker
    unavailable instead of minting a second session.
    """
    if boot is None:
        raise RuntimeError(
            "no broker boot injected: pass brokers=/sessions=/session_factory "
            "to build_runtimes (data_only boot half belongs to runtime, W3A)"
        )
    return boot(_session_config(name))


def build_runtimes(
    config: GatewayConfig,
    *,
    session_factory: Callable[[str], RuntimeSession] | None = None,
    brokers: Mapping[str, RuntimeBroker | None] | None = None,
    sessions: Mapping[str, RuntimeSession | None] | None = None,
    boot: Callable[[AppConfig], RuntimeSession] | None = None,
) -> dict[str, BrokerRuntime[RuntimeBroker]]:
    """Build runtimes from ONE already-booted session per broker (C10/T4).

    ``brokers``/``sessions`` reuse the core's adapter/session — no second
    token mint or socket. ``session_factory`` remains for tests/callers
    that own booting. A failure leaves that broker unavailable.
    """
    if brokers is not None or sessions is not None:
        out: dict[str, BrokerRuntime[RuntimeBroker]] = {}
        for name in config.brokers:
            if sessions is not None and name in sessions:
                session = sessions[name]
                out[name] = (
                    BrokerRuntime(name, session.broker, session=session)
                    if session is not None
                    else BrokerRuntime(name, None, error="NoneSession")
                )
            elif brokers is not None and name in brokers:
                broker = brokers[name]
                out[name] = (
                    BrokerRuntime(name, broker)
                    if broker is not None
                    else BrokerRuntime(name, None, error="NoneBroker")
                )
            else:
                out[name] = BrokerRuntime(name, None, error="NotProvided")
        return out
    factory = session_factory or (lambda n: _boot_session(n, boot=boot))

    def _boot_one(name: str) -> BrokerRuntime[RuntimeBroker]:
        try:
            session = factory(name)
            return BrokerRuntime(name, session.broker, session=session)
        except Exception as exc:  # noqa: BLE001 - one broker outage must not stop the gateway
            # Error class only: message text must not reach the brokers surface.
            return BrokerRuntime(name, None, error=type(exc).__name__)

    # Sessions boot independent brokers (token mint + master load per
    # broker); sequential boots made cold start ~2min. Results are
    # collected in config order regardless of completion order.
    if len(config.brokers) <= 1:
        return {name: _boot_one(name) for name in config.brokers}
    with ThreadPoolExecutor(max_workers=min(4, len(config.brokers))) as pool:
        futures = {name: pool.submit(_boot_one, name) for name in config.brokers}
        return {name: futures[name].result() for name in config.brokers}
