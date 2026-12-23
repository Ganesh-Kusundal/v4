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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields as _dc_fields, replace as _dc_replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from tradex_brokers import DhanBroker, PaperBroker, UpstoxBroker
from tradex_domain import BrokerId, Mode, OrderRejectedError, SDKError
from tradex_domain.constants import (
    BOOK_MATCHING,
    DEFAULT_BPS_DIVISOR,
    MODES,
    SERVICE_NAME,
    VERSION_DEFAULT,
)
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Instrument
from tradex_strategy.core.spec_validator import validate_strategy_spec

if TYPE_CHECKING:
    from tradex_runtime.session_impl import TradingSession
if TYPE_CHECKING:
    from tradex_market_data.feed.monitor import FeedStaleMonitor
    from tradex_market_data.feed.readiness import FeedReadiness
    from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
    from tradex_market_data.feed.service import FeedService

from tradex_config.permissions import assert_runtime_secret_permissions, assert_secret_file_mode
from tradex_config.schema import FEED_INSTRUMENTS_ENV, AppConfig
from tradex_execution.engine import MemoryIdempotencyGuard
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    BrokerFillSource,
    SimulatedFillSource,
)
from tradex_execution.slippage import PercentageSlippageModel
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus
from tradex_strategy.core.scanner import DEFAULT_SCANNER_CALL_INTERVAL
from tradex_strategy.core.signal_builder import get_strategy
from tradex_strategy.extensions import all_definitions, all_scanners, all_strategies

from tradex_runtime.context import RuntimeContext
from tradex_runtime.logging_config import setup_structured_logging
from tradex_runtime.metrics import MetricsRegistry

log = logging.getLogger(__name__)


class ZeroFeeCalculator(FeeCalculator):
    """Explicit zero-cost calculator used when ``cfg.execution.fees_enabled`` is False."""

    def __init__(self) -> None:
        super().__init__()

    def calculate(self, fill: Any) -> Any:
        from tradex_domain.value_objects import Money

        return Money(amount=Decimal("0"))

    def calculate_capped(
        self, fill: Any, accrued_brokerage: Decimal
    ) -> tuple[Any, Decimal]:
        from tradex_domain.value_objects import Money

        return Money(amount=Decimal("0")), accrued_brokerage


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
    market_graph: Any = None


def _compose_live_feed(
    *,
    cfg: AppConfig,
    broker: Any,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    feed_supervisor: FeedReadiness | None,
    metrics: MetricsRegistry,
    order_watchdog: Any,
    handles_sink: Any = None,
    source_name: str | None = None,
    graph_brokers: dict[str, Any] | None = None,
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
    # The broker the data comes from: the session's, or paper's data broker.
    source = source_name or str(cfg.broker_id.value).lower()
    integrity = FeedIntegrityTracker(metrics=metrics)
    tape_recorder = open_tape_recorder(
        broker=str(cfg.broker_id) if source_name is None else source
    )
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
        metrics=metrics,
    )
    instrument_registry = getattr(broker, "registry", None)

    def _master_status(instrument: Any) -> object:
        iid = getattr(instrument, "instrument_id", None)
        meta_of = getattr(instrument_registry, "meta", None)
        if iid is None or not callable(meta_of):
            return None
        return meta_of(iid).get("master_status")

    market_graph: Any = None
    cadence_monitor = SymbolCadenceMonitor(
        instruments=lambda: list(market_feed.wanted_instruments()),
        ticks=lambda instrument: market_feed.last_tick(instrument),
        status_of=_master_status,
        metrics=metrics,
    )
    try:
        # One market-data graph per session (router, directory, history):
        # recovery reads through it here, and the API reuses the same objects
        # via ``session.market_graph``. It wraps the SAME broker adapter boot
        # already built - BrokerRuntime is a no-boot wrapper (T4).
        from tradex_market_data.graph import build_market_graph

        market_graph = build_market_graph(graph_brokers or {source: broker})
        history_provider: Any = HistoryServiceHistoryProvider(market_graph.history)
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
    # no bus-Candle consumer to deliver to. In that shape a paper session
    # recovers without reading history (`_wire_bar_aggregation` sets the
    # tape), while a live one still gates READY on hole/tail continuity and
    # discards the bars loudly in `FeedRecoveryCoordinator.recover`.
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
        master_scheduler = InstrumentRefreshScheduler(source, refresh_hook)
    return _LiveFeedBundle(
        market_feed=market_feed,
        master_scheduler=master_scheduler,
        feed_monitor=feed_monitor,
        feed_recovery=feed_recovery,
        tape_recorder=tape_recorder,
        market_graph=market_graph,
    )


