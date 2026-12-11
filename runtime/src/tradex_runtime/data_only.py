"""Light data-only boot entry point (gateway severance, T19b).

``boot_data_only`` composes ONLY broker + bus into a started
:class:`DataOnlySession` — no ExecutionEngine, RiskManager, MTM service,
SQLite event store/idempotency guard, and no single-writer lock — for
read-only data planes (the gateway) that must never block or write the
trading process's spine.

This module is the severance seam: it imports only brokers/config/domain/
reactive plus the light runtime siblings (``context``, ``metrics``,
``live``), never ``startup``/``session_impl``/execution/strategy. The
gateway imports this entry point directly, so its import graph reaches
neither ``tradex_execution`` nor ``tradex_strategy`` — proven by
``lint-imports`` with no ``allow_indirect_imports`` and by a fresh-
interpreter ``sys.modules`` check (see the T19b report).

``boot(data_only=True)`` delegates here; the returned object duck-types
the small surface data-plane consumers use (``broker``, ``bus``, ``stop()``
plus ``engine``/``cache``/``event_store`` as ``None``).
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any, cast

from tradex_brokers import DhanBroker, PaperBroker, UpstoxBroker
from tradex_config.permissions import (
    assert_runtime_secret_permissions,
    assert_secret_file_mode,
)
from tradex_config.schema import AppConfig
from tradex_domain import BrokerId
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

from tradex_runtime.context import RuntimeContext
from tradex_runtime.metrics import MetricsRegistry

log = logging.getLogger(__name__)


class DataOnlySessionState(StrEnum):
    """Lifecycle states for a data-only session, mirroring SessionState.

    ``tradex_runtime.session_impl.SessionState`` is a ``StrEnum``, so
    trading code compares ``session.state == SessionState.READY``. This
    local mirror carries identical values without importing session_impl —
    that import would drag execution/strategy into the severed gateway
    graph (session_impl top-imports ExecutionEngine). StrEnum equality is
    by value, so ``state == SessionState.READY`` and ``state == "READY"``
    both hold; there is no domain ``SessionState`` to import instead.
    """

    READY = "READY"
    STOPPED = "STOPPED"


class DataOnlySession:
    """Started broker+bus session with no trading spine.

    ``engine``/``cache``/``event_store`` are ``None`` by construction: no
    ExecutionEngine, OMS cache or durable log exists on this path. ``stop``
    closes the broker and disposes the bus, best-effort and idempotent —
    the teardown the gateway's ``BrokerRuntime.close()`` relies on.
    """

    def __init__(
        self,
        *,
        broker: Any,
        bus: Any,
        broker_id: BrokerId,
        mode: Any,
        metrics: Any = None,
    ) -> None:
        self.broker = broker
        self.bus = bus
        self.broker_id = broker_id
        self.mode = mode
        self.metrics = metrics
        self.engine: None = None
        self.cache: None = None
        self.event_store: None = None
        # Interfaces' create_app defaults a missing attr to True; a
        # data-only session can never submit live orders, so say so.
        self.live_orders_enabled: bool = False
        self.state: DataOnlySessionState = DataOnlySessionState.READY
        self._stopped = False

    def stop(self) -> None:
        """Close the broker and dispose the bus (idempotent, best-effort)."""
        if self._stopped:
            return
        self._stopped = True
        self.state = DataOnlySessionState.STOPPED
        close = getattr(self.broker, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                log.warning("data-only broker close failed", exc_info=True)
        dispose = getattr(self.bus, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:
                log.warning("data-only bus dispose failed", exc_info=True)


def _teardown(broker: Any, bus: Any) -> None:
    """Best-effort rollback for a failed data-only boot."""
    close = getattr(broker, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            log.warning("broker close during data-only boot rollback failed", exc_info=True)
    dispose = getattr(bus, "dispose", None)
    if callable(dispose):
        try:
            dispose()
        except Exception:
            log.warning("bus dispose during data-only boot rollback failed", exc_info=True)


def boot_data_only(
    cfg: AppConfig,
    *,
    bus: ReactiveBus | ThreadSafeReactiveBus | None = None,
    broker: Any | None = None,
) -> DataOnlySession:
    """Data-plane boot: broker + bus in a started session, nothing else.

    The returned session exposes ``session.broker``/``session.bus`` and the
    broker interface (``history``/``ltp``/subscriptions);
    ``session.engine``/``cache``/``event_store`` are ``None``. The gateway's
    LiveHub subscribes on the broker adapter directly, so no market feed is
    composed here either.
    """
    if cfg.live_orders_enabled:
        raise ValueError(
            "data_only boot refused: live_orders_enabled is true — a session "
            "that can submit live orders must boot the full trading spine"
        )
    ctx = RuntimeContext.from_config(cfg)
    # The secret-permission gates are about credentials, not trading, so a
    # data plane reading the same credential files keeps them.
    for _secret in cfg.secret_files():
        assert_secret_file_mode(_secret)
    assert_runtime_secret_permissions(cfg.runtime_dir)

    injected = broker is not None
    if broker is None:
        if ctx.is_live:
            from tradex_runtime.live import build_broker_from_env

            # Order operations are structurally off: the adapter is built
            # with the live-order capability disabled, not merely gated.
            broker = cast(
                Any,
                build_broker_from_env(
                    cfg.broker_id.value, allow_order_operations=False
                ),
            )
        else:
            broker = {
                BrokerId.PAPER: PaperBroker,
                BrokerId.DHAN: DhanBroker,
                BrokerId.UPSTOX: UpstoxBroker,
            }[cfg.broker_id]()

    metrics = MetricsRegistry()
    if bus is None:
        bus = ReactiveBus(metrics=metrics)
        if ctx.threadsafe_bus:
            bus = ThreadSafeReactiveBus(cast(ReactiveBus, bus))

    try:
        broker.connect()
        if ctx.is_live:
            # Same wire-auth proof as the full boot, for adapters that
            # expose the probe. An adapter built from the environment must
            # expose it; an injected test double without one is trusted.
            verify = getattr(broker, "verify_connection", None)
            if callable(verify):
                if not verify():
                    raise RuntimeError(
                        "live broker failed wire authentication probe "
                        "(verify_connection)"
                    )
            elif not injected:
                raise RuntimeError(
                    "live broker failed wire authentication probe "
                    "(verify_connection)"
                )
        return DataOnlySession(
            broker=broker,
            bus=bus,
            broker_id=cfg.broker_id,
            mode=cfg.mode,
            metrics=metrics,
        )
    except BaseException:
        _teardown(broker, bus)
        raise


def _session_config(name: str):
    """Serve config with order operations forced off (moved from gateway brokers)."""
    from dataclasses import replace

    from tradex_config.env import from_env, serve_config
    from tradex_domain import BrokerId
    config = serve_config(from_env(), broker_id=BrokerId(name.upper()), mode="live")
    return replace(config, live_orders_enabled=False)


def boot_gateway_session(name: str, *, bus=None, broker=None):
    """Boot/refuse-grade one data-only session; injected broker = no second session (T4)."""
    return boot_data_only(_session_config(name), bus=bus, broker=broker)


def build_gateway_runtimes(config, *, brokers=None, sessions=None):
    """Runtimes for compat/hub wiring reusing already-booted core sessions."""
    from tradex_market_data.feed.broker_runtime import build_runtimes
    return build_runtimes(config, brokers=brokers, sessions=sessions,
                          session_factory=lambda n: boot_gateway_session(n))
