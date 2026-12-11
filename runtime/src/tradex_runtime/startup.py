"""Runtime boot — composition root for the v4 trading platform.

This is the ONLY place that wires all components together.
Fail-closed: any error during boot prevents session creation.

``boot`` also wires the extensions auto-discovery contract: every strategy
discovered in ``strategy/extensions`` is registered into a
``ReactiveStrategyEngine``, and every discovered scanner definition is bound
into the session's scanner engine (via ``scanner_engine``).
"""

from __future__ import annotations

import atexit
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from tradex_brokers import DhanBroker, PaperBroker, UpstoxBroker
from tradex_domain import BrokerId, Mode, Money, OrderRejectedError
from tradex_domain.constants import (
    BOOK_MATCHING,
    DEFAULT_BPS_DIVISOR,
    MODES,
    SERVICE_NAME,
    VERSION_DEFAULT,
)
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Instrument
from tradex_strategy.core.sizing import DEFAULT_MAX_ORDER_VALUE
from tradex_strategy.core.spec_validator import validate_strategy_spec

if TYPE_CHECKING:
    from tradex_runtime.session_impl import TradingSession
if TYPE_CHECKING:
    from tradex_market_data.feed.monitor import FeedStaleMonitor
    from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
    from tradex_market_data.feed.readiness import FeedReadiness
    from tradex_market_data.feed.service import FeedService

from tradex_config.permissions import assert_runtime_secret_permissions, assert_secret_file_mode
from tradex_config.schema import FEED_INSTRUMENTS_ENV, AppConfig
from tradex_execution.engine import (
    ExecutionEngine,
    MemoryIdempotencyGuard,
    RiskManager,
)
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    BrokerFillSource,
    PaperFillSource,
    SimulatedFillSource,
)
from tradex_execution.slippage import PercentageSlippageModel
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.scanner import DEFAULT_SCANNER_CALL_INTERVAL, ScannerEngine
from tradex_strategy.core.signal_builder import get_strategy
from tradex_strategy.extensions import all_definitions, all_scanners, all_strategies

from tradex_runtime.context import RuntimeContext
from tradex_runtime.logging_config import setup_structured_logging
from tradex_runtime.metrics import MetricsRegistry

log = logging.getLogger(__name__)


def _broker_available_cash(broker: Any) -> Decimal | None:
    """Available cash from broker funds, or None when it cannot be read.

    ``None`` means *unknown* — a funds call that fails, an adapter that does
    not report a balance, or a malformed account. The fail-closed cash gate
    treats unknown as a stop rather than as a zero or an infinite balance.
    """
    try:
        account = broker.get_account()
    except Exception:
        log.warning("Broker funds unavailable; cash gate will deny BUYs")
        return None
    balance = getattr(account, "balance", None)
    if balance is None:
        return None
    amount = getattr(balance, "amount", None)
    if amount is None:
        return None
    try:
        return Decimal(str(amount))
    except (ArithmeticError, TypeError, ValueError):
        # A balance that is not a number is an unreadable balance, and an
        # unreadable balance is unknown — never zero and never "sufficient".
        log.warning("Broker funds unreadable; cash gate will deny BUYs")
        return None


def _broker_matches_config(config: AppConfig, broker: Any) -> bool:
    """Validate that the injected broker matches the configured broker identity.

    Built-in adapters are checked by class. A custom injected adapter may expose
    ``provider`` or ``broker_id`` for an explicit identity check; otherwise its
    injection is treated as an intentional factory override and still must
    satisfy the runtime adapter contract at session start.
    """
    name = config.broker.name.strip().lower()
    if name == "paper":
        return isinstance(broker, PaperBroker)
    if isinstance(broker, DhanBroker):
        return name == "dhan"
    if isinstance(broker, UpstoxBroker):
        return name == "upstox"
    # Custom adapter — check provider/broker_id attribute.
    identity = getattr(broker, "provider", getattr(broker, "broker_id", None))
    if identity is None:
        return False
    value = getattr(identity, "value", identity)
    return str(value).strip().lower() == name


def _subscribe_orders_with_readiness(watchdog: Any, subscribe: Any) -> Any:
    """Wrap an order subscription so the readiness deadline starts at the attempt.

    The order-stream watchdog can only judge a stream that has answered at
    least once; a socket that never comes up has no frame age to measure. The
    subscription attempt is what starts the bounded deadline, so it is
    recorded here, at the one place where the subscription really happens.
    """
    def _subscribe(handler: Any) -> Any:
        watchdog.mark_subscribed()
        return subscribe(handler)

    return _subscribe


@dataclass(frozen=True, slots=True)
class _LiveFeedBundle:
    """Mode-composer output for live feed + recovery + tape services.

    The four feed components are typed (not ``Any``): the feed quartet's
    cooperation is the readiness gate, and mistyped wiring fails at boot
    instead of at the first stale tick.
    """

    market_feed: FeedService
    master_scheduler: Any
    feed_monitor: FeedStaleMonitor
    feed_recovery: FeedRecoveryCoordinator
    tape_recorder: Any


def _compose_live_feed(
    *,
    cfg: AppConfig,
    broker: Any,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    feed_supervisor: FeedReadiness | None,
    metrics: MetricsRegistry,
    order_watchdog: Any,
    handles_sink: Any = None,
) -> _LiveFeedBundle:
    """Wire the feed services. Live and paper share this one path (W3B T3);
    backtest/replay skip it."""
    from tradex_market_data.feed.integrity import FeedIntegrityTracker
    from tradex_market_data.feed.monitor import FeedStaleMonitor, SymbolCadenceMonitor
    from tradex_market_data.feed.recovery import (
        FeedRecoveryCoordinator,
        HistoryServiceHistoryProvider,
        ParquetHistoryProvider,
    )
    from tradex_market_data.feed.service import FeedService
    from tradex_market_data.feed.tape import open_tape_recorder
    from tradex_runtime.master_lifecycle import (
        InstrumentRefreshScheduler,
        MasterLoader,
    )

    if feed_supervisor is None:
        raise RuntimeError(
            "boot missing FeedReadiness before FeedService wiring",
        )
    integrity = FeedIntegrityTracker(metrics=metrics)
    tape_recorder = open_tape_recorder(broker=str(cfg.broker_id))
    # Fix round 1 (item 3 partial): register the tape AT CREATION. The
    # recorder opens its file here; every compose step below (feed,
    # monitors, recovery) can raise, and registering only after this
    # function returns leaked the open FD on any such failure.
    if handles_sink is not None:
        handles_sink.append(tape_recorder)
    market_feed = FeedService(
        broker=broker,
        bus=bus,
        supervisor=feed_supervisor,
        integrity=integrity,
        recorder=tape_recorder,
    )
    instrument_registry = getattr(broker, "registry", None)

    def _master_status(instrument: Any) -> object:
        iid = getattr(instrument, "instrument_id", None)
        meta_of = getattr(instrument_registry, "meta", None)
        if iid is None or not callable(meta_of):
            return None
        return meta_of(iid).get("master_status")

    cadence_monitor = SymbolCadenceMonitor(
        instruments=lambda: list(market_feed.wanted_instruments()),
        ticks=lambda instrument: market_feed.last_tick(instrument),
        status_of=_master_status,
        metrics=metrics,
    )
    try:
        # W3B T7: recovery reads through HistoryService (one history door).
        # The runtime wraps the SAME broker adapter it already booted —
        # BrokerRuntime is a no-boot wrapper, so no second session (T4).
        from tradex_market_data.config import GatewayConfig
        from tradex_market_data.directory import InstrumentDirectory
        from tradex_market_data.feed.broker_runtime import BrokerRuntime
        from tradex_market_data.feed.router import MarketDataRouter
        from tradex_market_data.history import HistoryService

        _broker_name = str(cfg.broker_id.value).lower()
        _runtimes = {_broker_name: BrokerRuntime(_broker_name, broker)}
        _gw_cfg = GatewayConfig(
            brokers=(_broker_name,),
            primary_history=_broker_name,
            primary_live=_broker_name,
            primary_quotes=_broker_name,
            primary_depth=_broker_name,
            primary_chain=_broker_name,
        )
        _history_service = HistoryService(
            InstrumentDirectory(_runtimes), MarketDataRouter(_gw_cfg, _runtimes)
        )
        history_provider: Any = HistoryServiceHistoryProvider(_history_service)
    except Exception:
        log.warning("live history provider unavailable", exc_info=True)
        try:
            history_provider = ParquetHistoryProvider()
        except Exception:
            history_provider = None
    # Task 10 (11) / fix round 1 (C1): no `on_history` here — the bar
    # aggregator does not exist yet at composition time. `boot()` binds the
    # hook to it after `wire_bar_aggregation`, but only in the shape that
    # wires strategies: the aggregator block is gated on `strategy_engine`,
    # so the serve shape with strategies unwired (`TradingSession.live()`,
    # `tradex serve` without strategy ids) has genuinely no aggregator and
    # no bus-Candle consumer to deliver to. In that shape recovery still
    # fail-closed gates READY on hole/tail continuity, and recovered bars
    # are discarded — loudly, per recovery, in
    # `FeedRecoveryCoordinator.recover`, never silently.
    feed_recovery = FeedRecoveryCoordinator(
        market_feed,
        supervisor=feed_supervisor,
        history_provider=history_provider,
        bus=bus,
        metrics=metrics,
        max_missing_bars=cfg.feed.max_missing_bars,
    )
    market_feed.set_recovery(feed_recovery)
    # The monitor owns the recovery *trigger*: a DEGRADED feed is handed to the
    # coordinator on the next poll, so a stale tape has a path back to READY
    # instead of a terminal DEGRADED that rejects every order for the life of
    # the session. Built after the coordinator so the same instance is wired on
    # both the monitor (poll trigger) and the feed (reconnect/cold-start path).
    feed_monitor = FeedStaleMonitor(
        market_feed,
        metrics=metrics,
        order_watchdog=order_watchdog,
        cadence_monitor=cadence_monitor,
        feed_recovery=feed_recovery,
    )
    master_scheduler: Any = None
    loader = getattr(broker, "master_loader", None)
    refresh_hook = getattr(broker, "ensure_master_fresh", None)
    if isinstance(loader, MasterLoader) and callable(refresh_hook):
        master_scheduler = InstrumentRefreshScheduler(
            cfg.broker_id.value.lower(), refresh_hook
        )
    return _LiveFeedBundle(
        market_feed=market_feed,
        master_scheduler=master_scheduler,
        feed_monitor=feed_monitor,
        feed_recovery=feed_recovery,
        tape_recorder=tape_recorder,
    )


def _compose_fill_source(
    cfg: AppConfig,
    broker: Any,
    slippage_model: Any,
    paper_clock: Callable[[], datetime] | None,
) -> Any:
    """Mode composer: pick the FillSource for the configured run mode."""
    if cfg.mode == Mode.PAPER:
        from tradex_runtime.paper_book_fill_source import PaperBookFillSource

        clock: Any = paper_clock
        if clock is None:
            from tradex_domain import SystemClock

            clock = SystemClock()
        if cfg.execution.fill_path == BOOK_MATCHING:
            return PaperBookFillSource(
                spread_bps=cfg.execution.book_spread_bps,
                clock=clock,
            )
        return PaperFillSource(slippage_model=slippage_model, clock=clock)
    if cfg.mode == Mode.BACKTEST:
        return SimulatedFillSource(slippage_model=slippage_model)
    if cfg.mode == Mode.LIVE:
        return BrokerFillSource(broker)
    if cfg.mode == Mode.REPLAY:
        return SimulatedFillSource(slippage_model=slippage_model)
    raise ValueError(f"unknown mode: {cfg.mode}")