def _compose_fill_source(
    cfg: AppConfig,
    broker: Any,
    slippage_model: Any,
    clock: Any,
) -> Any:
    """Mode composer: pick the FillSource for the configured run mode.

    Paper uses the backtest fill model (wave-3 ruling): ``SimulatedFillSource``
    here, with the one ``ProtectiveExitModel`` the pipeline constructs next
    to it — paper protective exits are simulated, not venue brackets.
    ``PaperFillSource`` remains as the broker-sim position source for its
    existing callers/tests; the book-matching path stays an explicit opt-in.
    """
    if cfg.mode == Mode.PAPER:
        if cfg.execution.fill_path == BOOK_MATCHING:
            from tradex_runtime.paper_book_fill_source import PaperBookFillSource

            book_clock = clock if (clock is None or callable(clock)) else clock.now
            return PaperBookFillSource(
                spread_bps=cfg.execution.book_spread_bps,
                clock=book_clock,
            )
        return SimulatedFillSource(slippage_model=slippage_model, clock=clock)
    if cfg.mode == Mode.BACKTEST:
        return SimulatedFillSource(slippage_model=slippage_model, clock=clock)
    if cfg.mode == Mode.LIVE:
        return BrokerFillSource(broker)
    if cfg.mode == Mode.REPLAY:
        return SimulatedFillSource(slippage_model=slippage_model, clock=clock)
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
    configured. An injected validation-report store takes precedence; otherwise
    analytics reconstructs its stored reports and recomputes their verdicts.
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
        from tradex_analytics.validation_report import rehydrate_report
        from tradex_execution.validation_report_store import ValidationReportStore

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

    A session that names rule sets trades only those: the examples are off, and
    the instances come from ``load_rule_set_strategies`` instead (the gate reads
    the account's position per symbol, so a second strategy on a symbol would
    corrupt it).
    """
    if cfg.execution.rule_sets:
        from tradex_runtime.rule_set_loader import RuleSetRefusal  # the CLI prints these

        if cfg.mode == Mode.LIVE:
            if cfg.execution.auto_register_examples:
                raise RuleSetRefusal(
                    "auto_register_examples is not allowed in live mode; name the "
                    "rule sets to trade with TRADEX_RULE_SETS"
                )
            if cfg.execution.strategy_ids:
                raise RuleSetRefusal(
                    "name rule sets or strategies, not both: unset TRADEX_RULE_SETS "
                    "or TRADEX_STRATEGY_IDS"
                )
        return (), ()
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
    data_brokers: Mapping[str, Any] | None = None,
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
    data_brokers : Mapping[str, Any] | None
        Paper only: read-only brokers by name ("dhan", "upstox") that market
        data comes from while ``broker`` stays the simulated order venue. The
        caller builds them with order operations disabled; boot connects them
        (one that fails to connect is dropped while another remains) and the
        session closes them. Data calls go through the market graph's router,
        which prefers a broker per capability and fails over to the next
        healthy one. The live feed runs on one of them and has its own
        readiness, so a stale or closed market never blocks a paper order.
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
        with ``tradex_analytics.validation_report.rehydrate_report`` to
        recompute verdicts from stored metrics. ``None`` with no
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
    if data_brokers and (data_only or cfg.mode != Mode.PAPER):
        raise ValueError(
            "data_brokers is for paper mode only: a live session's order broker "
            "is already its data source"
        )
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

    # One clock object for the whole composition (W3A T1/T4): the pipeline,
    # the fill source and the risk gate all read the same instance.
    from tradex_application.pipeline import CallableClock
    from tradex_domain.clocks import LiveClock

    session_clock: Any = (
        CallableClock(paper_clock) if paper_clock is not None else LiveClock()
    )

    # 4. Create fill source based on mode. Mode composer owns the branch;
    # everything downstream (risk, ledger, fees) is identical across paths.
    fill_source: Any = _compose_fill_source(
        cfg, broker, slippage_model, session_clock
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
                cold_start_feed=cold_start_feed, data_brokers=data_brokers,
                validation_report_store=durability.validation_report_store,
                baseline_store=durability.baseline_store,
                reconciliation_monitor=reconciliation_monitor,
                reconciliation_monitor_factory=reconciliation_monitor_factory,
                _session_sink=session_sink,
                _handles_sink=boot_handles,
                clock=session_clock,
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
            cold_start_feed=cold_start_feed, data_brokers=data_brokers,
            validation_report_store=durability.validation_report_store,
            baseline_store=durability.baseline_store,
            reconciliation_monitor=reconciliation_monitor,
            reconciliation_monitor_factory=reconciliation_monitor_factory,
            _session_sink=session_sink,
            _handles_sink=boot_handles,
            clock=session_clock,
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


def _select_strategy_instances(
    cfg: AppConfig,
    *,
    feed_instruments: Sequence[Instrument] | None,
    wire_strategies: bool,
) -> list[Any]:
    """Choose and build the strategy instances this boot registers.

    Root-side selection only (W3A T15): discovery is not consent, the
    definition-replaced module instance is suppressed, per-binding
    instances are built over the named tape, and every discovered spec is
    validated fail-closed. Registration into the strategy engine happens
    inside ``build_pipeline``; the lifecycle registry is built by the root
    from this same list (see ``_boot_tail``).
    """
    if not wire_strategies:
        return []

    strategies, selected_definitions = _select_strategies(
        cfg, all_strategies, all_definitions
    )
    universe = tuple(
        cfg.feed_instruments if feed_instruments is None else feed_instruments
    )
    per_binding_active = bool(selected_definitions and universe)
    suppressed_strategy_ids: set[str] = set()
    if per_binding_active:
        for definition in selected_definitions:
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

    instances: list[Any] = []
    if cfg.execution.rule_sets:
        from tradex_runtime.rule_set_loader import load_rule_set_strategies

        instances.extend(
            load_rule_set_strategies(
                cfg.execution.rule_sets,
                feed_instruments=universe,
                session_risk_fraction=cfg.risk.risk_fraction,
                live=cfg.mode == Mode.LIVE,
            )
        )
    for strategy in strategies:
        if strategy.strategy_id in suppressed_strategy_ids:
            log.info(
                "suppressing module instance %s: a definition binds it "
                "per instrument",
                strategy.strategy_id,
            )
            continue
        instances.append(strategy)

    if per_binding_active:
        from tradex_strategy.core.definitions import instantiate_definitions

        for definition in selected_definitions:
            for instrument in universe:
                bound_id = f"{definition.spec.id}:{instrument.symbol}"
                (instance,) = instantiate_definitions(
                    [definition], [instrument], strategy_id=bound_id
                )
                instances.append(instance)

    # Phase 3: validate every discovered strategy's declared spec at boot.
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
    for definition in all_definitions:
        problems = validate_strategy_spec(definition.spec)
        if problems:
            raise ValueError(
                f"strategy {definition.spec.id!r} declared requirements the "
                f"platform cannot meet: {'; '.join(problems)}"
            )

    return instances


def _scanner_market(
    cfg: AppConfig,
    *,
    broker: Any,
    metrics: Any,
    wire_strategies: bool,
    clock: Any = None,
) -> tuple[Any, float, Any] | None:
    """Choose the scan stage's data source (step 7c of ``_boot_tail``).

    Returns ``(market, call_interval, as_of)`` for the pipeline to build
    its ``ScannerEngine`` with, or ``None`` when strategies are unwired.
    Backtest/replay scan the local parquet datalake; paper/live scan
    through the broker at the venue's quota (AC-13/AC-15).
    """
    if not wire_strategies:
        return None
    if cfg.mode in (Mode.BACKTEST, Mode.REPLAY):
        from tradex_market_data.market_provider import ParquetMarketProvider
        from tradex_market_data.window_loader import MarketWindowLoader

        market: Any = MarketWindowLoader(
            provider=ParquetMarketProvider(metrics=metrics)
        )
        return market, 0.0, None
    scanner_as_of = clock.now if clock is not None else None
    return broker, DEFAULT_SCANNER_CALL_INTERVAL, scanner_as_of


def _wire_live_order_stream(
    *,
    broker: Any,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    cfg: AppConfig,
    clock: Any,
    engine: Any,
    feed_readiness: Any,
    metrics: MetricsRegistry,
) -> tuple[Any, Any, Any]:
    """Boot step lifted out of ``_boot_tail``; same statements, same order."""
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
            feed_readiness, probe=getattr(broker, "verify_connection", None)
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
                    clock=clock,
                )
            except Exception as exc:
                raise RuntimeError("live fill bridge unavailable at boot") from exc
        else:
            # Live mode with no order-stream backend: broker fills can never
            # reach the OMS. Fail closed rather than run a diverging book.
            raise ValueError("live mode requires order-stream backend")
    return fill_bridge, order_watchdog, stream_backend


def _start_feed_supervision(
    *,
    _handles_sink: Any,
    broker: Any,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    cfg: AppConfig,
    data: dict[str, Any],
    feed_broker: Any,
    feed_name: Any,
    feed_readiness: Any,
    metrics: MetricsRegistry,
    order_watchdog: Any,
) -> tuple[FeedStaleMonitor | None, FeedRecoveryCoordinator | None, Any, Any, Any, Any]:
    """Boot step lifted out of ``_boot_tail``; same statements, same order."""
    from tradex_market_data.feed.readiness import FeedReadiness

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
    market_graph: Any = None
    if cfg.mode in (Mode.PAPER, Mode.LIVE):
        live = _compose_live_feed(
            cfg=cfg,
            # With a data broker the feed, graph and master refresh read from
            # it, and its feed gets its OWN readiness: the engine's order gate
            # keeps the paper verdict and never sees a stale data feed.
            broker=broker if feed_broker is None else feed_broker,
            source_name=feed_name,
            graph_brokers=data or None,
            bus=bus,
            feed_supervisor=feed_readiness if feed_broker is None else FeedReadiness(),
            metrics=metrics,
            order_watchdog=order_watchdog,
            handles_sink=_handles_sink,
        )
        market_feed = live.market_feed
        if len(data) > 1:
            # A dead stream moves to the next connected data broker.
            market_feed.set_brokers(data)
        master_scheduler = live.master_scheduler
        feed_monitor = live.feed_monitor
        feed_recovery = live.feed_recovery
        market_graph = live.market_graph
        # Tape handle registered at creation inside _compose_live_feed
        # (fix round 1) — not here, where a compose failure would never
        # reach. _safe_teardown dedups by identity, and the session's
        # after-stop tape hook plus the handles loop both close the
        # idempotent TapeRecorder on the session-built failure paths.
        tape_recorder = live.tape_recorder
    return feed_monitor, feed_recovery, market_feed, market_graph, master_scheduler, tape_recorder


def _wire_bar_aggregation(
    *,
    bus: ReactiveBus | ThreadSafeReactiveBus,
    cfg: AppConfig,
    feed_instruments: Sequence[Instrument] | None,
    feed_recovery: FeedRecoveryCoordinator | None,
    market_feed: Any,
    metrics: MetricsRegistry,
    pipeline: Any = None,
    strategy_engine: Any,
    tape: Any,
) -> Any:
    """Boot step lifted out of ``_boot_tail``; same statements, same order."""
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
    tape = cfg.feed_instruments if feed_instruments is None else feed_instruments
    if feed_recovery is not None:
        # Recovery reads history for the traded tape, not for every symbol a
        # screen subscribed. A live session proves its tape even with no
        # strategy, because orders can still be placed on it by hand.
        if cfg.mode == Mode.LIVE:
            feed_recovery.set_tape(tape or None)
        else:
            feed_recovery.set_tape(tape if strategy_engine is not None else ())
    if strategy_engine is not None:
        from tradex_runtime.bar_aggregator import wire_bar_aggregation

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
                on_candle=pipeline.push_candle if pipeline is not None else None,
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
    return bar_aggregator


def _finish_boot(
    *,
    _session_sink: Any,
    cfg: AppConfig,
    cold_start_feed: bool,
    day_machine: Any,
    feed_broker: Any,
    feed_instruments: Sequence[Instrument] | None,
    feed_readiness: Any,
    market_feed: Any,
    master_scheduler: Any,
    reconcile_tripped: Any,
    session: Any,
    session_close: Any,
    strategy_registry: Any,
) -> None:
    """Boot step lifted out of ``_boot_tail``; same statements, same order."""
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
                         no_stream=cfg.broker_id == BrokerId.PAPER and feed_broker is None)
            if feed_broker is not None:
                # The order gate's own readiness: nothing to prove on a
                # simulated venue, same vacuous verdict as paper without data.
                _vacuous_ready(feed_readiness)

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
            # W3C T2: the machine-owned monitors (master refresh, session
            # close, reconciliation) were started by ``session.start()`` via
            # ``begin_day()``. The bare starts remain only for compositions
            # with no day machine (no durable journal).
            if day_machine is None and master_scheduler is not None:
                master_scheduler.start()
            if day_machine is None and session_close is not None:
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


def _wire_strategies(
    *,
    cfg: AppConfig,
    engine: Any,
    instances: Any,
    strategy_engine: Any,
    wire_strategies: bool,
) -> Any:
    """Boot step lifted out of ``_boot_tail``; same statements, same order."""
    # Lifecycle registry over the same instances the pipeline registered.
    strategy_registry: Any = None
    if wire_strategies:
        from tradex_strategy.artifacts import StrategyArtifact
        from tradex_strategy.registry import StrategyRegistry
        from tradex_strategy.runtime import StrategyRuntime

        strategy_registry = StrategyRegistry()
        for strategy in instances:
            sid = strategy.strategy_id
            artifact = StrategyArtifact(
                strategy_id=sid,
                version=str(getattr(strategy, "version", VERSION_DEFAULT)),
            )

            def _stop_one(sid: str = sid) -> None:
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
        if cfg.mode == Mode.LIVE and len(strategy_engine.strategies) == 0:
            raise ValueError(
                "live mode has no strategies registered; "
                "set TRADEX_STRATEGY_IDS to name the strategies to trade"
            )
    return strategy_registry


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
    data_brokers: Mapping[str, Any] | None = None,
    validation_report_store: Any = None,
    reconciliation_monitor: Any = None,
    reconciliation_monitor_factory: Any = None,
    _session_sink: Any = None,
    _handles_sink: Any = None,
    clock: Any = None,
) -> TradingSession:
    """Steps 5→end of :func:`boot`, extracted so the live path can be
    rollback-wrapped. The body is the original ``boot()`` logic unchanged.
    """
    # Function-local: keeps this module importable on its own and defers the
    # session module until boot actually runs (it is same-package, so this is
    # not a cross-package layering edge).
    from tradex_application.pipeline import AlwaysReady
    from tradex_market_data.feed.readiness import FeedReadiness

    from tradex_runtime.reconciliation_monitor import build_reconciliation_monitor
    from tradex_runtime.session_impl import TradingSession

    def _register_handle(handle: Any) -> None:
        # Task 20 item 3: register at creation so a failure before the
        # session reaches the sink still gets the handle closed by
        # boot's _safe_teardown rollback.
        if _handles_sink is not None and handle is not None:
            _handles_sink.append(handle)

    # The one pipeline (W3A T15): the root builds adapters and plain values,
    # build_pipeline constructs bus/risk/engine/strategy/scanner/MTM.
    # Journal recovery and startup reconciliation stay here, after the
    # pipeline exists and before the session can enter an order (R8 gates).
    if clock is None:
        from tradex_domain.clocks import LiveClock

        clock = LiveClock()
    feed_readiness: Any = (
        FeedReadiness()
        if cfg.mode in (Mode.PAPER, Mode.LIVE)
        else AlwaysReady()
    )
    from tradex_config.schema import MissingRiskLimitError

    try:
        risk_limits = cfg.risk.to_limits()
    except MissingRiskLimitError:
        # Offline modes (backtest/replay) boot without declared limits by
        # design (require_limits is online-only); the pipeline still takes a
        # mandatory RiskLimits value, so the root supplies the explicit
        # unbounded opt-out rather than a silent default.
        from tradex_domain.risk_budget import UNBOUNDED, RiskLimits

        risk_limits = RiskLimits(
            max_order_value=UNBOUNDED,
            max_position_value=UNBOUNDED,
            max_orders_per_minute=-1,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
        )
    if cfg.mode in (Mode.PAPER, Mode.LIVE):
        # Fresh marks are boot-owned for every online mode (spec 0002): paper
        # trades the same live feed live does, so it fails closed on the same
        # unverified-snapshot exposure. Offline modes (backtest/replay) keep
        # the config value — they have no quote stream to be fresh against.
        risk_limits = _dc_replace(
            risk_limits,
            require_fresh_marks=True,
        )
    live_fail_closed = cfg.mode == Mode.LIVE
    _ = live_fail_closed  # require_risk is a Guards field now (always on)
    durable_mode = cfg.mode in (Mode.PAPER, Mode.LIVE) and event_store is not None
    _fill_dedup = None
    if event_store is not None:
        from tradex_execution.idempotency import DurableFillDedup

        _fill_dedup = DurableFillDedup(
            cast(Any, event_store),
            on_evict=lambda: metrics.counter("bus.applied_fills.evicted").inc(),
        )
    else:
        from tradex_application.pipeline import MemoryBaselineStore
        from tradex_execution.idempotency import FillDedup

        _fill_dedup = FillDedup(
            on_evict=lambda: metrics.counter("bus.applied_fills.evicted").inc(),
        )
        if baseline_store is None:
            baseline_store = MemoryBaselineStore()
    if baseline_store is None:
        from tradex_application.pipeline import MemoryBaselineStore

        baseline_store = MemoryBaselineStore()

    cash_provider = cfg.risk.cash_provider or (lambda: _broker_available_cash(broker))
    tape = tuple(
        cfg.feed_instruments if feed_instruments is None else feed_instruments
    )
    instances = _select_strategy_instances(
        cfg, feed_instruments=feed_instruments, wire_strategies=wire_strategies,
    )
    scanner_parts = _scanner_market(
        cfg, broker=broker, metrics=metrics,
        wire_strategies=wire_strategies, clock=clock,
    )
    from tradex_application.pipeline import (
        ExecutionKnobs,
        Guards,
        ListEventSource,
        build_pipeline,
    )
    from tradex_domain.plan import PlanSpec
    from tradex_domain.strategy import StrategySpec

    plan = PlanSpec(
        universe=tuple(str(i.instrument_id) for i in tape),
        screen=None,
        scan=None,
        strategy=StrategySpec(
            id=str(getattr(instances[0], "strategy_id", "session")) if instances else "session"
        ),
        risk=risk_limits,
        sizing=(
            {"risk_fraction": str(cfg.risk.risk_fraction)}
            if cfg.risk.risk_fraction is not None
            else {}
        ),
        fill_model="broker" if cfg.mode == Mode.LIVE else "simulated",
    )
    extra_execution_knobs = {
        f.name: val
        for f in _dc_fields(ExecutionKnobs)
        if f.name not in ("fill_reference", "pending_max_age_bars")
        and (val := getattr(cfg.execution, f.name, None)) is not None
    }
    pipeline = build_pipeline(
        plan=plan,
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=clock,
        fill_source=fill_source,
        journal=event_store,
        limits=risk_limits,
        guards=Guards(
            idempotency_guard=guard,
            fill_dedup=_fill_dedup,
            risk_baseline_store=baseline_store,
            feed_readiness=feed_readiness,
            require_durable_events=durable_mode,
            fail_closed_cash=cfg.mode in (Mode.PAPER, Mode.LIVE),
            require_feed=cfg.mode in (Mode.PAPER, Mode.LIVE),
            require_risk=True,
        ),
        on_handler_error="count_and_continue",
        opening_cash=None,
        cash_source=cash_provider,
        fees=fee_calculator or ZeroFeeCalculator(),
        metrics=metrics,
        bus_threading="serialized" if isinstance(bus, ThreadSafeReactiveBus) else "plain",
        corporate_actions=None,
        execution=ExecutionKnobs(
            fill_reference=cfg.execution.fill_reference,
            pending_max_age_bars=cfg.execution.pending_max_age_bars,
            **extra_execution_knobs,
        ),
        bus=bus,
        strategies=instances,
        live_orders_enabled=(cfg.live_orders_enabled or cfg.mode != Mode.LIVE),
        allow_short=cfg.risk.allow_short,
        budgets=cfg.risk.budgets,
        # Boot-owned fail-closed gate (spec 0002): an unpriced order must not
        # skip the notional cap in paper or live, whatever config says.
        reject_unknown_market_value=(
            cfg.risk.reject_unknown_market_value or cfg.mode in (Mode.PAPER, Mode.LIVE)
        ),
        scanner_market=scanner_parts[0] if scanner_parts else None,
        scanner_call_interval=scanner_parts[1] if scanner_parts else 0.0,
        scanner_as_of=scanner_parts[2] if scanner_parts else None,
        anchor_opening_cash=False,
        record_backtest_state=cfg.mode not in (Mode.PAPER, Mode.LIVE),
    )
    engine = pipeline.engine
    mark_to_market = pipeline.mark_to_market
    strategy_engine = pipeline.strategy_engine
    scanner_engine = pipeline.scanner_engine
    _register_handle(engine)

    # W3C T2/T3: the trading-day machine. Boot still runs the OPEN
    # preconditions itself (startup reconciliation below, OMS recovery in
    # the pipeline) — the machine records that result: a tripped reconcile
    # appends to ``_day_open_blockers`` and the OPEN precondition then holds
    # the day in PRE_OPEN (R13: exits/cancels stay legal there). The machine
    # owns the three monitors registered below; ``session.start()`` opens
    # the day through it. No durable journal, no machine — the legacy bare
    # starts further down remain for in-memory compositions.
    _day_open_blockers: list[str] = []
    day_machine: Any = None
    if event_store is not None:
        from zoneinfo import ZoneInfo

        from tradex_application.pipeline import CallableClock
        from tradex_domain.enums import DayState as _DayState

        from tradex_runtime.day import TradingDayMachine

        _machine_clock = clock if hasattr(clock, "now") else CallableClock(clock)
        _now = _machine_clock.now()
        _session_date = (
            _now.astimezone(ZoneInfo("Asia/Kolkata")).date()
            if _now.tzinfo is not None
            else _now.date()
        )
        day_machine = TradingDayMachine(
            _session_date,
            _machine_clock,
            event_store,
            preconditions={
                _DayState.OPEN: [
                    lambda: _day_open_blockers[0] if _day_open_blockers else None
                ]
            },
        )

    def _register_day_task(name: str, task: Any) -> None:
        if day_machine is not None and task is not None:
            day_machine.register_task(name, task)

    strategy_registry = _wire_strategies(
        cfg=cfg,
        engine=engine,
        instances=instances,
        strategy_engine=strategy_engine,
        wire_strategies=wire_strategies,
    )

    # W1A T2/R5: never clear a journal-rebuilt trip via the config default.
    if cfg.kill_switch_default and not engine.kill_switch:
        engine.trip("kill_switch_default")

    # 6b. OMS recovery (R8 gate): replay the durable log into the cache
    # before broker reconciliation and before the session can enter.
    if event_store is not None:
        _recover_oms_from_events(event_store, engine.cache, engine)
        if pipeline.protection is not None:
            pipeline.protection.recover_from_events(event_store.replay("*"))


    # 7. Connect broker (loads instruments/registry for live brokers)
    broker.connect()
    data: dict[str, Any] = {}
    for _name, _data_broker in (data_brokers or {}).items():
        # Registered first so a failed connect is still closed by the rollback.
        _register_handle(_data_broker)
        try:
            _data_broker.connect()
        # One dead venue must not stop the others.
        except (SDKError, OSError, ValueError, RuntimeError):
            log.warning("data broker %s failed to connect; continuing without it",
                        _name, exc_info=True)
            continue
        data[_name.lower()] = _data_broker
    if data_brokers and not data:
        raise RuntimeError("no data broker could connect")
    # The live feed streams from one broker: the configured live primary when
    # it connected, else the first that did.
    feed_name = feed_broker = None
    if data:
        from tradex_market_data.config import GatewayConfig

        _live = GatewayConfig.from_env().primary_live
        feed_name = _live if _live in data else next(iter(data))
        feed_broker = data[feed_name]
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
        opening_cash = cash_provider()
        if opening_cash is not None and engine.cash_anchor_missing:
            if engine.cache.all_orders():
                log.error(
                    "Event log holds fills but no opening balance; refusing to "
                    "anchor from broker funds. Cash remains unknown and BUYs are "
                    "denied until an operator records a CashAccountInitialized."
                )
            else:
                engine.restore_cash(opening_cash, re_anchor=True)

    fill_bridge, order_watchdog, stream_backend = _wire_live_order_stream(
        broker=broker,
        bus=bus,
        cfg=cfg,
        clock=clock,
        engine=engine,
        feed_readiness=feed_readiness,
        metrics=metrics,
    )
    if fill_bridge is not None:
        fill_bridge.hydrate_from_orders(engine.cache.all_orders())

    # scanner_engine was built by build_pipeline above (scan stage).

    (
        feed_monitor,
        feed_recovery,
        market_feed,
        market_graph,
        master_scheduler,
        tape_recorder,
    ) = _start_feed_supervision(
        _handles_sink=_handles_sink,
        broker=broker,
        bus=bus,
        cfg=cfg,
        data=data,
        feed_broker=feed_broker,
        feed_name=feed_name,
        feed_readiness=feed_readiness,
        metrics=metrics,
        order_watchdog=order_watchdog,
    )

    # W3C T2: resolve the monitor before the session so it can be registered
    # as a machine task (first registered, so it starts first with the day).
    # A simulated fill never reaches the broker object, so that broker holds
    # no positions and every poll refused the read as partial ("the venue is
    # missing what the book holds") - two warnings every 30s, forever. With no
    # venue, the engine's own book is the only record there is to read.
    _venue = (
        broker
        if getattr(fill_source, "reaches_venue", True)
        else SimpleNamespace(get_positions=engine.cache.all_positions)
    )
    # An injected factory still gets the real broker: it chose its own seams.
    _recon_monitor = reconciliation_monitor or (
        reconciliation_monitor_factory(broker, engine.cache, engine, metrics)
        if reconciliation_monitor_factory is not None
        else build_reconciliation_monitor(_venue, engine.cache, engine, metrics)
    )
    _register_day_task("reconciliation_monitor", _recon_monitor)
    _register_day_task("master_scheduler", master_scheduler)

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
        market_graph=market_graph,
        # Data calls go through the router (preferred broker per capability,
        # failover to the next healthy one); without a graph, the feed broker.
        data_broker=_data_front(market_graph, feed_broker),
        feed_supervisor=feed_readiness,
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
        reconciliation_monitor=_recon_monitor,
        day_machine=day_machine,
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
        pipeline=pipeline,
    # AC-10 / lane 2f: bind the documented "one config flip stops all
    # order flow" control. ``AppConfig.live_orders_enabled`` is read by
    # ``from_dict`` and was read by nothing else, so the gate that
    # ``_make_order_gate()`` builds was dead. With the flag wired to the
    # session and its RiskManager master gate, flipping it refuses every
    # submit. As with the RiskManager gate, this closes order flow that
    # leaves the machine, so it is bound in live only; paper keeps it open.
    live_orders_enabled=(cfg.live_orders_enabled or cfg.mode != Mode.LIVE),
    )

    for _data_broker in data.values():
        session.add_stop_hook(_data_broker.close, phase="after")

    if _session_sink is not None:
        try:
            _session_sink.append(session)
        except Exception:  # pragma: no cover - defensive
            pass

    bar_aggregator = _wire_bar_aggregation(
        bus=bus,
        cfg=cfg,
        feed_instruments=feed_instruments,
        feed_recovery=feed_recovery,
        market_feed=market_feed,
        metrics=metrics,
        pipeline=pipeline,
        strategy_engine=strategy_engine,
        tape=tape,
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
        _register_day_task("session_close", session_close)

    # AC-10 / lane 2f: prove at boot that the order gate actually fires, so
    # "one config flip stops all order flow" is a fact and not a runbook claim.
    # The session builds the gate from the flag it was constructed with; boot
    # only exercises it. Flipping the flag false is a legitimate "stop trading
    # but keep the process" state, so the boot is not refused — the gate is
    # simply already closed, which is exactly what the operator asked for.
    gate_open = cfg.live_orders_enabled or cfg.mode != Mode.LIVE
    if gate_open:
        try:
            session.assert_order_gate_open()  # open gate: must not raise
        except OrderRejectedError:
            # W3A: the gate reads engine.orders_allowed(), which folds the
            # journal-rebuilt kill switch (W1A). A persisted trip is a
            # legitimate "up but refusing" state, not a boot failure —
            # same treatment as the closed-flag branch below.
            log.warning(
                "order gate closed by engine state (journal trip/arming); "
                "session boots READY but every submit is refused until reset"
            )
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
            _day_open_blockers.append("startup reconciliation failed")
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
    if session_close is not None and day_machine is None:
        # Machine-owned: stopped by ``stop_day()`` in ``session.stop()``.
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

    _finish_boot(
        _session_sink=_session_sink,
        cfg=cfg,
        cold_start_feed=cold_start_feed,
        day_machine=day_machine,
        feed_broker=feed_broker,
        feed_instruments=feed_instruments,
        feed_readiness=feed_readiness,
        market_feed=market_feed,
        master_scheduler=master_scheduler,
        reconcile_tripped=reconcile_tripped,
        session=session,
        session_close=session_close,
        strategy_registry=strategy_registry,
    )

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


def _data_front(market_graph: Any, feed_broker: Any) -> Any:
    """What ``session.data_broker`` is: the router front, or the bare feed
    broker when the graph could not be built; ``None`` without a data broker."""
    if feed_broker is None or market_graph is None:
        return feed_broker
    from tradex_market_data.graph import FailoverBroker

    return FailoverBroker(market_graph.router, feed_broker)


def _vacuous_ready(supervisor: Any) -> None:
    """Take *supervisor* to READY with nothing to prove (no tape, no socket)."""
    supervisor.connected()
    epoch = supervisor.recovery_started()
    supervisor.recovery_succeeded(last_event_at=None, recovered_through=None, epoch=epoch)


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
        _vacuous_ready(market_feed.supervisor)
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