@dataclass(frozen=True, slots=True)
class _DurabilityBundle:
    """Durability wiring output: idempotency guard, event log, risk
    baselines and the validation-report store. Handles are registered at
    creation (Task 20 item 3) so a failed boot closes every store opened
    here even when no session was ever built."""

    guard: Any
    event_store: Any
    baseline_store: Any
    validation_report_store: Any


def _compose_durability(
    cfg: AppConfig,
    ctx: RuntimeContext,
    *,
    validation_report_store: Any = None,
    handles_sink: Any = None,
) -> _DurabilityBundle:
    """Wire the durable stores (R1/R2, AC-9, AC-17).

    The event log is the single persistence authority (R1/R2): when a
    persistence path is configured the idempotency guard, event log,
    risk-baseline store and validation-report store all share that file;
    paper still gets a durable guard under the runtime dir when no path is
    configured. The validation-report store is built here (T19b) unless the
    caller injected one — rejection of a second writer is structural: the
    rehydrator is ``tradex_replay.validation.rehydrate_report``, the single
    writer entry point, and ``tradex_runtime`` never names the report class
    (it lives in ``tradex_analytics``, which this package may not import).
    """
    # Task 20 item 3 / fix round 1: register each handle IMMEDIATELY after
    # its construction, in construction order (guard, event store, baseline
    # store, report store). A later constructor raising must not leak the
    # SQLite connections built before it — boot()'s rollback closes the
    # sink, deduped by identity to exactly-once (T20).
    def _register(handle: Any) -> None:
        if handles_sink is not None and handle is not None:
            handles_sink.append(handle)

    # W1A T1: the journal is on in every mode. An unset persistence path
    # resolves to default_persistence_path(mode, broker) under the runtime
    # dir instead of silently running with no event store (paper before).
    from tradex_config.env import default_persistence_path

    effective_path = cfg.persistence.path or str(
        default_persistence_path(
            str(getattr(cfg.mode, "value", cfg.mode)),
            str(getattr(cfg.broker_id, "value", cfg.broker_id)),
            runtime_dir=cfg.runtime_dir,
        )
    )
    guard: Any = MemoryIdempotencyGuard()
    event_store: Any = None
    if effective_path:
        from tradex_execution.sqlite_event_store import SQLiteEventStore
        from tradex_execution.sqlite_store import SQLiteIdempotencyGuard

        guard = SQLiteIdempotencyGuard(effective_path)
        _register(guard)
        event_store = SQLiteEventStore(effective_path)
        _register(event_store)
    else:  # pragma: no cover — effective_path is never empty after T1
        _register(guard)

    baseline_store: Any = None
    if effective_path:
        from tradex_execution.risk_baseline_store import SQLiteRiskBaselineStore

        baseline_store = SQLiteRiskBaselineStore(effective_path)
        _register(baseline_store)

    if validation_report_store is None and effective_path:
        from tradex_execution.validation_report_store import ValidationReportStore
        from tradex_replay.validation import rehydrate_report

        validation_report_store = ValidationReportStore(
            effective_path, rehydrate=rehydrate_report
        )
        _register(validation_report_store)

    return _DurabilityBundle(
        guard=guard,
        event_store=event_store,
        baseline_store=baseline_store,
        validation_report_store=validation_report_store,
    )


def _select_strategies(
    cfg: AppConfig,
    all_strategies: Sequence[Any],
    all_definitions: Sequence[Any],
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Choose what this boot may wire.

    Discovery is not consent. Live mode wires exactly the ids the operator
    named, and refuses the example auto-register switch outright. Paper and
    backtest keep the historical switch.
    """
    if cfg.mode == Mode.LIVE:
        if cfg.execution.auto_register_examples:
            raise ValueError(
                "auto_register_examples is not allowed in live mode; name the "
                "strategies to trade with TRADEX_STRATEGY_IDS"
            )
        selected = set(cfg.execution.strategy_ids)
        if not selected:
            raise ValueError(
                "live mode requires TRADEX_STRATEGY_IDS naming the strategies "
                "to trade; discovery is not consent"
            )
        known = {strategy.strategy_id for strategy in all_strategies}
        known |= {definition.spec.id for definition in all_definitions}
        unknown = sorted(selected - known)
        if unknown:
            raise ValueError(
                f"TRADEX_STRATEGY_IDS names unknown strategies: {', '.join(unknown)}"
            )
        strategies = tuple(
            strategy
            for strategy in all_strategies
            if strategy.strategy_id in selected
        )
        definitions = tuple(
            definition
            for definition in all_definitions
            if definition.spec.id in selected
        )
        return strategies, definitions

    if not cfg.execution.auto_register_examples:
        return (), ()
    return tuple(all_strategies), tuple(all_definitions)


def boot(
    config: AppConfig | None = None,
    *,
    bus: ReactiveBus | ThreadSafeReactiveBus | None = None,
    broker: Any | None = None,
    wire_strategies: bool = True,
    feed_instruments: Sequence[Instrument] | None = None,
    cold_start_feed: bool = True,
    data_only: bool = False,
    validation_report_store: Any = None,
    reconciliation_monitor: Any = None,
    reconciliation_monitor_factory: Any = None,
    paper_clock: Callable[[], datetime] | None = None,
) -> TradingSession:
    """Fail-closed boot: compose all components into a ready TradingSession.

    This is the composition root — the ONLY place that wires everything together.
    Extension strategies are registered into a ``ReactiveStrategyEngine`` and
    discovered scanner definitions are bound into the session's scanner engine.

    Parameters
    ----------
    config : AppConfig | None
        Application configuration. If None, uses defaults (paper mode).
    feed_instruments : Sequence[Instrument] | None
        The tape a live session must be able to prove before it starts (AC-20).
        The composition root cold starts ``MarketFeed`` for this set, so the feed
        reaches ``READY`` because a history reconciliation ran, and the boot is
        refused when it does not. ``None`` (the default) falls back to
        ``config.feed_instruments``, which is where ``$TRADEX_FEED_INSTRUMENTS``
        lands — an operator names the tape, the platform does not guess one. An
        empty tape in live mode refuses the boot rather than serving a session
        that rejects every order. Offline modes ignore it entirely: they
        construct no feed.
    cold_start_feed : bool
        Whether a live boot must cold start the feed and prove tape continuity
        before the session starts (AC-20). ``True`` for every session that can
        submit orders. ``False`` is for data-only sessions (the gateway owns
        its own subscriptions and never trades): the feed is left unstarted and
        the boot no longer depends on intraday datalake history. Refused when
        ``live_orders_enabled`` is true — a session that can trade never gets
        the gate waived.
    data_only : bool
        Structural data-plane boot (the gateway): compose ONLY broker + bus
        into a ``TradingSession`` (``engine``/``cache``/``event_store`` are
        ``None``) and return it started. Constructs NO ExecutionEngine,
        RiskManager, MTM service, SQLite event store/idempotency guard, and
        takes NO single-writer lock — a read-only data plane can neither
        block the trading process nor write the trading event DB. Implies
        ``wire_strategies=False`` and ``cold_start_feed=False``; refused when
        ``live_orders_enabled`` is true (a session that can trade must boot
        the full spine). Risk-limit and persistence requirements are skipped
        because nothing here can trade; the secret-file permission gates
        still run.
    validation_report_store :
        A :class:`~tradex_execution.validation_report_store.ValidationReportStore`
        (or any object with the same read surface) to expose as
        ``session.validation_report_store`` for the AC-17 safety route.

        **Injected wins; otherwise composer-built (T19b).**
        ``_compose_durability`` builds the store over ``persistence.path``
        with ``tradex_replay.validation.rehydrate_report`` — the single
        writer entry point — so this package never names the report class
        (it lives in ``tradex_analytics``, which ``tradex_runtime`` may not
        import; see ``tests/test_import_boundaries.py``). ``None`` with no
        persistence path leaves the accessor ``None``, which the safety
        surface reports as *absent* rather than as "not promotable".
    reconciliation_monitor :
        A :class:`~tradex_runtime.reconciliation_monitor.ReconciliationMonitor`
        (or any object with the same ``start()``/``stop()`` surface) that
        continuously reconciles the OMS book against the venue and *adopts*
        venue positions when the read is clean.

        **Injected wins; otherwise composer-built (T19b).** The seam builder
        (``build_reconciliation_monitor_seams``) now lives in
        ``tradex_runtime.reconciliation_monitor`` beside the timer — it needs
        only ``tradex_execution.reconciliation`` — so ``boot`` builds the
        daemon itself when neither a monitor nor a factory is injected.
        ``tradex_interfaces.safety`` re-exports the builder for its existing
        import surface.
    reconciliation_monitor_factory :
        A callable ``(broker, cache, engine, metrics) -> monitor`` invoked inside
        the boot, *before* the session starts, so the returned monitor is
        running by the time ``boot()`` returns.

        Kept for callers that need a customised daemon: ``boot()`` supplies
        the components from the session it is already building, and the
        session owns the monitor's lifecycle. Overrides
        ``reconciliation_monitor`` when both are given, because a factory is
        strictly more capable: it sees the real broker and cache rather than
        objects a caller had to construct separately.

        ``None`` (the default) uses the built-in
        :func:`~tradex_runtime.reconciliation_monitor.build_reconciliation_monitor`
        unless ``reconciliation_monitor`` is passed.

    Returns
    -------
    TradingSession
        A fully initialized session in READY state.

    Raises
    ------
    Exception
        Any error during boot prevents session creation (fail-closed).
    """
    cfg = config or AppConfig()

    # AC-17 / lane 5c: turn on the structured logging that already existed.
    # ``setup_structured_logging`` was defined and unit-tested but had NO
    # production call site, so every real run emitted plain stdlib lines and the
    # correlation id was a contextvar nobody ever set. It is installed here,
    # before the first log line below, so boot's own output is structured too.
    #
    # First in the function on purpose: an operator who asks for JSON logs
    # should not have to read the first dozen lines of the boot sequence in the
    # other format, and a root logger configured once cannot be un-configured
    # by anything that follows.
    setup_structured_logging(
        SERVICE_NAME,
        json_format=cfg.logging.json_format,
        level=cfg.logging.level_value(),
    )
    log.info("Booting runtime context...")

    # 0. Safety gates
    if cfg.mode not in MODES:
        raise ValueError(
            f"unknown mode: {cfg.mode!r}, must be one of {sorted(MODES)}"
        )
    # Resolve the mode once into named predicates; the rest of boot reads intent
    # (ctx.is_live, ctx.is_online, …) instead of re-comparing the enum.
    ctx = RuntimeContext.from_config(cfg)
    if data_only:
        # Structural isolation for read-only data planes (arch gap C): the
        # gateway used to boot the full live spine behind a single flag and
        # could block the trading process on the writer lock while writing
        # the trading event DB. ``data_only`` never constructs that spine.
        from tradex_runtime.data_only import boot_data_only

        # DataOnlySession duck-types the data-plane surface (broker/bus/
        # stop); the cast keeps boot()'s TradingSession annotation for its
        # many full-spine callers (see tradex_runtime.data_only).
        return cast("TradingSession", boot_data_only(cfg, bus=bus, broker=broker))
    # AC-10 / lane 2f: in paper as well as live, no risk limit is optional. A
    # limit left at None refuses the boot; an operator who genuinely wants one
    # unlimited says so with the explicit UNBOUNDED sentinel. Backtest and
    # replay are offline (no venue to stop) and are not gated here.
    #
    # Checked FIRST, ahead of the other live preconditions, so a missing risk
    # limit is named as the missing risk limit rather than surfacing as some
    # later, more incidental gate while the operator is still filling in the
    # rest of a fresh config.
    if ctx.is_online:
        cfg.risk.require_limits()
    if ctx.is_live and cfg.broker_id == BrokerId.PAPER:
        raise ValueError("live mode requires a non-paper broker")
    if ctx.is_live and not cfg.live_enabled:
        raise ValueError("live mode requires live_enabled=true in config")
    # AC-17 / lane 5d: a credential file readable beyond its owner is a
    # defect, and the token layer only guarantees the mode of files IT created.
    # An operator-created ``.env.local`` was never stat-ed, so a world-readable
    # secret was entirely unguarded. Detect and refuse; never silently chmod,
    # because quietly fixing it hides the misconfiguration the operator needs
    # to know about. A MISSING file is legitimate (paper runs with no
    # credentials), so absence never blocks a boot.
    for _secret in cfg.secret_files():
        assert_secret_file_mode(_secret)
    # H/Task 4: scan the runtime dir for any group/world-readable secret
    # files the operator may have dropped in (token_state, idempotency DBs,
    # workspace sqlite, .env.local) and refuse to boot if any are permissive.
    assert_runtime_secret_permissions(cfg.runtime_dir)
    # W1A T1: no persistence path is no longer fatal — _compose_durability
    # resolves default_persistence_path(mode, broker), so live boots also
    # journal by default. (Supersedes test_live_boot_requires_persistence_path;
    # listed in the W1A hand-off for its owner.)
    if not cold_start_feed and cfg.live_orders_enabled:
        raise ValueError(
            "cold_start_feed=False leaves the tape unproven; a session that can "
            "submit live orders must keep the cold-start continuity gate on"
        )

    # 1. Create broker. Live brokers bind a real transport via the standard
    # interface (build_broker_from_env); paper/backtest/replay construct the
    # transport-less adapter directly (paper is transport-less by design).
    # An injected broker (seam for tests and the SDK factories) wins.
    if broker is None:
        if ctx.is_live:
            from tradex_runtime.live import build_broker_from_env
            broker = build_broker_from_env(
                cfg.broker_id.value,
                allow_order_operations=cfg.live_orders_enabled,
            )
        else:
            broker = {
                BrokerId.PAPER: PaperBroker,
                BrokerId.DHAN: DhanBroker,
                BrokerId.UPSTOX: UpstoxBroker,
            }[cfg.broker_id]()

    # 2. Create metrics registry
    metrics = MetricsRegistry()

    # 3. Create reactive bus. Live mode serializes publishes (RLock): the
    # broker feed thread, engine worker threads, and API callers all publish
    # concurrently, and a plain RxPY Subject must never be driven from two
    # threads at once. The feed thread's own quote → pipeline chain is
    # reentrant on the same thread, so the lock never delays it.
    if bus is None:
        bus = ReactiveBus(metrics=metrics)
        if ctx.threadsafe_bus:
            # bus is still the plain ReactiveBus just created above.
            bus = ThreadSafeReactiveBus(cast(ReactiveBus, bus))

    # 3b. Execution costs — the SAME slippage + fee models used by
    # BacktestEngine when callers configure them (HIGH-6b parity: backtest and
    # reactive paper/live net P&L must agree). Off by default (zero-cost model).
    slippage_model: Any = None
    if cfg.execution.slippage_bps is not None:
        slippage_model = PercentageSlippageModel(
            pct=cfg.execution.slippage_bps / DEFAULT_BPS_DIVISOR,
        )
    fee_calculator: FeeCalculator | None = (
        FeeCalculator() if cfg.execution.fees_enabled else None
    )

    # 4. Create fill source based on mode. Mode composer owns the branch;
    # everything downstream (risk, ledger, fees) is identical across paths.
    fill_source: Any = _compose_fill_source(
        cfg, broker, slippage_model, paper_clock
    )
    ctx.fill_source = fill_source

    # 4b. Durability (R1/R2) — wired by _compose_durability: guard, event
    # log, risk baselines and the validation-report store share the
    # persistence file, and every SQLite handle is registered AT CREATION
    # (Task 20 item 3) so a boot failing inside _boot_tail before the
    # session reaches the sink still closes them via _safe_teardown.
    boot_handles: list[Any] = []
    try:
        durability = _compose_durability(
            cfg, ctx,
            validation_report_store=validation_report_store,
            handles_sink=boot_handles,
        )
    except BaseException:
        # Fix round 1: the composer runs BEFORE the rollback try blocks
        # below, so a durability constructor failure rolls back here —
        # handles registered per-construction are closed exactly once by
        # _safe_teardown. Broker/bus stay untouched (neither is connected
        # at step 4b), exactly as on the pre-fix propagation path.
        _safe_teardown(
            session=None, broker=None, bus=None, writer_lock=None,
            handles=boot_handles,
        )
        raise
    guard = durability.guard
    event_store = durability.event_store

    # 4c. Single-writer guard (R2) — live only. Rate limiters are per-process;
    # two live writers on one account can jointly breach provider limits.
    writer_lock: Any = None
    # Capture the session built inside _boot_tail so a failed boot can pass it
    # to the rollback instead of None (full teardown even in NEW state).
    session_sink: list[Any] = []
    if ctx.is_live:
        from tradex_runtime.writer_lock import SingleWriterLock

        writer_lock = SingleWriterLock(
            Path(cfg.runtime_dir) / "live" / f"{cfg.broker_id.value.lower()}.writer.lock"
        )
        # Fix round 1 (item 3 partial): acquire INSIDE the try. The guard
        # + event store above are already created and registered in
        # boot_handles; an acquire outside the try propagated a
        # lock-held failure straight past _safe_teardown and leaked
        # both SQLite handles. On failure _held is False, so the
        # teardown's writer_lock.release() is a safe no-op.
        try:
            writer_lock.acquire()  # fail-closed if another live process is running
            atexit.register(writer_lock.release)  # stale-PID auto-clear covers crashes
            return _boot_tail(
                cfg, bus, broker, wire_strategies, writer_lock,
                fill_source=fill_source, metrics=metrics, guard=guard,
                fee_calculator=fee_calculator,
                event_store=event_store, feed_instruments=feed_instruments,
                cold_start_feed=cold_start_feed,
                validation_report_store=durability.validation_report_store,
                baseline_store=durability.baseline_store,
                reconciliation_monitor=reconciliation_monitor,
                reconciliation_monitor_factory=reconciliation_monitor_factory,
                _session_sink=session_sink,
                _handles_sink=boot_handles,
            )
        except BaseException:
            # C3: best-effort rollback so a failed live boot never
            # leaves a connected transport, a stranded writer lockfile,
            # or a subscribed bus.
            session = session_sink[0] if session_sink else None
            _safe_teardown(
                session=session, broker=broker, bus=bus,
                writer_lock=writer_lock, handles=boot_handles,
            )
            raise

    # C3: non-live branch also rolls back. Pass the session (if built) so the
    # helper runs full teardown even in NEW state.
    try:
        return _boot_tail(
            cfg, bus, broker, wire_strategies, None,
            fill_source=fill_source, metrics=metrics, guard=guard,
            fee_calculator=fee_calculator,
            event_store=event_store, feed_instruments=feed_instruments,
            cold_start_feed=cold_start_feed,
            validation_report_store=durability.validation_report_store,
            baseline_store=durability.baseline_store,
            reconciliation_monitor=reconciliation_monitor,
            reconciliation_monitor_factory=reconciliation_monitor_factory,
            _session_sink=session_sink,
            _handles_sink=boot_handles,
        )
    except BaseException:
        session = session_sink[0] if session_sink else None
        _safe_teardown(
            session=session, broker=broker, bus=bus, writer_lock=None,
            handles=boot_handles,
        )
        raise


def _safe_teardown(
    session: Any | None,
    broker: Any,
    bus: Any,
    writer_lock: Any | None,
    handles: Any = None,
) -> None:
    """Best-effort rollback used by every boot failure path (C3).

    Closes the broker, disposes the bus, stops the session (if
    built), closes every handle registered at creation (guard / event
    store / risk-baseline store / engine / tape — Task 20 item 3, so a
    failure before the session existed cannot leak their connections),
    and releases the writer lock (if any). Every call is
    wrapped in its own try/except so one failure does not mask another.
    Used by both the live and non-live branches of :func:`boot`.
    """
    # Brokers define close() (the same surface session.stop() uses);
    # there is no disconnect() on any adapter.
    close = getattr(broker, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            log.warning("broker close during boot rollback failed", exc_info=True)
    bus_dispose = getattr(bus, "dispose", None)
    if callable(bus_dispose):
        try:
            bus_dispose()
        except Exception:
            log.warning("bus dispose during boot rollback failed", exc_info=True)
    if session is not None:
        stop = getattr(session, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                log.warning("session stop during boot rollback failed", exc_info=True)
    # Close handles registered at creation (after the session stop, which
    # may already have closed some of them via its own teardown — closes
    # are idempotent, and dedup by identity keeps a doubly-registered
    # handle to a single close here). Prefer close(); fall back to
    # shutdown() for shapes like ExecutionEngine that expose only that.
    if handles:
        seen: set[int] = set()
        for handle in handles:
            if handle is None or id(handle) in seen:
                continue
            seen.add(id(handle))
            close = getattr(handle, "close", None)
            if not callable(close):
                close = getattr(handle, "shutdown", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    log.warning("handle close during boot rollback failed", exc_info=True)
    if writer_lock is not None:
        try:
            writer_lock.release()
        except Exception:
            log.warning("writer lock release during boot rollback failed", exc_info=True)


def _compose_strategies(
    cfg: AppConfig,
    *,
    bus: Any,
    broker: Any,
    engine: Any,
    limits: dict[str, Any],
    feed_instruments: Sequence[Instrument] | None,
    wire_strategies: bool,
) -> tuple[Any, Any]:
    """Wire the strategy engine + registry (step 6d of ``_boot_tail``).

    Returns ``(strategy_engine, strategy_registry)`` — both ``None`` when
    ``wire_strategies`` is false. Construction order, suppression of
    definition-replaced module instances, per-binding instantiation and
    fail-closed spec validation are unchanged from the inline block.
    """
    # 6d. Strategy engine — register every auto-discovered extension strategy
    # so user strategies (strategy/extensions) run without touching core.
    # Discovery already isinstance-filters against the Strategy protocol, so
    # registration cannot realistically fail; any error still aborts boot
    # (fail-closed — nothing is swallowed).
    #
    # C4: each raw strategy is also wrapped in a StrategyRuntime and
    # registered into a StrategyRegistry so the full CREATED→RUNNING→STOPPED
    # lifecycle is tracked.  The registry is started after session.start()
    # (start_all) and stopped inside session.stop() (stop_all, wired via a
    # closure below).  No broker or SQLite inside strategies — the runtime
    # enforces that by owning all I/O surfaces.
    # F-40: ONE sizer, built from the same ``limits`` the RiskManager above was
    # constructed from, so the gate and the sizer cannot size against different
    # accounts. Without this the engine fell back to ``unconfigured_sizer`` and
    # paper/live placed a fixed ~Rs 95,000 notional while backtest used a risk
    # budget — 8,333 vs 7,916 shares on the shipped ``sma_cross``.
    #
    # ``equity_source`` rather than a fixed ``equity``: each live signal sizes
    # against the balance the session actually holds. Backtest keeps its own
    # opening-capital sizer, and ``BacktestEngine`` resolves to the object it is
    # handed rather than building a second one, so one policy decides both modes.
    from tradex_strategy.core.sizing import account_sizer

    strategy_sizer = account_sizer(
        equity=Decimal("0"),
        max_order_value=limits["max_order_value"] or DEFAULT_MAX_ORDER_VALUE,
        risk_fraction=cfg.risk.risk_fraction,
        equity_source=(
            (lambda: _broker_available_cash(broker))
            if cfg.mode in (Mode.PAPER, Mode.LIVE)
            else None
        ),
    )

    strategy_engine: Any = None
    strategy_registry: Any = None
    if wire_strategies:
        from tradex_strategy.artifacts import StrategyArtifact
        from tradex_strategy.registry import StrategyRegistry
        from tradex_strategy.runtime import StrategyRuntime

        strategy_engine = ReactiveStrategyEngine(
            bus, engine.submit,
            fill_reference=cfg.execution.fill_reference,
            sizer=strategy_sizer,
            pending_max_age_bars=cfg.execution.pending_max_age_bars,
            # Read-only context views (Phase 6-7): strategies read
            # position/portfolio/market off the context — no live session
            # handle crosses the strategy boundary.
            positions_provider=lambda: engine.cache.all_positions(),
            balance_provider=lambda: Money(amount=engine.cash_snapshot().cash),
        )
        strategy_registry = StrategyRegistry()
        # Live wires only the ids the operator named; paper/backtest keep the
        # auto-register switch. Discovery is not consent.
        strategies, selected_definitions = _select_strategies(
            cfg, all_strategies, all_definitions
        )

        # The per-binding definition path (below) is active only when the
        # examples are opted in and a tape is named; it is resolved here so the
        # module-instance loop can suppress the instances it replaces.
        universe = tuple(
            cfg.feed_instruments if feed_instruments is None else feed_instruments
        )
        per_binding_active = bool(selected_definitions and universe)
        # A definition and a module-level instance can describe the same
        # strategy (the reference ``sma_cross_example`` instance and the
        # ``sma_cross`` definition). With the per-binding path active both
        # would register and trade the same instrument, so every order the
        # module instance places would be doubled by its per-binding twin. The
        # definition owns the strategy, so suppress the module instance it
        # replaces; the link is the strategy registry the module instance
        # registers under, whose name is the definition's spec id. A strategy
        # with no definition is untouched, preserving backward compatibility.
        suppressed_strategy_ids: set[str] = set()
        if per_binding_active:
            for definition in selected_definitions:
                # Convention: a module-level instance that a definition
                # replaces must be registered in the strategy registry under
                # the definition's spec id
                # (``register_strategy(definition.spec.id, instance)``).
                # This is the only link between a definition and its module
                # twin — the instance's own ``strategy_id`` is independent
                # (``sma_cross_example`` vs ``sma_cross``). A definition whose
                # twin is not registered under its spec id cannot be
                # suppressed here.
                owner = get_strategy(definition.spec.id)
                if owner is not None:
                    suppressed_strategy_ids.add(owner.strategy_id)
                else:
                    log.warning(
                        "definition %r has no module instance registered "
                        "under its spec id; if one exists it will not be "
                        "suppressed",
                        definition.spec.id,
                    )

        for strategy in strategies:
            if strategy.strategy_id in suppressed_strategy_ids:
                log.info(
                    "suppressing module instance %s: a definition binds it "
                    "per instrument",
                    strategy.strategy_id,
                )
                continue
            artifact = StrategyArtifact(
                strategy_id=strategy.strategy_id,
                version=str(getattr(strategy, "version", VERSION_DEFAULT)),
            )
            sid = strategy.strategy_id

            def _stop_one(sid: str = sid) -> None:
                # AC-8: stopping this strategy halts its order flow NOW,
                # disposes its subscriptions, and cancels its WORKING orders
                # (UNKNOWN-aware). Open positions and their protective legs
                # are left alone — flattening is a separate explicit command.
                # The engine does the per-strategy filtering itself, so the
                # whole order book can be handed over unchanged.
                strategy_engine.stop_strategy(
                    sid,
                    cancel=engine.cancel,
                    working_orders=engine.cache.all_orders(),
                )

            strategy_registry.register(
                StrategyRuntime(
                    artifact,
                    strategy,
                    on_pause=lambda sid=sid: strategy_engine.pause_strategy(sid),
                    on_resume=lambda sid=sid: strategy_engine.resume_strategy(sid),
                    on_stop=lambda sid=sid: _stop_one(sid),
                ),
            )
            strategy_engine.register(strategy)

        # Phase 4: definition/instance separation. A ``StrategyDefinition`` is
        # a factory + spec; expanding it over the named tape yields one
        # isolated instance per instrument, each addressable by a
        # ``<definition_id>:<symbol>`` strategy id. It is gated on the same
        # opt-in as the examples (``auto_register_examples``) because a
        # per-binding instance places orders exactly like the instance it
        # replaces — a boot that did not ask for examples must not acquire one
        # per symbol. A strategy that has a definition has its module instance
        # suppressed above, so only the per-binding instance trades; a strategy
        # with no definition is untouched.
        if per_binding_active:
            from tradex_strategy.core.definitions import instantiate_definitions

            for definition in selected_definitions:
                for instrument in universe:
                    bound_id = f"{definition.spec.id}:{instrument.symbol}"
                    (instance,) = instantiate_definitions(
                        [definition], [instrument], strategy_id=bound_id
                    )
                    artifact = StrategyArtifact(
                        strategy_id=bound_id,
                        version=str(getattr(instance, "version", VERSION_DEFAULT)),
                    )

                    def _stop_bound(sid: str = bound_id) -> None:
                        strategy_engine.stop_strategy(
                            sid,
                            cancel=engine.cancel,
                            working_orders=engine.cache.all_orders(),
                        )

                    strategy_registry.register(
                        StrategyRuntime(
                            artifact,
                            instance,
                            on_pause=lambda sid=bound_id: strategy_engine.pause_strategy(sid),
                            on_resume=lambda sid=bound_id: strategy_engine.resume_strategy(sid),
                            on_stop=lambda sid=bound_id: _stop_bound(sid),
                        ),
                    )
                    strategy_engine.register(instance)

        # Phase 3: validate every discovered strategy's declared spec at
        # boot. A strategy that declares a requirement the platform cannot
        # meet (unknown indicator/feature, unsupported timeframe, insufficient
        # warmup, unknown subscription) is a startup error, not a first-candle
        # runtime failure. Strategies without a spec declare nothing and are
        # valid. The full discovered set is validated, not just the
        # auto-registered ones, so a broken spec refuses the boot even when
        # the examples are not auto-registered.
        for strategy in all_strategies:
            spec = getattr(strategy, "spec", None)
            if spec is None:
                continue
            problems = validate_strategy_spec(spec)
            if problems:
                raise ValueError(
                    f"strategy {spec.id!r} declared requirements the platform "
                    f"cannot meet: {'; '.join(problems)}"
                )

        # Phase 4: a definition's spec is the spec every per-binding instance
        # will carry, so it is validated on the same terms even when no
        # universe was named and no instance was built. This keeps the gate
        # above intact for the instance-based path and extends it to the
        # definition-based one.
        for definition in all_definitions:
            problems = validate_strategy_spec(definition.spec)
            if problems:
                raise ValueError(
                    f"strategy {definition.spec.id!r} declared requirements the "
                    f"platform cannot meet: {'; '.join(problems)}"
                )

        # Fail-closed: a live session with no strategies is a no-op that wastes
        # a broker connection. Raise before connecting so the operator learns
        # the real problem, not a downstream feed/auth error.
        if cfg.mode == Mode.LIVE and strategy_engine is not None:
            count = len(strategy_engine.strategies)
            if count == 0:
                raise ValueError(
                    "live mode has no strategies registered; "
                    "set TRADEX_STRATEGY_IDS to name the strategies to trade"
                )

    return strategy_engine, strategy_registry


def _compose_scanner(
    cfg: AppConfig,
    *,
    broker: Any,
    bus: Any,
    metrics: Any,
    wire_strategies: bool,
    #: Inc4 integration: live/paper snapshot scans anchor to this
    #: clock. ``None`` (the production default path in ``_boot_tail``
    #: passes the session ``SystemClock``) selects ``SystemClock``.
    #: Backtest/replay never receive an anchor either way.
    clock: Any = None,
) -> Any:
    """Wire the scanner engine (step 7c of ``_boot_tail``).

    Returns ``None`` when ``wire_strategies`` is false. Backtest/replay scan
    the local parquet datalake; paper/live scan through the broker at the
    venue's quota (AC-13/AC-15), exactly as the inline block did.
    """
    # 7c. Scanner engine — bind the market provider so the session can run
    # every auto-discovered extension scanner. Backtest/replay modes scan
    # the local parquet datalake (offline, full Nifty universe) instead of
    # the broker; paper/live keep live data.
    scanner_engine: Any = None
    if wire_strategies:
        if cfg.mode in (Mode.BACKTEST, Mode.REPLAY):
            from tradex_market_data.market_provider import ParquetMarketProvider
            from tradex_market_data.window_loader import MarketWindowLoader
            # AC-15: the scanner's parquet store gets the session registry, so a
            # corrupt partition quarantined while the scanner reads the local
            # lake is counted on the very registry ``GET /metrics`` renders.
            # Use MarketWindowLoader as the canonical data loading entry point.
            scanner_market: Any = MarketWindowLoader(
                provider=ParquetMarketProvider(metrics=metrics)
            )
            # Local disk: a scan here costs no venue quota, so pacing it
            # would only add wall clock to a backtest.
            scanner_call_interval = 0.0
        else:
            scanner_market = broker
            # AC-13: paper/live scan through the *broker*, i.e. the same
            # venue quota the live feed is drawing from.  A 500-symbol scan
            # is 500 back-to-back calls into it, which is the degradation
            # the scanner's own rate limit exists to stop.  The interval
            # is stated here — the composition root is the only place that
            # knows the provider is a venue — rather than inferred from the
            # provider's class inside the engine.
            scanner_call_interval = DEFAULT_SCANNER_CALL_INTERVAL
        # Inc4 integration (X7): unanchored snapshot scans fetch nothing
        # by design, so the live/paper composition root opts in with the
        # live clock. A callable is passed (evaluated per scan), never a
        # frozen boot-time instant. Backtest/replay stay unanchored:
        # their windows anchor to streamed bar time, preserving replay
        # determinism. The streaming path is unaffected either way.
        if cfg.mode in (Mode.BACKTEST, Mode.REPLAY):
            scanner_as_of = None
        else:
            if clock is None:
                from tradex_domain import SystemClock

                clock = SystemClock()
            scanner_as_of = clock.now
        scanner_engine = ScannerEngine(
            market=scanner_market,
            min_call_interval=scanner_call_interval,
            as_of=scanner_as_of,
        )
        # G7: stream Candle events into the scanner's rolling buffer so
        # _history() can serve incremental data instead of re-fetching.
        from tradex_domain.market import Candle as _Candle
        bus.of_type(_Candle).subscribe(on_next=scanner_engine.consume)

    return scanner_engine


def _boot_tail(
    cfg: AppConfig,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    broker: Any,
    wire_strategies: bool,
    writer_lock: Any,
    *,
    fill_source: Any,
    metrics: MetricsRegistry,
    guard: Any,
    fee_calculator: FeeCalculator | None,
    event_store: Any = None,
    baseline_store: Any = None,
    feed_instruments: Sequence[Instrument] | None = None,
    cold_start_feed: bool = True,
    validation_report_store: Any = None,
    reconciliation_monitor: Any = None,
    reconciliation_monitor_factory: Any = None,
    _session_sink: Any = None,
    _handles_sink: Any = None,
) -> TradingSession:
    """Steps 5→end of :func:`boot`, extracted so the live path can be
    rollback-wrapped. The body is the original ``boot()`` logic unchanged.
    """
    # Function-local: keeps this module importable on its own and defers the
    # session module until boot actually runs (it is same-package, so this is
    # not a cross-package layering edge).
    from tradex_market_data.feed.readiness import FeedReadiness
    from tradex_runtime.reconciliation_monitor import build_reconciliation_monitor
    from tradex_runtime.session_impl import TradingSession

    def _register_handle(handle: Any) -> None:
        # Task 20 item 3: register at creation so a failure before the
        # session reaches the sink still gets the handle closed by
        # boot's _safe_teardown rollback.
        if _handles_sink is not None and handle is not None:
            _handles_sink.append(handle)

    feed_supervisor = (
        FeedReadiness() if cfg.mode in (Mode.PAPER, Mode.LIVE) else None
    )

    # 5. Create risk manager
    # AC-9: the per-strategy budgets are resolved by the strategy identifier,
    # not the ``name@version`` text, and are persisted so a restart does not
    # reset a tripped daily-loss/drawdown breaker. The baseline store shares
    # the same SQLite file as the event log (persistence.path) — one DB, one
    # subsystem. In-memory (no persistence path) it stays None and the in-RAM
    # baseline is used, exactly as before.
    # baseline_store is composed by _compose_durability in boot() and
    # passed in (registered there at creation, Task 20 item 3).
    # AC-10: ``UNBOUNDED`` becomes the RiskManager's own "no limit"
    # sentinel here, so the documented opt-out actually means unbounded instead
    # of -1, which would deny everything. See ``RiskConfig.effective_limits``.
    limits = cfg.risk.effective_limits()
    from tradex_domain import SystemClock

    risk_manager = RiskManager(
        max_order_value=cast("Decimal | None", limits["max_order_value"]),
        max_position_value=cast("Decimal | None", limits["max_position_value"]),
        max_orders_per_minute=cast("int | None", limits["max_orders_per_minute"]),
        reject_unknown_market_value=cfg.risk.reject_unknown_market_value,
        max_daily_loss_amt=cast("Decimal | None", limits["max_daily_loss_amt"]),
        max_drawdown_pct=cast("Decimal | None", limits["max_drawdown_pct"]),
        # Optional account-level exposure caps. ``None`` (the default) is
        # "no cap", so these are wired straight from the config rather than
        # through ``effective_limits`` — they are not boot-required limits.
        max_gross_exposure=cfg.risk.max_gross_exposure,
        max_net_exposure=cfg.risk.max_net_exposure,
        allow_short=cfg.risk.allow_short,
        # Live/paper evaluate risk on wall time. Backtests bind FakeClock
        # (or pass now=) — RiskManager raises without an explicit clock.
        clock=SystemClock(),
        # AC-10 / lane 2f: the master gate. When False, ``check()`` refuses
        # EVERY submit before any other gate runs. Bound to the same
        # ``AppConfig.live_orders_enabled`` the session gate reads, so the
        # documented "one config flip stops all order flow" is one flag.
        #
        # This gate is about order flow that leaves the machine, so it is bound
        # in live only. Paper trading IS order flow against a simulated venue
        # and is the whole point of the mode; closing its gate because the
        # operator never set a LIVE flag would make paper unrunnable by default
        # and would be a different control wearing this one name. The live
        # default is False, so a live session comes up refusing every submit
        # until the operator deliberately opens it.
        live_orders_enabled=(cfg.live_orders_enabled or cfg.mode != Mode.LIVE),
        # Live risk is never allowed to silently operate on an unmarked book.
        require_fresh_marks=(cfg.mode == Mode.LIVE or cfg.risk.require_fresh_marks),
        max_mark_age_seconds=cfg.risk.max_mark_age_seconds,
        # AC-9: per-strategy risk budgets, resolved by strategy id.
        budgets=cfg.risk.budgets,
        # C3: same registry as /metrics — rejection reasons + exposure gauges.
        metrics=metrics,
        # AC-9: durable per-strategy capital/drawdown baselines.
        baseline_store=baseline_store,
    )

    # 6. Create execution engine
    live_fail_closed = cfg.mode == Mode.LIVE
    durable_mode = cfg.mode in (Mode.PAPER, Mode.LIVE) and event_store is not None
    # MP-1: pass the durable fill dedup explicitly when a store is present
    # (plan Task 5 Step 5b). Mirror the engine's own construction branch so
    # LRU eviction still ticks `bus.applied_fills.evicted` — without the
    # hook the cap silently discarded fingerprints with no counter behind it.
    _fill_dedup = None
    if event_store is not None:
        from tradex_execution.idempotency import DurableFillDedup

        _fill_dedup = DurableFillDedup(
            cast(Any, event_store),
            on_evict=lambda: metrics.counter("bus.applied_fills.evicted").inc(),
        )
    engine = ExecutionEngine(
        bus=bus, fill_source=fill_source, risk_manager=risk_manager, metrics=metrics,
        idempotency_guard=guard, fee_calculator=fee_calculator,
        feed_supervisor=feed_supervisor,
        event_store=event_store,
        fill_dedup=_fill_dedup,
        require_risk=live_fail_closed,
        require_feed=cfg.mode in (Mode.PAPER, Mode.LIVE),
        require_durable_events=durable_mode,
    )
    _register_handle(engine)
    # Bind the OMS cache as the position source so ``max_position_value`` is
    # enforced against live cumulative exposure (qty * avg_price + incoming).
    risk_manager.set_positions_provider(engine.cache.all_positions)
    # Inc2b: pending/accepted orders reserve exposure at admission. The
    # provider is the same OMS snapshot the position provider reads, so
    # restart recovery (which runs below) restores reservations with no
    # parallel durable state, fills transfer residual-to-position, and
    # confirmed terminals release - all derived, no engine hook needed.
    risk_manager.set_orders_provider(engine.cache.all_orders)
    risk_manager.set_price_provider(engine.cache.get_quote)
    # Quote-driven MTM is attached before the session is exposed. This keeps
    # the cache, risk gate, API, and stream projections on one position book.
    from tradex_execution.mark_to_market import MarkToMarketService

    mark_to_market = MarkToMarketService(engine.cache, bus, metrics=metrics)
    # Keep the service on the session so shutdown can detach its subscription.
    # Paper MARKET fills reference the same cache quotes that drive MTM, so
    # paper fills and marks share one market reference.
    if cfg.mode == Mode.PAPER:
        fill_source.bind_cache(engine.cache)
    # Cash gate: live and paper must know the real balance. A BUY whose
    # notional cannot be covered is denied, and an unavailable balance denies
    # too (fail closed) rather than skipping the gate. Backtest/replay own
    # their own CashLedger and bypass this gate.
    if cfg.mode in (Mode.PAPER, Mode.LIVE):
        provider = cfg.risk.cash_provider or (
            lambda: _broker_available_cash(broker)
        )
        risk_manager.bind_cash_provider(provider)
        risk_manager.fail_closed_cash = True
    # W1A T2/R5: never clear a journal-rebuilt trip via the config default.
    # Only an explicit kill_switch_default=True trips (journaled) at boot.
    if cfg.kill_switch_default and not engine.kill_switch:
        engine.trip("kill_switch_default")

    # H7: pipeline errors must not be silent. The engine publishes
    # ``ErrorOccurred`` on the bus (engine.py:517, 524, 533); without a
    # subscriber those events are dropped. Wire a logger + counter so
    # operators see pipeline failures and the runtime exposes a metric.
    if metrics is not None:
        errors_total = metrics.counter("engine.errors.total")
        from tradex_domain.events import ErrorOccurred
        def _on_error(event):
            log.error("pipeline error: %s", event.error)
            errors_total.inc()
        # of_type() filters the bus stream to ErrorOccurred only;
        # the bus.subscribe() raw form would receive every event.
        bus.of_type(ErrorOccurred).subscribe(on_next=_on_error)

    # 6b. Event-sourced OMS recovery (B2/C1) — replay the durable event log to
    # rebuild the OMS projection. Runs BEFORE broker reconciliation (step 9)
    # so the diff is computed against the freshest local book. There is no
    # snapshot restore to follow; the log is the single persistence authority.
    # New lifecycle events are appended by ExecutionEngine._append (store is
    # injected above) — do not also bus-subscribe or classic events double-append.
    if event_store is not None:
        _recover_oms_from_events(event_store, engine.cache, engine)

    strategy_engine, strategy_registry = _compose_strategies(
        cfg, bus=bus, broker=broker, engine=engine, limits=limits,
        feed_instruments=feed_instruments, wire_strategies=wire_strategies,
    )

    # 7. Connect broker (loads instruments/registry for live brokers)
    broker.connect()
    # Live must prove wire auth before the session is READY. connect() only
    # loads instruments; a locally-unexpired JWT can still 401 at the venue.
    if cfg.mode == Mode.LIVE:
        verify = getattr(broker, "verify_connection", None)
        if not callable(verify) or not verify():
            raise RuntimeError(
                "live broker failed wire authentication probe (verify_connection)"
            )

    # 7a. Cold-boot cash seed. Runs after connect() because the funds call needs
    # the authenticated session: before connect the venue read fails, the seed
    # silently skips, and the post-connect reconciliation compares venue funds
    # against an unknown balance and trips startup_reconciliation_drift on every
    # boot. Cold boot only — the log is authoritative: when recovery already
    # restored a balance, that value wins over the broker figure (which may be
    # sampled at a different instant), and re-anchoring would duplicate the
    # opening balance. A log that already holds FILLS is never anchored from
    # broker funds either — that balance is net of those fills, so replaying
    # them again would double-count the history. Cash stays unknown instead, and
    # the fail-closed gate keeps denying until an operator records an anchor.
    if cfg.mode in (Mode.PAPER, Mode.LIVE):
        opening_cash = provider()
        if opening_cash is not None and engine.cash_anchor_missing:
            if engine.cache.all_orders():
                log.error(
                    "Event log holds fills but no opening balance; refusing to "
                    "anchor from broker funds. Cash remains unknown and BUYs are "
                    "denied until an operator records a CashAccountInitialized."
                )
            else:
                engine.restore_cash(opening_cash, re_anchor=True)

    # 7b. Bind the order/portfolio stream backend (live brokers only) so
    # callers using session.bus for OrderPlaced/OrderCancelled/OrderModified
    # (and live WS backends) reach the broker WebSocket instead of falling
    # back to a stub. Paper/backtest brokers expose no backend; any wiring
    # failure degrades to the existing bus fallback.
    stream_backend = None
    fill_bridge: Any = None
    # AC-12: order-stream frame-age watchdog. Stamped by the fill bridge on
    # every order frame; polled by the same owned monitor thread that already
    # watches the quote tape. Built here (before the bridge) so the bridge can
    # stamp it, and reused in the market-feed block below to join the poll.
    order_watchdog: Any = None
    if cfg.mode == Mode.LIVE:
        try:
            sb = getattr(broker, "stream_backend", None)
            if callable(sb):
                stream_backend = sb()
        except Exception as exc:
            raise RuntimeError("live order-stream backend unavailable") from exc
        from tradex_runtime.feed_monitor import OrderStreamWatchdog
        order_watchdog = OrderStreamWatchdog(
            feed_supervisor, probe=getattr(broker, "verify_connection", None)
        )
        # Live fill bridge: translate broker order-stream updates into bus
        # OrderFilled events so live fills reach the OMS (HIGH-4). Live boot
        # fails closed if this safety-critical bridge cannot be installed.
        if stream_backend is not None and hasattr(
            stream_backend, "subscribe_orders"
        ):
            try:
                from tradex_runtime.live_fill_bridge import (
                    LiveFillBridge,
                    TradeBookFillIdResolver,
                )

                # Every live provider must expose a trade-book identity seam.
                # Dhan calls it ``trade_book``; Upstox calls it
                # ``get_trade_book``. The resolver normalizes their row keys
                # and strict mode fails closed if identity is unavailable.
                # When the broker does not expose one, fall back to a non-strict
                # resolver so live fills can still land through the bridge (they
                # will be stamped with no fill_id and rely on the engine's
                # composite fingerprint, which is the documented backward-
                # compatible behavior until all live adapters ship a seam).
                trade_book = getattr(broker, "trade_book", None)
                if not callable(trade_book):
                    trade_book = getattr(broker, "get_trade_book", None)
                resolver = None
                if callable(trade_book):
                    # Inc2c: exclude already-durable trade identities before
                    # the resolver's quantity allowance. The probe reuses the
                    # engine's durable dedup authority (``_fill_dedup`` built
                    # above from the same event store) via a minimal Fill
                    # carrying only the venue trade id - the durable
                    # fingerprint for an identified fill is ``(fill_id,)``.
                    from tradex_domain.enums import OrderSide as _OrderSide
                    from tradex_domain.execution import Fill as _DomainFill
                    from tradex_domain.instruments import Equity as _Equity
                    from tradex_domain.value_objects import OrderId as _OrderId
                    from tradex_domain.value_objects import Price as _Price
                    from tradex_domain.value_objects import Quantity as _Quantity

                    _dedup = getattr(engine, "_fill_dedup", None)

                    def _durable_seen(order_id: str, trade_id: str) -> bool:
                        if _dedup is None:
                            return False
                        cached = engine.cache.get_order(order_id)
                        instrument = (
                            cached.instrument if cached is not None
                            else _Equity.of("NSE", "UNKNOWN")
                        )
                        probe_fill = _DomainFill(
                            order_id=_OrderId(value=order_id),
                            instrument=instrument,
                            side=_OrderSide.BUY,
                            quantity=_Quantity(value=Decimal("1")),
                            price=_Price(value=Decimal("1")),
                            fill_id=trade_id,
                        )
                        return bool(_dedup.seen(probe_fill))

                    resolver = TradeBookFillIdResolver(
                        trade_book, strict=False, durable_seen=_durable_seen,
                    )
                else:
                    log.warning(
                        "live broker does not expose an executed-trade identity seam; "
                        "live fills will use the engine's composite dedup fingerprint"
                    )
                subscribe_orders = _subscribe_orders_with_readiness(
                    order_watchdog, stream_backend.subscribe_orders
                )
                fill_bridge = LiveFillBridge(
                    bus, engine, subscribe_orders,
                    trade_id_resolver=resolver,
                    unsubscribe=getattr(stream_backend, "unsubscribe", None),
                    # Same registry as /metrics. Without it the bridge counts
                    # its average-price fallbacks (AC-7) on an object nothing
                    # ever reads, so the share of live fills booked without
                    # per-trade detail is invisible to an operator.
                    metrics=metrics,
                    # Stamp the AC-12 order-stream liveness clock on every
                    # frame so a silently dead order socket is detectable.
                    on_frame=order_watchdog.record_frame,
                    clock=SystemClock(),
                )
            except Exception as exc:
                raise RuntimeError("live fill bridge unavailable at boot") from exc
        else:
            # Live mode with no order-stream backend: broker fills can never
            # reach the OMS. Fail closed rather than run a diverging book.
            raise ValueError("live mode requires order-stream backend")

    scanner_engine = _compose_scanner(
        cfg, broker=broker, bus=bus, metrics=metrics,
        wire_strategies=wire_strategies,
        # Same live clock the risk gate evaluates on (line ~1172): one
        # wall-clock authority for the whole live/paper composition.
        clock=SystemClock(),
    )

    # 8. Create session — strategies registered, scanner engine bound
    # so ``session._scanner_engine.run(definition)`` works.
    # Live mode additionally wires the market feed and the daily master
    # refresh scheduler HERE (moved from ``TradingSession.live`` — the
    # composition root owns all wiring [REF-6]). The scheduler is started
    # only after the session is READY.
    market_feed: Any = None
    master_scheduler: Any = None
    feed_monitor: FeedStaleMonitor | None = None
    feed_recovery: FeedRecoveryCoordinator | None = None
    tape_recorder: Any = None
    if cfg.mode in (Mode.PAPER, Mode.LIVE):
        live = _compose_live_feed(
            cfg=cfg,
            broker=broker,
            bus=bus,
            feed_supervisor=feed_supervisor,
            metrics=metrics,
            order_watchdog=order_watchdog,
            handles_sink=_handles_sink,
        )
        market_feed = live.market_feed
        master_scheduler = live.master_scheduler
        feed_monitor = live.feed_monitor
        feed_recovery = live.feed_recovery
        # Tape handle registered at creation inside _compose_live_feed
        # (fix round 1) — not here, where a compose failure would never
        # reach. _safe_teardown dedups by identity, and the session's
        # after-stop tape hook plus the handles loop both close the
        # idempotent TapeRecorder on the session-built failure paths.
        tape_recorder = live.tape_recorder

    session = TradingSession(
        broker=broker,
        bus=bus,
        engine=engine,
        cache=engine.cache,
        broker_id=cfg.broker_id,
        mode=cfg.mode,
        scanner_engine=scanner_engine,
        scanner_definitions=all_scanners if wire_strategies else (),
        strategy_engine=strategy_engine,
        strategy_registry=strategy_registry,
        stream_backend=stream_backend,
                fill_bridge=fill_bridge,
        market_feed=market_feed,
        feed_supervisor=feed_supervisor,
        master_scheduler=master_scheduler,
        metrics=metrics,
        mark_to_market=mark_to_market,
        writer_lock=writer_lock,
        feed_monitor=feed_monitor,
        feed_recovery=feed_recovery,
        # Lane 5e: the reconciliation daemon. Composer-built by default
        # (T19b: the seam builder lives in tradex_runtime now); an injected
        # monitor or factory still wins. The session owns the lifecycle:
        # started in start(), stopped in stop() before the broker is torn
        # down.
        reconciliation_monitor=reconciliation_monitor
        or (
            (reconciliation_monitor_factory or build_reconciliation_monitor)(
                broker, engine.cache, engine, metrics
            )
        ),
        # AC-17 / lane 2e: the same store the engine appends to, handed to the
        # session so the safety surface can read the log it needs to date
        # UNKNOWN orders and find the last reconciliation. Before this the
        # route's ``getattr(session, "event_store", None)`` was always None
        # and every age it reported was ``None`` — an order of unknown age,
        # which is precisely the state an operator must not be shown as fresh.
        event_store=event_store,
        # AC-17 / lane 2e: composed by _compose_durability (injected wins,
        # else built over persistence.path with replay's rehydrator). See
        # ``boot``'s docstring.
        validation_report_store=validation_report_store,
    # AC-10 / lane 2f: bind the documented "one config flip stops all
    # order flow" control. ``AppConfig.live_orders_enabled`` is read by
    # ``from_dict`` and was read by nothing else, so the gate that
    # ``_make_order_gate()`` builds was dead. With the flag wired to the
    # session and its RiskManager master gate, flipping it refuses every
    # submit. As with the RiskManager gate, this closes order flow that
    # leaves the machine, so it is bound in live only; paper keeps it open.
    live_orders_enabled=(cfg.live_orders_enabled or cfg.mode != Mode.LIVE),
    )

    if _session_sink is not None:
        try:
            _session_sink.append(session)
        except Exception:  # pragma: no cover - defensive
            pass

    # F-39: the ``Quote -> Candle`` bridge. This is the missing middle between
    # the feed and every strategy: ``ReactiveStrategyEngine.register`` subscribes
    # to ``Candle``, and nothing else on the session bus publishes one, so
    # without this line ``on_bar`` never fires in paper/live and a strategy sits
    # subscribed and silent. ``wire_bar_aggregation`` was written for exactly
    # this call and had no production caller.
    #
    # It is built for every mode that wires strategies, not live only: paper
    # trading is the mode the parity bar is measured in, and a bridge that only
    # existed live would make the backtest-vs-paper tape comparison impossible.
    # The tape is the same ``cfg.feed_instruments`` the cold start resolves, so
    # one config field names the instruments rather than two lists drifting.
    bar_aggregator: Any = None
    if strategy_engine is not None:
        from tradex_runtime.bar_aggregator import wire_bar_aggregation

        tape = cfg.feed_instruments if feed_instruments is None else feed_instruments
        if tape:
            bar_aggregator = wire_bar_aggregation(
                bus,
                tape,
                Timeframe.M1,
                metrics=metrics,
                # Task 10 (11): every closed bar the aggregator publishes is
                # the recovery coordinator's resume anchor. Without this
                # hook ``record_closed_bar`` had no production caller, so
                # recovery always fetched from a stale (or cold-start)
                # window and re-counted holes already behind it. Forming
                # frames are ignored by the coordinator itself.
                on_bar_frame=(
                    feed_recovery.record_closed_bar
                    if feed_recovery is not None
                    else None
                ),
            )
            if market_feed is not None:
                market_feed.bind_bar_aggregator(bar_aggregator)
            if feed_recovery is not None:
                # Task 10 (11): bind recovered-bar delivery now that the
                # aggregator exists. The coordinator was composed earlier
                # (``_compose_live_feed``) with no hook because there was
                # nothing yet to hook to; binding it here -- before
                # ``_cold_start_feed`` below and before ``session.start()``
                # starts the stale monitor -- means the cold-start and
                # reconnect recoveries both seed the aggregator (hence the
                # bus ``Candle`` stream strategies read) before the
                # supervisor may go READY. Unbound, recovered bars were
                # counted and then discarded.
                feed_recovery.set_on_history(bar_aggregator.ingest_recovered_bars)
        else:
            log.warning(
                "no feed instruments named; bar aggregation is not wired, so no "
                "bar reaches any strategy. Set TRADEX_FEED_INSTRUMENTS to trade "
                "from live ticks."
            )

    # A5: the 15:30 half of the flush contract. ``SessionBarAggregator.flush``
    # says the caller closes the open bucket at the cash close, and nothing
    # did — so the day's last bar never closed and no strategy ever saw
    # 15:29-15:30. This timer is that caller. It is not wired for sessions
    # with no aggregator, and stopping it is a stop hook, so a boot that
    # fails after the start below leaves no thread behind.
    session_close: Any = None
    if bar_aggregator is not None:
        from tradex_runtime.session_close import SessionCloseFlush

        session_close = SessionCloseFlush(bar_aggregator.flush)

    # AC-10 / lane 2f: prove at boot that the order gate actually fires, so
    # "one config flip stops all order flow" is a fact and not a runbook claim.
    # The session builds the gate from the flag it was constructed with; boot
    # only exercises it. Flipping the flag false is a legitimate "stop trading
    # but keep the process" state, so the boot is not refused — the gate is
    # simply already closed, which is exactly what the operator asked for.
    gate_open = cfg.live_orders_enabled or cfg.mode != Mode.LIVE
    if gate_open:
        session.assert_order_gate_open()  # open gate: must not raise
    else:
        try:
            session.assert_order_gate_open()  # closed gate: must raise
        except OrderRejectedError:
            log.warning(
                "live_orders_enabled=false: the order gate is closed; every "
                "submit on this session is refused by design"
            )

    # 9. Live restart reconciliation (R1) — run BEFORE session.start() so
    # a *new* critical drift never leaves the session in READY (C2).
    # The strategy engine is already subscribed at this point, but the
    # session services are gated on _check_ready(), so the strategy
    # cannot place an order until session.start() transitions to READY.
    # A pre-configured ``kill_switch_default=True`` is NOT a "new" trip;
    # the session still goes READY so the user can observe rejection.
    reconcile_tripped = False
    if cfg.mode == Mode.LIVE:
        if event_store is None:
            log.critical(
                "Refusing to start session: live mode requires a durable "
                "event store (persistence.path must yield SQLiteEventStore)."
            )
            if not engine.kill_switch:
                engine.trip_kill_switch(reason="DURABLE_EVENTS_UNAVAILABLE")
            reconcile_tripped = True
        else:
            reconcile_tripped = _run_startup_reconciliation(broker, engine, session)
        if reconcile_tripped:
            log.critical(
                "Refusing to start session: kill switch tripped during "
                "startup reconciliation. Inspect drift before clearing."
            )
        # AC-12 / lane 3b: after any *subsequent* order/portfolio socket
        # reconnect, re-read orders and positions from the venue through the
        # same reconciliation path (never resume blind). Installed on the
        # order-stream backend, which mixes in AutoReconnectMixin and fires
        # set_reconnect_hook after each successful reopen.
        _install_post_reconnect_reread(
            broker, engine, stream_backend, session, order_watchdog
        )

    # C4: attach strategy-registry / bar-aggregator / tape teardown via
    # explicit stop hooks (not ``session.stop`` monkey-patching). Registry
    # stops before the feed; aggregator and tape close after, so no tick can
    # race a dispose.
    if session_close is not None:
        session.add_stop_hook(session_close.stop, phase="before")
    if strategy_registry is not None:
        session.add_stop_hook(strategy_registry.stop_all, phase="before")
    if bar_aggregator is not None:
        _aggregator = bar_aggregator

        def _dispose_bar_aggregator() -> None:
            try:
                _aggregator.dispose()
            except Exception:  # pragma: no cover - defensive teardown
                log.warning("bar aggregator dispose failed", exc_info=True)

        session.add_stop_hook(_dispose_bar_aggregator, phase="after")
    if tape_recorder is not None:
        _recorder = tape_recorder

        def _close_tape_recorder() -> None:
            try:
                _recorder.close()
            except Exception:  # pragma: no cover - defensive teardown
                log.warning("tape recorder close failed", exc_info=True)

        session.add_stop_hook(_close_tape_recorder, phase="after")

    if not reconcile_tripped:
        if cold_start_feed:
            # 9b. Cold start the market feed (Flow D step 5, AC-20): start the
            # feed, reach READY, or refuse to start. The feed is constructed and
            # wired to the fail-closed recovery coordinator in step 8, but nothing
            # called ``MarketFeed.start()`` — the coordinator only ever ran on a
            # socket reconnect — so the supervisor sat at RESYNCHRONIZING for the
            # life of the session and every live order was refused with
            # ``feed_not_ready``. The cold start is the one moment the feed proves
            # itself, and this is the one place that can demand it: it runs BEFORE
            # ``session.start()`` so the session is never READY over a feed that
            # has not proven itself, and it raises rather than warns, so a failed
            # proof is a boot that did not happen. It is skipped when there is no
            # feed (paper/backtest/replay construct none), when reconciliation
            # above already refused, and for a data-only session booted with
            # ``cold_start_feed=False``: the gateway owns its own subscriptions and
            # must not need intraday datalake history merely to own the broker.
            # ``boot`` refuses that flag when live orders are enabled.
            #
            # The tape is the operator's to name and ``AppConfig`` resolves it from
            # ``$TRADEX_FEED_INSTRUMENTS`` on every construction, so the
            # unattended paths (``TradingSession.live()``, ``quick_start_live.py``,
            # the CLI) trade as soon as the variable is set. The keyword is the
            # override, and an explicit empty sequence stays empty rather than
            # falling back to the environment — a caller that means "no tape" gets
            # the refusal below, not a surprise.
            named_tape = (
                cfg.feed_instruments if feed_instruments is None else feed_instruments
            )
            _cold_start_feed(session, market_feed, named_tape, paper=cfg.mode == Mode.PAPER,
                         no_stream=cfg.broker_id == BrokerId.PAPER)

        # 10. Start session, then the refresh daemon (started last so nothing
        # after it can strand it).
        #
        # Everything from here to the scheduler start runs under one rollback:
        # ``boot()``'s own handlers pass ``session=None`` to
        # ``_safe_teardown`` (the session is built here, not there), so a
        # failure after ``start()`` would otherwise leave the engine, feed,
        # tape recorder and stop hooks running with nobody holding the session.
        try:
            session.start()
            # C4: transitions all CREATED runtimes → RUNNING after session is READY.
            if strategy_registry is not None:
                strategy_registry.start_all()
            if master_scheduler is not None:
                master_scheduler.start()
            if session_close is not None:
                session_close.start()
        except BaseException:
            try:
                session.stop()
            except Exception:  # pragma: no cover – defensive teardown
                log.warning(
                    "session rollback after a failed boot failed", exc_info=True
                )
            if _session_sink is not None:
                _session_sink.clear()
            if market_feed is not None:
                # ``stop()`` returns early for a session that never reached
                # READY, so the feed cold started above would keep streaming.
                try:
                    market_feed.stop()
                except Exception:  # pragma: no cover – defensive teardown
                    log.warning(
                        "market feed rollback after a failed boot failed",
                        exc_info=True,
                    )
            raise
    else:
        # Leave session in NEW; caller can stop() to release resources.
        # Mark the master scheduler's expected-state so it is not started.
        master_scheduler = None

    log.info("Runtime context ready")
    return session


def _cold_start_instruments(
    market_feed: Any, requested: Sequence[Instrument] | None
) -> tuple[Instrument, ...]:
    """The instruments a cold start must prove continuity for, de-duplicated.

    The caller's watchlist first, then whatever the feed is already subscribed
    to: ``MarketFeed.start`` stops before it subscribes, so an instrument some
    other component subscribed before the boot would otherwise be dropped from
    the very set the boot is trying to prove.
    """
    ordered: dict[Any, Instrument] = {}
    existing = market_feed.snapshot_instruments()
    for instrument in (*(requested or ()), *existing):
        ordered.setdefault(instrument.instrument_id, instrument)
    return tuple(ordered.values())


def _cold_start_feed(
    session: Any,
    market_feed: Any,
    requested: Sequence[Instrument] | None,
    *,
    paper: bool = False,
    no_stream: bool = False,
) -> None:
    """Start the live market feed and let its recovery verdict gate the boot.

    Fail-closed (AC-20, Flow D step 5). ``MarketFeed.start`` drives the same
    recovery coordinator a reconnect drives and refuses with
    ``FeedNotReadyError`` when the tape between the last bar this process saw
    and now cannot be proven; a connected socket proves nothing, so a session
    that could not reconcile must not start. A feed that returns *without* a
    verdict — no coordinator wired, so nothing was proven at all — is refused
    here too rather than read as a pass.

    No feed (paper/backtest/replay) is a no-op. An **empty tape in live mode is
    a refusal**: nothing named this process to stream anything, so there is
    nothing to reconcile and nothing to claim, and a session that comes up
    ``READY`` over a feed that was never started rejects every order with
    ``feed_not_ready`` for the life of the process while looking healthy to
    ``/health/ready``. The tape is the operator's to name — never a default
    index, a scanner universe or the account's own exposure — so the refusal
    says which setting to set instead of guessing on their behalf.
    """
    if market_feed is None:
        return
    instruments = _cold_start_instruments(market_feed, requested)
    if paper and (no_stream or not instruments):
        # Paper reaches READY through the same recovery verdict as live; with
        # nothing named there is nothing to prove, so the verdict is vacuous
        # (live refuses here, because live money rides on the tape); the
        # in-process PaperBroker has no socket to subscribe at all.
        sup = market_feed.supervisor
        sup.connected()
        epoch = sup.recovery_started()
        sup.recovery_succeeded(last_event_at=None, recovered_through=None, epoch=epoch)
        return
    if not instruments:
        # Nothing named this process to stream anything, so there is nothing to
        # reconcile and nothing to claim. Handing back a session would come up
        # ``READY`` over a feed that was never started and refuse every order
        # with ``feed_not_ready`` for the life of the process while looking
        # healthy to ``/health/ready`` — an operator who reads a log line is an
        # operator who trades on it. The tape is the operator's to name, so the
        # refusal says which setting to set rather than guessing on their
        # behalf: never a default index, a scanner universe, or the account's own
        # exposure (all three were priced and rejected — see lane c1's report).
        raise ValueError(
            "live boot refused: no tape named, so tape continuity is unproven and "
            f"every order would be refused with feed_not_ready. Set "
            f"${FEED_INSTRUMENTS_ENV}=EXCHANGE:SYMBOL[,EXCHANGE:SYMBOL...] to name "
            "the instruments this session trades (e.g. "
            f"${FEED_INSTRUMENTS_ENV}=NSE:RELIANCE), or pass "
            "boot(feed_instruments=[...]). Paper, backtest and replay need no tape "
            "and are unaffected."
        )
    try:
        session.start_market_feed(instruments)
    except BaseException:
        # The feed subscribed before it could prove itself; stop it so a
        # refused boot leaves no live stream behind a session that never
        # started, then let the refusal out (boot's C3 rollback then closes the
        # broker and releases the writer lock).
        try:
            market_feed.stop()
        except Exception:  # pragma: no cover – defensive teardown
            log.warning("market feed stop after a refused cold start failed",
                        exc_info=True)
        log.critical(
            "Refusing to start session: the market feed could not prove tape "
            "continuity for %d instrument(s) — %s",
            len(instruments), market_feed.supervisor.state.value,
        )
        raise
    if not market_feed.supervisor.ready:
        market_feed.stop()
        log.critical(
            "Refusing to start session: the market feed cold start returned "
            "without reaching READY (state=%s)", market_feed.supervisor.state.value,
        )
        raise RuntimeError(
            "live boot refused: the market feed did not reach READY "
            f"(state={market_feed.supervisor.state.value})"
        )
    log.info(
        "Market feed cold start reached READY for %d instrument(s)",
        len(instruments),
    )


def _reconcile_cash(broker: Any, engine: Any) -> tuple[bool, list[Any]]:
    """Compare the engine's cash against broker funds.

    The local ledger is authoritative for what this process did; the broker is
    authoritative for what the account actually holds. A difference means one
    of them is wrong — a deposit, withdrawal, or charge the log never saw — so
    it is reported as HIGH drift and stops admission until an operator records
    the venue's figure as a ``CashAccountInitialized`` or ``CashReconciled``.

    Inc2d (X3): returns ``(available, drifts)``. ``available`` is False when
    the venue funds snapshot cannot be read as a number (call raises, no
    balance) or when no reconciler is bound, so the startup gate in
    :func:`_run_startup_reconciliation` can fail closed on missing evidence
    instead of treating unknown funds as "no drift". An unknown *local*
    balance returns ``(True, [])``: that is the cash gate's fail-closed
    domain (BUYs deny), not the venue snapshot's availability - the venue
    figure was read; there is simply nothing local to compare it against.
    """
    reconciler = getattr(engine, "_reconciler", None)
    if reconciler is None:
        return False, []
    try:
        venue = broker.get_account()
    except Exception as exc:  # noqa: BLE001 - availability decided by caller gate
        log.warning("startup cash reconcile unavailable: %s", exc)
        return False, []
    venue_balance = getattr(venue, "balance", None)
    if venue_balance is None:
        return False, []

    snapshot = engine.cash_snapshot()
    if snapshot.cash is None:
        return True, []
    # A balance we cannot read as a number is unavailable venue evidence:
    # the startup gate fails closed on it rather than reporting no drift.
    try:
        local_amount = Decimal(str(snapshot.cash))
        venue_amount = Decimal(str(venue_balance.amount))
    except (ArithmeticError, TypeError, ValueError):
        log.warning("startup cash reconcile unreadable; treating as unavailable")
        return False, []
    if not (isinstance(venue_amount, Decimal) and venue_amount == venue_amount):
        return False, []

    from tradex_domain.execution import Account
    from tradex_domain.value_objects import AccountId, Money

    local = Account(
        account_id=getattr(venue, "account_id", AccountId("local")),
        balance=Money(amount=local_amount),
    )
    normalised = Account(
        account_id=getattr(venue, "account_id", AccountId("local")),
        balance=Money(amount=venue_amount),
    )
    drifts = reconciler.compare_funds(local, normalised)
    for item in drifts:
        log.warning(
            "startup cash drift: local=%s venue=%s — a deposit, withdrawal, or "
            "charge is not in the local ledger",
            local_amount, venue_amount,
        )
    return True, drifts


def _install_post_reconnect_reread(
    broker: Any,
    engine: Any,
    stream_backend: Any,
    session: Any = None,
    order_watchdog: Any = None,
) -> None:
    """Re-read the venue book after every order/portfolio stream reconnect.

    AC-12/3b: a dropped order/portfolio socket reconnects and replays its
    subscription, but the socket carries only *incremental* updates — anything
    that changed at the venue while it was down is never re-delivered. Without
    a re-read the session would resume blind and a resting order or position
    could silently diverge.

    This wires the *existing* reconnect hook (:meth:`set_reconnect_hook`) on
    the order-stream backend to the *existing* reconciliation
    (:func:`_run_startup_reconciliation`), which re-reads
    ``get_orderbook()`` + ``get_positions()``, runs ``engine.reconcile``,
    refreshes the OMS cache, and trips the kill switch on HIGH/CRITICAL drift.
    The hook fires only on a real reconnect (never on the initial connect), so
    a session whose socket never dropped performs no extra re-read.

    The re-read also refreshes the session's retained drift (AC-17 / lane 2e),
    which is why the session is captured: after a reconnect the safety surface
    must report the comparison that was *just* made, not the one from boot.

    Best-effort: backends without a reconnect hook (paper, fakes) are skipped
    and reconciliation failure is already contained by the callee.
    """
    if stream_backend is None:
        return
    set_hook = getattr(stream_backend, "set_reconnect_hook", None)
    if not callable(set_hook):
        return

    def _reread() -> None:
        log.info("order/portfolio stream reconnected; re-reading venue book")
        if order_watchdog is not None:
            order_watchdog.reset()  # new socket gets a fresh readiness deadline
        try:
            _run_startup_reconciliation(broker, engine, session)
        except Exception:  # noqa: BLE001 — hook must not abort the receive loop
            log.warning("post-reconnect venue re-read failed", exc_info=True)

    set_hook(_reread)


def _required_snapshot(value: Any) -> bool:
    """True when a broker snapshot payload counts as available evidence.

    ``None`` is unavailable; a non-list payload is partial/malformed and
    likewise cannot prove the book. An empty list is a real snapshot.
    """
    return isinstance(value, list)


def _run_startup_reconciliation(broker: Any, engine: Any, session: Any = None) -> bool:
    """Reconcile the venue book; return whether startup must remain blocked."""
    # Snapshot the prior state so we can detect a *new* trip below.
    kill_switch_was_set = bool(engine.kill_switch)
    try:
        book = broker.get_orderbook()
    except Exception as exc:  # noqa: BLE001 - availability is decided below
        log.warning("startup order-book reconcile unavailable: %s", exc)
        book = None
    try:
        broker_positions = broker.get_positions()
    except Exception as exc:  # noqa: BLE001 - availability is decided below
        log.warning("startup position reconcile unavailable: %s", exc)
        broker_positions = None
    # X3 / Inc2d: fail closed when ANY required snapshot is unavailable,
    # not only when both are missing. ``engine.reconcile`` guards each
    # input independently, so a single missing input would otherwise
    # silently skip that comparison and still reach READY. Cash is
    # probed the same way: an unreadable balance is missing evidence,
    # not "no drift" (see ``_reconcile_cash`` availability result).
    cash_available, cash_drifts = _reconcile_cash(broker, engine)
    unavailable = [
        name
        for name, ok in (
            ("orderbook", _required_snapshot(book)),
            ("positions", _required_snapshot(broker_positions)),
            ("cash", cash_available),
        )
        if not ok
    ]
    if unavailable:
        log.critical(
            "Trading HALTED: required broker snapshot(s) unavailable at "
            "startup reconciliation (%s) — cannot prove local book "
            "matches venue. Startup refuses new exposure.",
            ", ".join(unavailable),
        )
        engine.trip_kill_switch(reason="RECON_UNAVAILABLE")
        # Always refuse READY: unlike kill_switch_default=True (intentional
        # observe-rejects), recon-unavailable means we cannot verify the book.
        return True
    drifts = engine.reconcile(
        broker_orders=book, broker_positions=broker_positions,
    )

    # Cash is part of the book: a deposit, withdrawal, or charge at the venue
    # changes what the account can afford, and nothing else in the log records
    # it. Drift here means the local balance is a number we cannot trust.
    # (Availability was already decided above; this reuses its drift list.)
    drifts.extend(cash_drifts)
    # AC-17 / lane 2e: retain the complete outcome — orders, positions AND
    # cash — so a session halted for a funds imbalance never reports that it
    # reconciled and found nothing. ``None`` on the session is reserved for
    # "never reconciled"; an empty tuple is "reconciled, found nothing".
    if session is not None and hasattr(session, "record_reconciliation"):
        session.record_reconciliation(drifts)
    if book is not None:
        for row in book:
            current = engine.cache.get_order(row.order_id.value)
            if current is not None and current.status != row.status:
                engine.cache.update_order(row)
    if drifts:
        for item in drifts:
            log.warning("startup drift: %s", item)
        critical = [
            d for d in drifts
            if str(getattr(d, "severity", "")).upper()
            in ("HIGH", "CRITICAL")
        ]
        if critical:
            log.critical(
                "Trading HALTED: %d unreconciled HIGH/CRITICAL drift "
                "item(s) between local book and broker at startup "
                "(e.g. %s). Trip kill switch to prevent trading on a "
                "diverged book.",
                len(critical),
                ", ".join(
                    getattr(d, "key", "") or getattr(d, "symbol", "")
                    for d in critical[:5]
                ),
            )
            engine.trip_kill_switch(
                reason="startup_reconciliation_drift"
            )
            return True
    # A configured halt alone permits observation; a new halt blocks startup.
    return (not kill_switch_was_set) and bool(engine.kill_switch)



def _recover_oms_from_events(event_store: Any, cache: Any, engine: Any = None) -> None:
    """Replay all events from *event_store* into *cache* (the OMS projection).

    B2: runs BEFORE broker reconciliation so the local book is as fresh as
    possible before the diff is computed. Orders and positions are rebuilt
    via :func:`tradex_execution.recovery.recover_trading_cache`.

    When *engine* is given, the recovered cash is restored into its ledger.
    Without this a restarted process folds the balance correctly and then
    reports ``cash = 0``, because the engine's ledger starts empty and is
    never seeded from the log.
    """
    from tradex_execution.recovery import recover_trading_cache

    result = recover_trading_cache(event_store, cache)
    log.info(
        "OMS event-sourced recovery complete: events_replayed=%d orders_recovered=%d",
        result.events_replayed,
        result.orders_recovered,
    )
    if engine is not None and result.cash is not None:
        # A fold is a restore, not a new opening balance: the anchor is already
        # in the log, so re-anchoring would duplicate it and double-count fills
        # on the next restart.
        engine.restore_cash(result.cash.cash, result.cash.total_fees)
        log.info(
            "Cash restored from event log: cash=%s fees=%s",
            result.cash.cash, result.cash.total_fees,
        )
    elif engine is not None:
        log.warning(
            "Event log carried no cash anchor; the engine reports cash as "
            "unknown (0) and the fail-closed cash gate will deny BUYs.",
        )


__all__ = ["boot"]
