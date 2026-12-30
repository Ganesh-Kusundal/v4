"""Reactive execution engine — the v4 order spine.

Wires the reactive pipeline: idempotency → risk → fill → OMS, all as
RxPY operators on the ReactiveBus.  This is the core of v4 — the
reactive execution pipeline.
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from tradex_domain.enums import (
    DayState,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from tradex_domain.errors import OrderRejectedError
from tradex_domain.events import (
    BrokerOrderAcknowledged,
    BrokerOrderRequested,
    CancelRequested,
    DomainEvent,
    ErrorOccurred,
    KillSwitchReset,
    KillSwitchTripped,
    LiveOrdersArmed,
    LiveOrdersDisarmed,
    OrderCancelled,
    OrderFilled,
    OrderModified,
    OrderPlaced,
    OrderRejected,
    ReconciliationResult,
    RiskDecision,
    UnknownSubmission,
)
from tradex_domain.execution import (
    BracketOrderRequest,
    Fill,
    Order,
    OrderReceipt,
    OrderRequest,
    Position,
)
from tradex_domain.order_factory import create_order
from tradex_domain.value_objects import CorrelationId, Money, OrderId, Price, Quantity
from tradex_observability.tracing import (
    reset_correlation_id,
    set_correlation_id,
    trace_id_of,
)
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

from tradex_execution.cash_ledger import CashLedger, CashSnapshot
from tradex_execution.cash_manager import CashManager
from tradex_execution.fee_processor import FeeProcessor
from tradex_execution.fees import (
    FeeCalculator,
    UnsupportedProductTypeError,
    require_fee_schedule,
)
from tradex_execution.fill_sources import FillSource
from tradex_execution.idempotency import (
    DurableFillDedup,
    FillDedup,
    FillDedupStore,
    IdempotencyDuplicate,  # noqa: F401 — re-exported for callers of engine
    IdempotencyGuard,
    IdempotencyInflight,
    IdempotencyKeyReuseMismatch,  # noqa: F401 — re-exported
    MemoryIdempotencyGuard,  # noqa: F401 — re-exported for runtime/startup
)
from tradex_execution.kill_switch import TERMINAL_STATUSES, KillSwitch
from tradex_execution.order_manager import OrderManager
from tradex_execution.position_accountant import PositionAccountant
from tradex_execution.reconciliation import (
    AdoptionOutcome,
    DriftItem,
    DriftSeverity,
    ReconciliationEngine,
)
from tradex_execution.reconciliation import (
    adopt_venue_positions as _adopt_venue_positions_impl,
)
from tradex_execution.risk import (
    RiskCheckResult,  # noqa: F401 — re-exported for callers of engine
    RiskManager,
)
from tradex_execution.sqlite_event_store import (  # noqa: F401 — re-exported
    JournalUnavailable,
)
from tradex_execution.trading_cache import TradingCache

if TYPE_CHECKING:
    from tradex_observability.metrics import MetricsRegistry

    from tradex_execution.recovery import EventStore


@runtime_checkable
class FeedReady(Protocol):
    """Minimal feed gate used by the engine — avoids importing runtime."""

    @property
    def ready(self) -> bool: ...


#: ``Callable[[], DayState]``: the day-state probe the intake gate asks
#: (W3C T4/R13). A callable, not the machine, so execution never imports
#: runtime; the composition root binds ``machine.state``.
DayStateProbe = Any


log = logging.getLogger(__name__)

#: Settled orders cannot be modified. Shares the kill switch's definition so
#: the two cannot disagree about what "done" means; UNKNOWN is excluded because
#: the venue may still hold it, so it is still ours to act on.
_TERMINAL_STATUSES = TERMINAL_STATUSES


def _is_bracket_order(order: Order) -> bool:
    """True when *order* is a bracket (super) order in the OMS.

    Bracket submissions carry protective legs (``stop_loss_price`` +
    ``target_price``), and the fill sources persist those legs onto the
    created ``Order`` — the legs are the OMS-side marker that later
    lifecycle mutations must use the venue's super-order endpoints.
    """
    return order.stop_loss_price is not None and order.target_price is not None


def _canonical_decimal(value: Decimal | None) -> str:
    """Return one stable textual representation for a Decimal value."""
    if value is None:
        return ""
    normalized = value.normalize()
    return "0" if normalized == 0 else format(normalized, "f")


def _request_fingerprint(
    request: OrderRequest,
    *,
    operation: str = "submit",
    target: str | None = None,
) -> str:
    """Canonical, operation-scoped fingerprint for an order mutation.

    The idempotency key identifies a *mutation*, not merely a correlation
    string.  Binding the operation and target prevents a submit key from
    being replayed as a modify/cancel key, while canonical Decimal rendering
    makes economically equivalent values (``10``, ``10.0``) hash alike.
    """
    instrument_id = getattr(request.instrument, "instrument_id", request.instrument)
    reference = request.reference_timestamp
    return "|".join([
        operation,
        target or "",
        str(instrument_id),
        request.side.value,
        request.order_type.value,
        _canonical_decimal(request.quantity.value),
        _canonical_decimal(request.price.value if request.price is not None else None),
        _canonical_decimal(
            request.trigger_price.value if request.trigger_price is not None else None
        ),
        getattr(request.time_in_force, "value", request.time_in_force),
        getattr(request.product_type, "value", request.product_type),
        str(request.disclosed_quantity),
        str(request.market_protection),
        request.tag or "",
        reference.isoformat() if reference is not None else "",
        _canonical_decimal(
            request.stop_loss_price.value
            if request.stop_loss_price is not None else None
        ),
        _canonical_decimal(
            request.target_price.value
            if request.target_price is not None else None
        ),
        _canonical_decimal(
            request.trailing_jump.value
            if request.trailing_jump is not None else None
        ),
    ])


def _cancel_fingerprint(order_id: OrderId) -> str:
    """Canonical fingerprint for a cancel mutation."""
    return f"cancel|{order_id.value}"

class FillCashRefused(ValueError):
    """A fill was refused because the ledger cannot pay for it."""


@dataclass(frozen=True, slots=True)
class OrderGate:
    """Verdict of :meth:`ExecutionEngine.orders_allowed` (W1A T4/R5).

    One fail-closed engine gate folding kill-switch, live-arming and the
    journal requirement. Distinct from ``Session.order_gate`` (a raising
    callable owned by the session layer, W3A) — this is the engine-side
    value routes (W1E) read.
    """

    allowed: bool
    reason: str | None = None


class ExecutionEngine:
    """Single order spine as reactive pipeline.

    idempotency → risk → fill → OMS, all as Observable operators.

    **One entry point (AC-22).** ``submit(request)`` is the ONLY way an order
    reaches the venue. This used to be two doors: the imperative ``submit()``
    and a CQRS door where a strategy published ``PlaceOrderCommand`` on the
    public bus and the engine picked it up with a subscription. The CQRS door
    is gone, and with it the ability to reach the venue by publishing on a bus
    anyone holds a reference to. A strategy still turns a ``Signal`` into a
    fully-formed ``OrderRequest`` — it just hands that request to the engine
    rather than to the bus, so the sizing and protective-pair gates in
    ``ReactiveStrategyEngine`` run on the way in (AC-22 closed the *engine's*
    door, not the strategy's two gates: the old bus door converged on this
    same pipeline, so engine risk/kill-switch/feed/idempotency always ran;
    what a raw bus publisher could skip was ``PositionSizer`` and
    ``protective_request``).

    The engine still *subscribes* to the bus for the inbound fill bridge
    (``OrderFilled``) and for the lifecycle events it mirrors to durable
    storage. Those are reads of the venue's truth, not doors to it: a
    published ``OrderFilled`` is applied idempotently to the book and never
    dispatches anything. The bus is an observation surface, not a command
    surface.
    """

    def __init__(
        self,
        bus: ReactiveBus | ThreadSafeReactiveBus,
        fill_source: FillSource,
        risk_manager: RiskManager | None = None,
        idempotency_guard: IdempotencyGuard | None = None,
        cache: TradingCache | None = None,
        metrics: MetricsRegistry | None = None,
        fee_calculator: FeeCalculator | None = None,
        cash: Decimal | None = None,
        allow_negative_cash: bool = False,
        applied_fills_max: int = 50_000,
        feed_supervisor: FeedReady | None = None,
        event_store: EventStore | None = None,
        require_risk: bool = False,
        require_feed: bool = False,
        require_durable_events: bool = False,
        reconciler: ReconciliationEngine | None = None,
        fill_dedup: FillDedup | DurableFillDedup | None = None,
    ) -> None:
        """
        fee_calculator:
            When provided, every applied fill's fees are deducted from the
            position's realized P&L — making reactive paper/live net P&L
            consistent with BacktestEngine's net cash accounting (HIGH-6b).
        applied_fills_max:
            H3: hard cap on the size of the applied-fills LRU dedup set.
            Defaults to 50_000 (sufficient for a full trading day at the
            design rate). Tight-memory deployments and tests can lower it.
            Each LRU eviction increments ``bus.applied_fills.evicted``.
        """
        self._bus = bus
        self._fill = fill_source
        self._risk = risk_manager
        # getattr: risk doubles in tests implement only ``check``.
        if (bind := getattr(risk_manager, "bind_fee_quoter", None)) is not None:
            bind(self._quote_request_fee)
        self._guard = idempotency_guard
        self._cache = cache or TradingCache()
        self._metrics = metrics
        self._feed_supervisor = feed_supervisor
        #: W3C T4/R13: optional day-state probe, bound by the composition
        #: root once a TradingDayMachine exists. ``None`` (backtest, tests
        #: without a machine) leaves intake exactly as before.
        self._day_state_probe: Any = None
        self._event_store = event_store
        self._require_risk = require_risk
        self._require_feed = require_feed
        self._require_durable_events = require_durable_events
        self._guard_lock = threading.Lock()
        self._fee_calculator = fee_calculator
        self._fee_processor = FeeProcessor(fee_calculator)
        #: The cash floor policy, retained because a ledger can also be created
        #: long after construction by ``restore_cash`` (the live/paper seed).
        #: That ledger has to be born under the same policy the constructor
        #: applies, or the engine's cash gate is armed in the backtest and
        #: disarmed in production — see ``restore_cash``.
        self._allow_negative_cash = allow_negative_cash
        self._cash_manager = CashManager(
            append=self._append, allow_negative=allow_negative_cash,
        )
        if cash is not None:
            self._cash_manager.restore(cash)
        self._order_manager = OrderManager(self._cache)
        self._position_manager = PositionAccountant(self._cache)
        self._kill_switch = KillSwitch(metrics=metrics, risk=risk_manager, cache=self._cache)
        #: W1A T4: live-order arming, seeded from the risk master gate so an
        #: engine built without one (backtest doubles) defaults armed, then
        #: rebuilt from the journal's safety events below (T2).
        self._live_armed = bool(
            getattr(risk_manager, "live_orders_enabled", True)
        ) if risk_manager is not None else True
        self._rebuild_safety_state()
        self._reconciler = reconciler if reconciler is not None else ReconciliationEngine()
        #: Bounded LRU dedup for applied fill events — re-published broker
        #: fills are skipped, distinct partial fills are each applied in full.
        #: Eviction is observable via the ``bus.applied_fills.evicted`` counter.
        self._fill_dedup: FillDedup | DurableFillDedup
        if fill_dedup is not None:
            self._fill_dedup = fill_dedup
        elif event_store is not None:
            self._fill_dedup = DurableFillDedup(
                store=cast(FillDedupStore, event_store),
                max_size=applied_fills_max,
                on_evict=lambda: (
                    self._metrics.counter("bus.applied_fills.evicted").inc()
                    if self._metrics is not None else None
                ),
            )
        else:
            self._fill_dedup = FillDedup(
                max_size=applied_fills_max,
                on_evict=lambda: (
                    self._metrics.counter("bus.applied_fills.evicted").inc()
                    if self._metrics is not None else None
                ),
            )
        #: M2: side-table mapping each order_id to the CorrelationId reserved
        #: for it in the pipeline. Populated when ``check_and_reserve`` returns
        #: ``None`` (cid is fresh); consulted by ``cancel()`` so the cid is
        #: released when the order is cancelled (the pipeline normally records
        #: the result for FILLED orders, but a cancellation never reaches that
        #: path). Cleared from the table once the cid is released so the
        #: mapping never leaks between orders.
        self._cid_for_order: dict[OrderId, CorrelationId] = {}
        self._cid_for_order_lock: threading.Lock = threading.Lock()
        #: Instruments with a submit between intake and the OMS. The order is
        #: cached only after the venue answers, so the cache alone cannot tell
        #: venue-position adoption that a fill is on its way.
        self._inflight: dict[str, int] = {}
        self._inflight_lock = threading.Lock()
        # Aliases kept for callers/tests that use the shorter names.
        self._cid_lock = self._cid_for_order_lock
        self._oms_lock = self._cid_for_order_lock
        self._state_lock = self._cid_for_order_lock
        self._setup_pipeline()
        # Inc3 fail-closed hook: bind the bus overflow callback so a
        # saturated drain halts new exposure instead of failing open.
        # Chosen semantics (the ruling's option, not a second cascade):
        # on the first overflow of an episode, trip the kill switch
        # through the EXISTING Inc0 path — ``trip(cancel=self.cancel)``
        # halts intake and cancels working orders once, through
        # engine.cancel's own venue dispatch, exactly like the
        # unknown-broker-outcome halt — then publish ``ErrorOccurred``.
        # The bus fires the callback once per episode after the drain
        # settles (never by raising into the overflowing handler), and
        # the ``kill_switch.active`` guard below makes a second episode
        # a no-op here: no re-trip, no duplicate venue cancels, and
        # ``ErrorOccurred`` is published once per halt. A bus without
        # the setter (a pre-hook double) is left unbound — legacy
        # counted fail-open, as before this hook existed.
        set_overflow = getattr(self._bus, "set_overflow_callback", None)
        if callable(set_overflow):
            set_overflow(self._on_bus_overflow)
        # The opening balance is the root of the cash fold: without it in the
        # log a restarted process cannot rebuild the ledger at all. An engine
        # constructed with an explicit ``cash=`` already knows its opening
        # balance, so it anchors here; one whose funds arrive later in boot
        # anchors from ``restore_cash``.
        self._cash_manager.reset_anchor()
        if self._cash_ledger is not None:
            # An explicit ``cash=`` IS a new opening balance, so it anchors.
            self.restore_cash(self._cash_ledger.cash, re_anchor=True)

    def _on_bus_overflow(self, reason: str) -> None:
        """Fail-closed hook for a bus overflow episode (Inc3).

        Invoked by the bus exactly once per overflow episode, after the
        saturated drain settles — never from inside the overflowing
        handler's nested publish. Trips the kill switch via the existing
        trip path (halt + cancel working orders once through
        :meth:`cancel`) and publishes ``ErrorOccurred``. Guarded on
        ``kill_switch.active`` so repeat episodes neither re-trip /
        re-cancel nor re-publish. Exceptions here are isolated by the
        bus (logged, delivery unaffected); the trip itself must still
        have landed before any publish, so the halt is never lost
        behind a failing ``ErrorOccurred``.
        """
        if self._kill_switch.active:
            return
        self.trip(reason, cancel=self.cancel)
        self._bus.publish(ErrorOccurred(error=RuntimeError(reason)))

    def _setup_pipeline(self) -> None:
        """Wire the reactive order pipeline using RxPY operators.

        Deliberately subscribes to NO order-intake event (AC-22). The engine
        used to subscribe to both ``OrderRequest`` and ``PlaceOrderCommand``
        here, which made the public bus a second door to the venue: anything
        holding a bus reference could publish an order and have it processed
        without going through :meth:`submit`. Neither subscription has a
        legitimate publisher left — every order in this repository already
        came from ``submit()`` or from a strategy handing its request to the
        engine — so both are removed rather than merely discouraged. Removing
        them is what makes ``submit()`` the only path *in fact* and not just
        in documentation.

        The remaining subscription is the inbound fill bridge, which is a read
        of the venue's truth and not a door to it.
        """

        # Inbound live-fill bridge — broker order streams (or any publisher)
        # publish OrderFilled on the bus; the engine applies the fill to the
        # OMS idempotently. This is what makes live fills reach the position
        # manager (BrokerFillSource returns ACK-with-no-fill synchronously).
        self._fill_disposable = self._bus.of_type(
            OrderFilled,
            on_subscriber_error=lambda e: self._bus.publish(ErrorOccurred(error=e)),
        ).subscribe(
            on_next=self._apply_fill,
            on_error=lambda e: self._bus.publish(ErrorOccurred(error=e)),
        )

    # ------------------------------------------------------------------
    # Durable event store hook (Wave C1)
    # ------------------------------------------------------------------

    def _append(self, event: DomainEvent) -> bool:
        """Append *event* to the durable store when one is configured.

        Returns True when the event is durably stored (or no store is
        configured) and False when the write failed. A caller that must persist
        before acting treats ``False`` as fatal and raises; no receipt is
        fabricated for an order the log cannot account for.

        When ``require_durable_events`` is False (default), failures are logged
        and swallowed so a store write never crashes the pipeline. When True
        (live fail-closed), a failed append trips the kill switch and publishes
        ``ErrorOccurred`` — subsequent submits reject; an in-flight fill that
        already crossed the broker boundary is not rolled back.

        ``ponytail:`` ceiling: each call acquires the SQLite WAL lock; for
        high-throughput paths this adds ~10 µs per append. Upgrade path: async
        batch writer.
        """
        if self._event_store is None:
            return True
        try:
            self._event_store.append(event)
        except Exception as exc:
            log.exception(
                "EventStore.append failed for %s; pipeline continues",
                type(event).__name__,
            )
            if self._require_durable_events:
                if not self._kill_switch.active:
                    self.trip(
                        f"EventStore.append failed: {exc}",
                        cancel=self.cancel,
                    )
                self._bus.publish(ErrorOccurred(error=exc))
            return False
        return True

    def _durable_append_locked(
        self, event: DomainEvent, deferred: list, *, publish: bool
    ) -> bool:
        """Append *event* while a per-order commit lock is held.

        A commit holds the order lock across ``read → append → cache write`` so a
        concurrent fill cannot slip between the read and the write. The side
        effects the append triggers — publishing the outcome and (on a fail-closed
        append failure) tripping the kill switch, which cancels through
        :meth:`cancel` — must NOT run inside that lock: a trip re-enters the order
        path, and publishing while holding the order lock inverts against a thread
        that holds the bus lock and waits for it. Both are queued into *deferred*
        and run by :meth:`_drain_deferred` once the lock is released.

        Returns True when the event is durable (or no store is configured). On a
        failure under ``require_durable_events`` it returns False after queueing the
        kill-switch trip; the caller must stop the projection and not publish.
        """
        if self._event_store is None:
            if publish:
                deferred.append(("publish", event))
            return True
        try:
            self._event_store.append(event)
        except Exception as exc:  # noqa: BLE001 - logged, then deferred for the halt
            log.exception(
                "EventStore.append failed for %s; pipeline continues",
                type(event).__name__,
            )
            if self._require_durable_events:
                deferred.append(("append_failed", exc))
            return False
        if publish:
            deferred.append(("publish", event))
        return True

    def _drain_deferred(self, deferred: list, *, exclude_order_id: str | None = None) -> None:
        """Run the publishes and halt handling queued by a locked commit.

        Called after every local lock (per-order, ledger) is released, so the
        kill-switch trip's venue cancels and the outcome publications never run
        across a lock another fill door is waiting on.

        ``exclude_order_id`` names an order whose venue outcome this commit
        already applied (cancel). The halt trip must not re-dispatch a venue
        cancel for it: the venue call already happened, and a second dispatch
        is a duplicate venue cancel. The trip still halts new submissions and
        cancels every other working order.
        """
        for kind, payload in deferred:
            if kind == "publish":
                self._bus.publish(payload)
            else:
                if not self._kill_switch.active:
                    if exclude_order_id is None:
                        self.trip(
                            f"EventStore.append failed: {payload}", cancel=self.cancel,
                        )
                    else:
                        self.trip(
                            f"EventStore.append failed: {payload}", cancel=None,
                        )
                        log.error(
                            "append-failure halt skips venue re-cancel for %s "
                            "(already cancelled at venue); other working orders "
                            "need operator reconciliation",
                            exclude_order_id,
                        )
                self._bus.publish(ErrorOccurred(error=payload))

    def _release_reservation(self, cid: CorrelationId | None) -> None:
        """Hand an idempotency key back so the client may retry.

        Only for paths where the request provably did not (and will not) reach
        the venue: a reservation that is never released strands the
        correlation id as ``reserved`` and every retry of it answers
        ``idempotency_in_flight`` forever. ``release`` is a no-op unless the
        row is still ``reserved``, so calling it twice is safe. Deliberately
        not used where the venue may hold the order.
        """
        if cid is not None and self._guard is not None:
            with self._guard_lock:
                self._guard.release(cid)

    def _reject_intake(
        self,
        request: OrderRequest,
        reason: str,
        *,
        sync: bool,
        metric_suffix: str | None = None,
        reserved_cid: CorrelationId | None = None,
    ) -> OrderReceipt | None:
        """Publish a terminal intake rejection (feed/risk/kill-switch gates).

        ``reserved_cid`` is the idempotency key this request already reserved.
        Gates that run *before* ``check_and_reserve`` have nothing to release and
        leave it ``None``; a gate that runs after must hand the key back, or the
        refusal leaks the correlation id for the life of the process and every
        retry of it answers ``idempotency_in_flight`` as a duplicate (M2).
        """
        if metric_suffix is not None and self._metrics is not None:
            self._metrics.counter(
                f"orders.rejection_reason.{metric_suffix}",
            ).inc()
        if reserved_cid is not None and self._guard is not None:
            with self._guard_lock:
                self._guard.release(reserved_cid)
        order = self._make_order(request, OrderStatus.REJECTED)
        self._order_manager.on_order_created(order)
        rejected_event = OrderRejected(
            order=order, reason=reason, correlation_id=request.correlation_id,
        )
        # Durable-before-publish: the event log is the single persistence
        # authority, so no observer may see this rejection before its append
        # lands. A failed append publishes NOTHING and raises instead of
        # returning a REJECTED receipt the log cannot account for.
        if not self._append(rejected_event):
            log.error(
                "OrderRejected not durable for %s (cid=%s); nothing published",
                order.order_id, request.correlation_id,
            )
            raise RuntimeError("order_rejected_not_durable")
        self._bus.publish(rejected_event)
        if self._metrics is not None:
            self._metrics.counter("orders.rejected").inc()
        if sync:
            return OrderReceipt(
                order_id=order.order_id,
                status=OrderStatus.REJECTED,
                message=reason,
                correlation_id=request.correlation_id,
            )
        return None

    # ------------------------------------------------------------------
    # Safety state: kill switch + live arming (W1A T2/T4/T8, corrections R5)
    # ------------------------------------------------------------------

    def _journal_safety(self, event: DomainEvent) -> bool:
        """Raw-append a safety event. True when durable (or no store).

        Deliberately NOT :meth:`_append`: a failed safety append must not
        recurse into a trip through the generic failure path. Callers
        decide the fail-closed local action themselves.
        """
        if self._event_store is None:
            return True
        try:
            self._event_store.append(event)
        except Exception:
            log.exception("safety journal append failed for %s", type(event).__name__)
            return False
        return True

    def _publish_live_orders_flag(self, enabled: bool) -> None:
        """Push the armed state onto the risk engine, when one is wired.

        A risk stand-in may refuse the set (frozen, or a double without the
        attribute). That must not undo an arm/disarm that is already
        journaled, so the refusal is logged here, never raised.
        """
        if self._risk is None:
            return
        try:
            self._risk.live_orders_enabled = enabled
        except Exception:  # noqa: BLE001 — a risk double may refuse the set
            log.error(
                "could not set live_orders_enabled=%s on the risk engine",
                enabled,
                exc_info=True,
            )

    def _rebuild_safety_state(self) -> None:
        """Rebuild tripped/armed state from the journal's safety events (T2).

        Latest wins in log order: Tripped halts + disarms, Reset clears the
        halt only, Armed re-opens admission, Disarmed closes it. An
        unreadable journal fails closed (halted) rather than booting armed
        on a log it cannot prove. No safety events → constructor defaults.
        """
        if self._event_store is None:
            return
        try:
            # No TypeError fallback to replay("orders") (fix round): safety
            # events live on the "system" stream, so an orders-only replay
            # would see no safety events and boot untripped — fail-open. A
            # TypeError here takes the same halted path as any unreadable
            # journal below.
            events = list(self._event_store.replay("*"))  # type: ignore[arg-type]
        except Exception as exc:
            log.error("safety-state rebuild failed; starting halted: %s", exc)
            self._kill_switch.reason = f"journal_unreadable: {exc}"
            self._kill_switch.set()
            self._live_armed = False
            return
        seen = False
        for event in events:
            if isinstance(event, KillSwitchTripped):
                seen = True
                self._kill_switch.reason = event.reason
                self._live_armed = False
            elif isinstance(event, KillSwitchReset):
                seen = True
                self._kill_switch.reason = ""
            elif isinstance(event, LiveOrdersArmed):
                seen = True
                self._live_armed = True
            elif isinstance(event, LiveOrdersDisarmed):
                seen = True
                self._live_armed = False
        if not seen:
            return
        # Re-derive the tripped flag from the final state, not incrementally.
        tripped = any(
            isinstance(e, KillSwitchTripped) for e in events
        ) and not (
            self._last_safety_is_reset(events)
        )
        if tripped:
            self._kill_switch.set()
        elif self._kill_switch.active:
            self._kill_switch.clear()
        self._publish_live_orders_flag(bool(self._live_armed and not tripped))

    @staticmethod
    def _last_safety_is_reset(events: list) -> bool:
        """True when the last trip/reset event in the log is a reset."""
        decision = False
        for event in events:
            if isinstance(event, KillSwitchTripped):
                decision = True
            elif isinstance(event, KillSwitchReset):
                decision = False
        return not decision

    def _is_risk_increasing(self, request: OrderRequest) -> bool:
        """True when *request* opens or adds to exposure (W3C T4/R13).

        A submit against an opposite-signed position of at least the order
        size closes exposure; anything else (flat, same-sign add, or a flip
        larger than the position) increases it. No position is an entry.
        """
        position = self._cache.get_position(request.instrument)
        signed = Decimal(0) if position is None else position.quantity.value
        if signed == 0:
            return True
        order_signed = request.quantity.value
        if request.side is OrderSide.SELL:
            order_signed = -order_signed
        if (signed > 0) == (order_signed > 0):
            return True
        return abs(order_signed) > abs(signed)

    def bind_day_gate(self, probe: Any) -> None:
        """Bind the day-state probe (W3C T4/R13).

        ``probe`` is a zero-arg callable returning the current ``DayState``
        (typically ``TradingDayMachine.state`` bound by the composition
        root). ``None`` unbinds. Fail-closed: a probe that raises is treated
        as not-OPEN for risk-increasing orders by the intake gate.
        """
        self._day_state_probe = probe

    def orders_allowed(self) -> OrderGate:
        """The one fail-closed engine gate (T4): kill, arming, journal.

        Feed readiness stays a separate pipeline check in ``submit``. Deny
        reasons are stable strings: ``kill_switch_active``,
        ``live_orders_disarmed``, ``journal_unavailable``.
        """
        if self._kill_switch.active:
            return OrderGate(False, "kill_switch_active")
        if not self._live_armed:
            return OrderGate(False, "live_orders_disarmed")
        if self._risk is not None and not getattr(
            self._risk, "live_orders_enabled", True
        ):
            return OrderGate(False, "live_orders_disarmed")
        if self._require_durable_events and self._event_store is None:
            return OrderGate(False, "journal_unavailable")
        return OrderGate(True, None)

    def trip(self, reason: str = "", *, cancel: Any = ...) -> list[str]:
        """Halt + journal ``KillSwitchTripped`` (T8). Idempotent when tripped.

        The journal write is attempted first; if it fails the halt still
        takes effect locally (fail closed) — a trip must never be lost
        behind a broken journal. Internal callers pass ``cancel=self.cancel``.
        """
        if self._kill_switch.active:
            return []  # already halted: no duplicate journal, no re-cancel
        self._journal_safety(KillSwitchTripped(reason=reason))
        self._live_armed = False
        cancel_fn = self.cancel if cancel is ... else cancel
        return self._kill_switch.trip(reason, cancel=cancel_fn)

    def reset(self) -> None:
        """Clear a trip (T8). Journal-first: a failed write keeps the halt.

        Reset does NOT arm live orders — ``arm_live()`` is the separate,
        explicit second step. Raises :class:`JournalUnavailable` when the
        reset could not be recorded, leaving the switch tripped.
        """
        if not self._journal_safety(KillSwitchReset()):
            raise JournalUnavailable("kill-switch reset was not durably journaled")
        self._kill_switch.reason = ""
        self._kill_switch.clear()

    def arm_live(self) -> None:
        """Arm live order entry (T8). Journal-first, fail-closed on failure.

        Refused while the kill switch is tripped (fix round): arming under a
        trip would let trip→arm→reset reopen admission with no deliberate
        arm-after-reset, and would journal an ``Armed`` the rebuild replays
        the same way. Reset first, then arm — the only path back. The
        refusal raises before any state change and writes no journal event,
        so a rebuild sees Tripped,Reset and correctly boots disarmed.
        """
        if self._kill_switch.active:
            raise RuntimeError(
                "cannot arm live orders while the kill switch is tripped; "
                "reset first, then arm"
            )
        if not self._journal_safety(LiveOrdersArmed()):
            raise JournalUnavailable("live-orders arm was not durably journaled")
        self._live_armed = True
        self._publish_live_orders_flag(True)

    def disarm_live(self) -> None:
        """Disarm live order entry (T8). Takes effect even if journaling fails."""
        journaled = self._journal_safety(LiveOrdersDisarmed())
        self._live_armed = False
        self._publish_live_orders_flag(False)
        if not journaled:
            raise JournalUnavailable("live-orders disarm was not durably journaled")

    def shutdown(self) -> None:
        """Gracefully shut down the execution engine.

        Stops order entry locally via ``KillSwitch.set()`` WITHOUT
        journaling a trip (R5/T8): a clean restart must boot untripped.
        """
        log.info("ExecutionEngine shutting down...")
        self._kill_switch.set()
        # Only the inbound fill bridge remains subscribed (AC-22 removed the
        # order-intake subscriptions), so this is the sole disposable to tear
        # down. The kill switch above is what stops further submits.
        if hasattr(self, "_fill_disposable") and self._fill_disposable is not None:
            try:
                self._fill_disposable.dispose()
            except Exception as exc:
                log.error("Error disposing fill subscription: %s", exc)
        # Close an injected durable guard (e.g. SQLiteIdempotencyGuard) so its
        # connection is released on shutdown — not leaked for the process life.
        guard_close = getattr(self._guard, "close", None)
        if callable(guard_close):
            try:
                guard_close()
            except Exception as exc:  # pragma: no cover
                log.error("Error closing idempotency guard: %s", exc)
        log.info("ExecutionEngine shutdown complete")

    def __enter__(self) -> ExecutionEngine:
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()

    def _process_request(self, request: OrderRequest) -> None:
        """Process a single order request through the pipeline, fire-and-forget.

        Reachable only via :meth:`submit` with ``sync=False`` (the ordering
        API used by code that must not block a caller, e.g. an HTTP handler
        that returns a 202). Since AC-22 there is no bus subscription feeding
        this: a published ``OrderRequest`` is inert.
        """
        t0 = time.perf_counter()
        try:
            self._process_request_impl(request)
        except Exception as exc:
            # ReactiveBus swallows subscriber exceptions; surface them explicitly.
            self._bus.publish(ErrorOccurred(error=exc))
        finally:
            if self._metrics is not None:
                self._metrics.histogram("orders.process_latency_seconds").observe(
                    time.perf_counter() - t0,
                )

    def _run_pipeline(
        self, request: OrderRequest, *, sync: bool
    ) -> OrderReceipt | None:
        """Trace wrapper: pin the order's trace id for the whole pipeline.

        The idempotency→risk→fill→OMS sequence below is the one place every
        order passes through, whatever door it came in by (AC-22: there is now
        only one — :meth:`submit`, but the plumbing stays door-agnostic so a
        future door cannot accidentally bypass this body). Binding the domain
        ``CorrelationId`` into the logging contextvar here means every
        log line the engine emits while this order is in flight — the risk gate,
        the fee-schedule refusal, the durable-append failures, the venue call —
        is stamped with the same id the order is persisted under, so one grep
        returns the whole story of that order.

        The contextvar is reset in a ``finally`` so the next unit of work on this
        thread (the bus delivers a stream of independent orders) does not
        inherit the previous order's id.
        """
        token = set_correlation_id(trace_id_of(request.correlation_id))
        instrument = request.instrument
        inflight_key = str(getattr(instrument, "instrument_id", instrument))
        with self._inflight_lock:
            self._inflight[inflight_key] = self._inflight.get(inflight_key, 0) + 1
        try:
            self._log_trace_point("order.submit", request, sync=sync)
            return self._run_pipeline_body(request, sync=sync)
        finally:
            # By now the order is in the OMS (which owns its exposure and its
            # unsettled status) or was refused: hand both markers back.
            with self._inflight_lock:
                left = self._inflight.get(inflight_key, 1) - 1
                if left > 0:
                    self._inflight[inflight_key] = left
                else:
                    self._inflight.pop(inflight_key, None)
            release = getattr(self._risk, "release", None)
            cid_value = getattr(request.correlation_id, "value", None)
            if callable(release) and cid_value is not None:
                release(str(cid_value))
            reset_correlation_id(token)

    def inflight_instruments(self) -> frozenset[str]:
        """Instrument ids with a submit that has not reached the OMS yet."""
        with self._inflight_lock:
            return frozenset(self._inflight)

    def _log_trace_point(
        self,
        stage: str,
        request: OrderRequest,
        **fields: object,
    ) -> None:
        """Emit one greppable chain point for ``request``'s trace id.

        The correlation id rides as a real structured field (``extra``), not
        interpolated into the message, so the JSON formatter emits it as a
        queryable key.
        """
        log.info(
            "trace %s instrument=%s",
            stage,
            request.instrument.instrument_id,
            extra={
                "stage": stage,
                "instrument": request.instrument.instrument_id,
                "correlation_id": trace_id_of(request.correlation_id),
                **fields,
            },
        )

    def _risk_check(self, request: OrderRequest) -> bool:
        """Check and reserve in one step; plain ``check`` for a risk double."""
        check = self._risk.check
        try:
            params = inspect.signature(check).parameters
        except (TypeError, ValueError):
            params = {}
        if "reserve" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            return check(request, reserve=True)
        return check(request)

    def _evaluate_risk(
        self,
        *,
        order: Order | None,
        request: OrderRequest,
        reserved_cid: CorrelationId | None,
    ) -> tuple[Order | None, bool]:
        """The risk verdict and its durable record; returns ``(order, risk_rejected)``.

        Lifted out of ``_run_pipeline_body``: same statements, same order.
        """
        risk_rejected = False
        risk_approved = True
        if self._risk is not None:
            # A raising risk manager is not a verdict. The key is handed back
            # before the exception propagates: otherwise the correlation id is
            # stranded as ``reserved`` and every retry of it answers
            # ``idempotency_in_flight`` for the life of the process.
            try:
                risk_approved = bool(self._risk_check(request))
            except BaseException:
                self._release_reservation(reserved_cid)
                raise
        if self._risk is not None and not risk_approved:
            risk_rejected = True
            order = self._make_order(request, OrderStatus.REJECTED)
            self._order_manager.on_order_created(order)
            # M2: release the reservation on risk-reject so the cid is
            # immediately reusable. Risk rejection is a terminal state for
            # the request — the order never reaches the cancel path and
            # would otherwise leak the cid forever. Released BEFORE the
            # publish/append below: those can raise, and a rejection that
            # fails to publish must not take the key down with it.
            self._release_reservation(reserved_cid)
            _rejected_event = OrderRejected(
                order=order,
                reason="risk_check_failed",
                correlation_id=request.correlation_id,
            )
            # Wave C1 + durable-before-publish: persist risk verdict +
            # rejection FIRST; only a durable rejection may be published.
            # A failed append publishes NOTHING and raises (the caller never
            # receives a REJECTED receipt the log cannot account for).
            if not self._append(
                RiskDecision(
                    request=request,
                    approved=False,
                    reason="risk_check_failed",
                    correlation_id=request.correlation_id,
                )
            ) or not self._append(_rejected_event):
                log.error(
                    "Risk rejection not durable for %s (cid=%s); nothing published",
                    order.order_id, request.correlation_id,
                )
                raise RuntimeError("order_rejected_not_durable")
            self._bus.publish(_rejected_event)
            if self._metrics is not None:
                self._metrics.counter("orders.rejected").inc()
                self._metrics.counter("risk.rejected").inc()
        elif self._risk is not None:
            # Risk passed — persist the approval. A failed write means the log
            # cannot account for this order, so it must not reach the venue.
            if not self._append(
                RiskDecision(
                    request=request,
                    approved=True,
                    correlation_id=request.correlation_id,
                )
            ):
                log.error(
                    "Risk approval not durable for %s; order not sent to venue",
                    request.correlation_id,
                )
                self._release_reservation(reserved_cid)
                raise RuntimeError("risk_decision_not_durable")
        return order, risk_rejected

    def _settle_submission(
        self,
        *,
        cid: Any,
        fill: Fill | None,
        order: Order,
        request: OrderRequest,
        reserved_cid: CorrelationId | None,
    ) -> Order:
        """Apply a synchronous fill, or record the submitted receipt when there is none.

        Lifted out of ``_run_pipeline_body``: same statements, same order.
        """
        if fill is not None:
            # Guard: skip position update if fill source owns projection
            # (PaperBroker projects positions itself). Idempotent against
            # _apply_fill: the order is FILLED before OrderFilled is published.
            # No fee is quoted here any more: quoting is pure but the
            # accrual commit must wait until the fill lands durably
            # (inside _apply_fill_to_book), or a refused/non-durable
            # fill spends cap headroom it never used. None means
            # "quote inside"; a projection-owning source charges 0.
            charged_fee: Decimal | None = (
                None
                if not getattr(self._fill, "position_projection_owned", False)
                else Decimal(0)
            )
            if fill.correlation_id is None and cid is not None:
                fill = replace(fill, correlation_id=cid)
            try:
                order = self._apply_fill_to_book(order, fill, charged_fee, cid)
            except Exception as exc:
                if isinstance(exc, FillCashRefused):
                    # R11: the venue-ACKed order is already in the OMS and the
                    # log; without a terminal event it would stay ACK forever.
                    # A failed terminal append must neither mask the original
                    # FillCashRefused nor strand the reservation below, so it
                    # is logged here and the release + re-raise still run.
                    try:
                        self._reject_after_cash_refusal(order, str(exc), cid)
                    except Exception:
                        log.exception(
                            "cash-refused terminal REJECTED not durable for %s",
                            order.order_id,
                        )
                # The fill did not take effect. Release the reservation so the
                # client can retry: leaving it reserved makes every later
                # attempt answer PENDING/idempotency_in_flight forever, and
                # leaving it completed (the previous behaviour) replays a
                # receipt for an order that never applied (M-3).
                if reserved_cid is not None and self._guard is not None:
                    with self._guard_lock:
                        self._guard.release(reserved_cid)
                raise
            log.info(
                "Order filled: %s qty=%s price=%s (cid=%s)",
                order.order_id, fill.quantity, fill.price, cid,
            )
            if self._metrics is not None:
                self._metrics.counter("orders.submitted").inc()
                self._metrics.counter("orders.filled").inc()
        else:
            # An ACK-only broker submission is still a completed idempotent
            # request. Persist the provider order id before returning so a
            # client retry cannot submit a second live order while waiting for
            # the asynchronous fill stream.
            if reserved_cid is not None and self._guard is not None:
                with self._guard_lock:
                    self._guard.record_result(
                        reserved_cid,
                        OrderReceipt(
                            order_id=order.order_id,
                            status=order.status,
                            message="submitted",
                            correlation_id=request.correlation_id,
                        ),
                    )
            if self._metrics is not None:
                self._metrics.counter("orders.submitted").inc()
        return order

    def _run_pipeline_body(
        self, request: OrderRequest, *, sync: bool
    ) -> OrderReceipt | None:
        """Single idempotency→risk→fill→OMS sequence shared by the reactive
        and synchronous submit paths.

        ``sync`` controls the return shape: the reactive path returns ``None``
        (fire-and-forget on the bus); the synchronous path returns an
        ``OrderReceipt``. The kill-switch is checked **before** reserving the
        idempotency correlation id (residual review Task 3) so a trip between
        the two never leaks a permanently-reserved cid.
        """
        log.info(
            "Processing order request for %s (cid=%s, sync=%s)",
            request.instrument, request.correlation_id, sync,
        )

        # 0. One fail-closed gate (W1A T4): kill switch + live arming +
        # journal requirement, before any reservation. Feed readiness
        # stays its own check below.
        gate = self.orders_allowed()
        if not gate.allowed:
            return self._reject_intake(
                request,
                gate.reason or "orders_not_allowed",
                sync=sync,
                metric_suffix=gate.reason or "orders_not_allowed",
            )

        # 0b. Day-state gate (W3C T4/R13): risk-increasing entries need OPEN;
        # risk-reducing orders pass in every DayState. Cancels never reach
        # here — ``cancel()`` is deliberately ungated by every intake gate.
        # A probe that raises or answers garbage is not OPEN (fail closed).
        if self._day_state_probe is not None:
            try:
                day_open = self._day_state_probe() is DayState.OPEN
            except Exception:  # noqa: BLE001 — a broken probe denies entries
                day_open = False
            if not day_open and self._is_risk_increasing(request):
                return self._reject_intake(
                    request,
                    "day_not_open",
                    sync=sync,
                    metric_suffix="day_not_open",
                )

        if self._require_feed and self._feed_supervisor is None:
            return self._reject_intake(
                request,
                "FEED_UNBOUND",
                sync=sync,
                metric_suffix="feed_unbound",
            )

        if self._feed_supervisor is not None and not self._feed_supervisor.ready:
            return self._reject_intake(
                request,
                "feed_not_ready",
                sync=sync,
                metric_suffix="feed_not_ready",
            )

        # The feed is up but this symbol stopped ticking: no new exposure on a
        # price nobody has seen move. Closing a position is still allowed.
        ready_for = getattr(self._feed_supervisor, "ready_for", None)
        if (
            ready_for is not None
            and not ready_for(request.instrument.instrument_id)
            and self._is_risk_increasing(request)
        ):
            return self._reject_intake(
                request,
                "feed_not_ready",
                sync=sync,
                metric_suffix="feed_not_ready",
            )

        if self._require_risk and self._risk is None:
            return self._reject_intake(
                request,
                "RISK_UNBOUND",
                sync=sync,
                metric_suffix="risk_unbound",
            )

        # 1. Idempotency check
        cid = request.correlation_id
        reserved_cid: CorrelationId | None = None
        if self._guard is not None and cid is not None:
            try:
                dup = self._guard.check_and_reserve(
                    cid, request_hash=_request_fingerprint(
                        request, operation="submit", target=None,
                    ),
                )
            except IdempotencyInflight:
                # The original request still owns the key. Answer
                # deterministically instead of leaking a 500 (N5): the
                # reservation is NOT released here.
                if sync:
                    return OrderReceipt(
                        order_id=OrderId(value="pending"),
                        status=OrderStatus.PENDING,
                        message="idempotency_in_flight",
                        correlation_id=request.correlation_id,
                    )
                return None
            if dup is not None:
                # v3 parity: silently replay — original events were already published
                log.info("Idempotency replay for correlation %s", cid)
                if self._metrics is not None:
                    self._metrics.counter("orders.idempotency_replay").inc()
                return dup.result if sync else None
            # M2: reservation succeeded — record the cid in the side-table
            # so a later cancel() can release it. The order_id is unknown
            # yet (it comes from the fill source below); record after the
            # fill step where the order is created.
            reserved_cid = cid

        # 2. Risk check
        # Pre-bound before the venue call: a broker that raises leaves nothing
        # assigned, and the unknown-outcome path still has to record an order.
        order: Order | None = None
        fill: Fill | None = None
        order, risk_rejected = self._evaluate_risk(
            order=order,
            request=request,
            reserved_cid=reserved_cid,
        )

        if risk_rejected:
            if order is None:
                order = self._make_order(request, OrderStatus.REJECTED)
            return (
                OrderReceipt(
                    order_id=order.order_id,
                    status=OrderStatus.REJECTED,
                    message="risk_check_failed",
                )
                if sync
                else None
            )

        # 2b. Fee schedule gate (AC-6). The product must be *priceable* before
        # anything leaves this process: `fees.require_fee_schedule` refuses
        # MARGIN/MTF/COVER_ORDER because no rate table exists for them, and the
        # alternatives were a silent zero or the intraday table, both of which
        # book a real order against a cost nobody computed.
        #
        # Placed after the risk block and BEFORE the dispatch-intent write and
        # the venue call, because the cost of refusing late is the thing the
        # kill switch exists for: an order the venue has accepted, that this
        # process can neither price nor account for, filed as a plain
        # REJECTED receipt with no UNKNOWN anywhere in it.
        #
        # It is a rejection and not a raise, for the same reason the risk gate
        # is: the idempotency reservation is already made at this point, and a
        # bare raise would strand the correlation id so the venue's retry is
        # then skipped as a duplicate. The key is handed back with the receipt.
        try:
            require_fee_schedule(request.product_type)
        except UnsupportedProductTypeError as exc:
            log.warning("Fee schedule gate refused %s: %s",
                        request.instrument, exc)
            return self._reject_intake(
                request,
                str(exc),
                sync=sync,
                metric_suffix="fee_schedule_unsupported",
                reserved_cid=reserved_cid,
            )
        except BaseException:
            # Same reasoning as the risk gate: an unexpected failure here has
            # not reached the venue and is not a verdict, so the key goes back
            # instead of being stranded as ``reserved`` forever.
            self._release_reservation(reserved_cid)
            raise

        # 3. Fill — Wave C1: persist broker dispatch intent before the call.
        # This write is the only durable record that the order may be live at
        # the venue. If it fails, sending anyway means a crash immediately
        # after leaves an order at the broker that nothing local accounts for,
        # so the pipeline stops here instead.
        if not self._append(
            BrokerOrderRequested(
                request=request, correlation_id=request.correlation_id,
            )
        ):
            log.error(
                "Dispatch intent not durable for %s; order not sent to venue",
                request.correlation_id,
            )
            if reserved_cid is not None and self._guard is not None:
                with self._guard_lock:
                    self._guard.release(reserved_cid)
            raise RuntimeError("dispatch_intent_not_durable")
        # Pre-bound: a venue that raises leaves nothing assigned, and the
        # unknown-outcome path still has to record an order for the OMS.
        try:
            order, fill = self._fill.submit(request)
        except Exception as exc:
            # The authoritative signal for "the venue may hold this order" is
            # the typed exception the broker layer raises, not a local flag.
            # `ProviderClient.submit_mutation` (common/provider_client.py:291)
            # already distinguishes a transport failure *after send* and a 5xx
            # — genuinely uncertain — from every definitive failure, and raises
            # OrderSubmissionUnknownError for the former.
            #
            # The old `submission_boundary_crossed` latch could not make that
            # distinction: it was set before the adapter was entered, so any
            # adapter-side validation (a bad lot size, a capability gate, a
            # disabled live-order gate) counted as "crossed", and the engine
            # tripped the global kill switch on a rejection that had provably
            # never left the process — halting the whole book and telling the
            # operator the venue may hold an order it never received.
            #
            # `reaches_venue` is the fail-safe axis, not the latch. A source
            # that can leave this process is assumed to have crossed unless it
            # says otherwise, so a live source that raises before it manages to
            # set `submission_boundary_crossed` is still filed UNKNOWN. Treating
            # it as REJECTED is what let a client retry place a second live
            # order under one correlation id: the retry is safe only if the
            # first attempt provably never reached the venue. Offline sources
            # (backtest/paper/replay) declare reaches_venue=False, so a local
            # failure there is still a definitive rejection.
            from tradex_domain.errors import OrderSubmissionUnknownError

            # Three states, not two. A source that can leave this process is
            # assumed to have crossed the venue boundary *unless it proves
            # otherwise*:
            #   latch absent  -> we do not know -> UNKNOWN (fail safe)
            #   latch True    -> crossed        -> UNKNOWN
            #   latch False   -> provably local -> REJECTED
            # The third state is what commit 6191b9e needed: the broker adapter
            # validates lot size, capability gates and the live-order gate
            # *before* sending, and those must stay rejections rather than
            # halting the book. Only a source that never sets the latch at all
            # is treated as unknown, which is the case that placed a second
            # live order under one correlation id.
            _ABSENT = object()
            may_have_reached_venue = getattr(self._fill, "reaches_venue", True)
            latch = getattr(self._fill, "submission_boundary_crossed", _ABSENT)
            crossed_or_unknown = latch is _ABSENT or latch is True
            boundary_crossed = (
                may_have_reached_venue and crossed_or_unknown
            ) or isinstance(exc, OrderSubmissionUnknownError)
            if boundary_crossed:
                if self._metrics is not None:
                    self._metrics.counter("orders.unknown_outcome_total").inc()
                # Wave C1: persist unknown submission before raising. The OMS
                # must hold the order too: reconciliation compares the local
                # book with the venue's, and an order that exists only at the
                # broker reads as unexplained drift.
                self._append(
                    UnknownSubmission(
                        request=request,
                        detail=str(exc),
                        correlation_id=request.correlation_id,
                    )
                )
                if order is None:
                    order = self._make_order(request, OrderStatus.NEW)
                unknown_order = order.transition_to(OrderStatus.UNKNOWN)
                self._order_manager.on_order_created(unknown_order)
                self._append(
                    OrderPlaced(
                        order=unknown_order,
                        correlation_id=request.correlation_id,
                    )
                )
                order = unknown_order
                # The account may now hold an order nobody can see. Withholding
                # the reservation blocks a retry of THIS request, but other
                # strategies would keep adding exposure to a book whose true
                # state is unknown — so halt admission until it is reconciled.
                failures = self.trip(
                    "unknown_broker_outcome: the venue may have accepted an "
                    f"order this process cannot account for ({exc})",
                    cancel=self.cancel,
                )
                if failures:
                    log.error("kill-switch could not cancel orders: %s", failures)
                raise OrderSubmissionUnknownError(
                    f"Order submission failed after crossing broker boundary: {exc}"
                ) from exc
            if reserved_cid is not None and self._guard is not None:
                with self._guard_lock:
                    self._guard.release(reserved_cid)
            reserved_cid = None
            order = self._make_order(request, OrderStatus.REJECTED)
            self._order_manager.on_order_created(order)
            _fill_err_event = OrderRejected(
                order=order, reason=str(exc), correlation_id=request.correlation_id,
            )
            # Wave C1 + durable-before-publish: persist the fill-source
            # rejection FIRST; a failed append publishes NOTHING and raises.
            if not self._append(_fill_err_event):
                log.error(
                    "Fill-source rejection not durable for %s (cid=%s); "
                    "nothing published",
                    order.order_id, request.correlation_id,
                )
                raise RuntimeError("order_rejected_not_durable")
            self._bus.publish(_fill_err_event)
            if self._metrics is not None:
                self._metrics.counter("orders.rejected").inc()
            return (
                OrderReceipt(
                    order_id=order.order_id,
                    status=OrderStatus.REJECTED,
                    message=str(exc),
                    correlation_id=request.correlation_id,
                )
                if sync
                else None
            )

        # 4. OMS update
        self._order_manager.on_order_created(order)
        _placed_event = OrderPlaced(order=order, correlation_id=request.correlation_id)
        # Wave C1: persist order placed + broker ack. Both writes GATE the
        # receipt: the venue has already accepted this order, so a failed
        # write here is not a rejection and must not be reported as one.
        # Raising is the only honest answer, and the reservation is
        # deliberately left taken — the venue may hold the order, so a retry
        # under the same correlation id would place a second one. That is
        # also why the side-table stamp cancel() uses to release the key is
        # written *after* these two appends: the kill-switch cancel that
        # ``_append`` trips on failure must not hand the key back either.
        if not self._append(_placed_event):
            log.error(
                "OrderPlaced not durable for %s (cid=%s); receipt withheld",
                order.order_id, cid,
            )
            raise RuntimeError("order_placed_not_durable")
        _ack_event = BrokerOrderAcknowledged(
            order=order, correlation_id=request.correlation_id,
        )
        if not self._append(_ack_event):
            log.error(
                "BrokerOrderAcknowledged not durable for %s (cid=%s); receipt withheld",
                order.order_id, cid,
            )
            raise RuntimeError("order_ack_not_durable")
        # Durable-before-publish (mirrors the fill path): OrderPlaced is
        # published only once both appends above are durable, so a WS/bus
        # observer can never lead the event log — a crash before this point
        # raises with nothing published, and recovery rebuilds exactly what
        # observers were allowed to see. Content unchanged.
        self._bus.publish(_placed_event)
        # M2: stamp the order_id → cid mapping so cancel() can release the
        # reservation. The order has just been created; from here forward the
        # cid is owned by this order. record_result() removes the entry from
        # the reserved set but does not clear the side-table, so cancel() needs
        # the cid even after the key is completed.
        #
        # The key is deliberately NOT completed here. It is completed at the
        # end of the fill block below, once the money has actually moved;
        # completing it now meant a mid-block failure left the client replaying
        # a receipt for a partly-applied order (M-3).
        if reserved_cid is not None:
            with self._cid_for_order_lock:
                self._cid_for_order[order.order_id] = reserved_cid

        # T6/R5 halt-after-ACK: a trip that landed while the venue call was
        # in flight ran its cancel-all before this order existed locally.
        # The order is recorded above (Placed+Ack durable, in the OMS), so
        # cancel it now instead of returning it as a live submission — no
        # orphan at the venue. A synchronous fill is already terminal
        # accounting and needs no cancel.
        if fill is None:
            _post_ack_gate = self.orders_allowed()
            if not _post_ack_gate.allowed:
                log.error(
                    "halt between reserve and ACK for %s (%s); cancelling venue order",
                    order.order_id, _post_ack_gate.reason,
                )
                try:
                    self.cancel(order.order_id)
                except Exception:
                    log.exception(
                        "halted-after-ACK order %s could not be cancelled; "
                        "operator reconciliation required", order.order_id,
                    )
                    raise RuntimeError("halted_after_ack_uncancelled") from None
                cancelled = self._cache.get_order(order.order_id.value) or order
                return (
                    OrderReceipt(
                        order_id=cancelled.order_id,
                        status=OrderStatus.CANCELLED,
                        message=f"halted_after_ack: {_post_ack_gate.reason}",
                        correlation_id=request.correlation_id,
                    )
                    if sync
                    else None
                )

        order = self._settle_submission(
            cid=cid,
            fill=fill,
            order=order,
            request=request,
            reserved_cid=reserved_cid,
        )

        if not sync:
            return None
        return OrderReceipt(
            order_id=order.order_id,
            status=order.status,
            message="submitted",
            correlation_id=request.correlation_id,
        )

    def _process_request_impl(self, request: OrderRequest) -> None:
        """Reactive pipeline entry — fire-and-forget (returns nothing)."""
        self._run_pipeline(request, sync=False)

    def restore_cash(
        self,
        cash: Decimal,
        total_fees: Decimal = Decimal(0),
        *,
        re_anchor: bool = False,
    ) -> None:
        """Set the cash ledger's balance to an absolute figure.

        Delegates to :class:`CashManager`, which owns the ledger and anchor
        state. See ``CashManager.restore`` for the full contract.
        """
        self._cash_manager.restore(cash, total_fees, re_anchor=re_anchor)

    @property
    def accrued(self) -> dict[str, Decimal]:
        """Per-order brokerage accrual, owned by the FeeProcessor (H2 replay state)."""
        return self._fee_processor.accrued

    @property
    def _cash_ledger(self) -> CashLedger | None:
        """The cash balance ledger — delegated from its owner, the CashManager.

        Reads only: the engine never constructs or mutates a ledger directly
        (CashManager owns creation, anchoring and restore).
        """
        return self._cash_manager.balance_ledger

    @property
    def cash_anchor_missing(self) -> bool:
        """True when no opening anchor has been written for this ledger."""
        return self._cash_manager.anchor_missing

    def cash_snapshot(self) -> CashSnapshot:
        """Return reactive cash state, or a disabled zero snapshot."""
        return self._cash_manager.snapshot()

    def _reject_after_cash_refusal(
        self, order: Order, reason: str, cid: CorrelationId | None,
    ) -> None:
        """Move an order whose fill was refused for cash to a durable REJECTED."""
        latest = self._cache.get_order(order.order_id.value) or order
        rejected = latest.transition_to(OrderStatus.REJECTED)
        event = OrderRejected(order=rejected, reason=reason, correlation_id=cid)
        # Durable BEFORE projecting (R11): flipping the cache first left a
        # REJECTED the log could not account for when the append failed.
        if not self._append(event):
            raise RuntimeError("order_rejected_not_durable")
        self._order_manager.upsert(rejected)
        self._bus.publish(event)
        # Terminal like a fill or a cancel: drop the cid side-table entry and
        # release the reservation so the mapping does not outlive the order.
        with self._cid_for_order_lock:
            submit_cid = self._cid_for_order.pop(order.order_id, None)
        if self._guard is not None and submit_cid is not None:
            self._guard.release(submit_cid)
        if self._metrics is not None:
            self._metrics.counter("orders.rejected").inc()

    def _quote_request_fee(self, request: OrderRequest, price: Decimal) -> Decimal:
        """Pure fee quote for the risk cash gate (no accrual is touched)."""
        if self._fee_calculator is None:
            return Decimal(0)
        probe = Fill(
            order_id=OrderId("risk-fee-quote"), instrument=request.instrument,
            side=request.side, quantity=request.quantity, price=Price(value=price),
            product_type=request.product_type,
        )
        return self._fee_calculator.calculate(probe).amount

    def _apply_fill_to_book(
        self, order: Order, fill: Fill, charged_fee: Decimal | None, cid: CorrelationId | None
    ) -> Order:
        """Make one fill's effect real: book, charge, advance the OMS, publish.

        Split out of ``_run_pipeline`` so the whole effect is one unit the
        caller can compensate on: anything raised here means the fill did not
        take effect, and the caller releases the idempotency reservation so
        the request stays retryable (M-3). Returns the OMS order after the
        fill transition (FILLED/PARTIALLY_FILLED) so a sync receipt reports
        the terminal state rather than the pre-fill ACK.
        """
        event_cid = fill.correlation_id or cid
        owns_projection = getattr(self._fill, "position_projection_owned", False)
        # Mirror the inbound door (_apply_fill): hold the ledger's ONE lock
        # across proof -> append -> book, and prove affordability BEFORE
        # the durable append. Appending first left a refused fill in the
        # log, where recovery folded it into a position the live book
        # never had. ``_require_cash_for_fill`` only reads, so "persist
        # before mutating" still holds for the first mutation (the
        # booking). With no ledger there is no cash state to guard.
        #
        # The fee is quoted pure inside this same lock (``charged_fee``
        # None from the pipeline) and its accrual committed only after
        # the append and booking below succeed — a refused or
        # non-durable fill must not spend per-order cap headroom.
        ledger = self._cash_ledger
        scope = ledger.transaction() if ledger is not None else nullcontext()
        fee_accrued_after: Decimal | None = None
        effective_fee = charged_fee
        with scope:
            if not owns_projection and effective_fee is None:
                effective_fee, fee_accrued_after = self._fee_processor.quote_fee(fill)
            _filled_event = OrderFilled(
                fill=fill, fee_amount=effective_fee, correlation_id=event_cid,
            )
            if not owns_projection:
                assert effective_fee is not None  # noqa: S101 - quoted above or passed in
                self._require_cash_for_fill(fill, effective_fee)
            # Persist BEFORE mutating. The event is authoritative and the cache
            # is a projection: if the write fails after the book has moved, the
            # two disagree permanently and a restart rebuilds a book missing a
            # fill the venue already executed. A failed write therefore aborts
            # the projection update — the kill switch has already halted new
            # admission, and the venue's fill is recovered by reconciliation.
            if not self._append(_filled_event):
                # The kill switch has already halted admission; the venue's
                # fill is recovered by reconciliation, so the book stays
                # consistent with the log.
                log.error(
                    "Fill not durable; leaving the book unchanged for %s",
                    fill.order_id,
                )
                raise RuntimeError(f"fill {fill.order_id.value} not durable")

            if not owns_projection:
                # Position, notional and fee as ONE operation under the
                # same lock that just proved affordability (AC-21), so a
                # concurrent submit cannot slip between proof and debits.
                assert effective_fee is not None  # noqa: S101 - quoted above or passed in
                self._apply_fill_effect(fill, effective_fee)
                # The fill is durable and booked: only now does its fee
                # advance the capped-brokerage accrual.
                if fee_accrued_after is not None:
                    self._fee_processor.commit_fee(fill, fee_accrued_after)
        # Apply the fill to the LATEST cached order, not the caller's snapshot,
        # under the same per-order lock the inbound door and cancel/modify use,
        # so a fill that landed mid-submit is not overwritten. Publish happens
        # after the lock is released (the fill event is never published under a
        # local lock, to avoid a bus/lock inversion).
        with self._cache.order_lock(fill.order_id):
            latest = self._cache.get_order(fill.order_id.value) or order
            order = self._order_manager.on_order_filled(latest, fill)
            # G3: record the fingerprint in the applied-fills set BEFORE
            # publishing so that any re-publish from the live-fill bridge
            # (which subscribes to OrderFilled) is short-circuited by the dedup
            # check in _apply_fill.
            self._record_applied_fill(fill)
        # M3: drop the idempotency-side-table entry so the mapping does not
        # outlive the book. Mirrors cancel()'s M2 step (line 2341-2344). The
        # guard release must run AFTER record_result below: release() deletes
        # only 'reserved' rows, so releasing first would delete the row that
        # record_result then UPDATEs — the completed record would never be
        # written and a retry would submit a second order.
        with self._cid_for_order_lock:
            submit_cid = self._cid_for_order.pop(fill.order_id, None)
        self._bus.publish(_filled_event)
        # The idempotency key is completed only here, once the money has
        # actually moved. Completing it before this point meant a mid-block
        # failure left the client replaying a receipt for a partly-applied
        # order, making the divergence permanent (M-3).
        if self._guard is not None and cid is not None:
            self._guard.record_result(
                cid,
                OrderReceipt(
                    order_id=order.order_id,
                    status=order.status,
                    message="submitted",
                    correlation_id=cid,
                ),
            )
        if self._guard is not None and submit_cid is not None:
            self._guard.release(submit_cid)
        return order

    def _require_cash_for_fill(self, fill: Fill, charged_fee: Decimal) -> None:
        """Prove the ledger can pay for *fill* before anything is booked.

        The requirement is the notional for a BUY and the fee alone for a SELL,
        checked as ONE amount and not two, so the debits that follow cannot
        fail: the position is already booked by then, and a failure there
        leaves a position with no cash movement behind it and an OMS reading
        FILLED (M-3). Checking the sum up front is what makes booking, notional
        and fee one operation that either all happens or does not (AC-2).

        The fee is part of the requirement, not a rounding detail: the last
        order an account can afford is the one its own fee makes unaffordable,
        so a check on the notional alone would pass a fill that its own debit
        then refuses.

        Both fill doors prove affordability the same way, and they must: this
        bug existed on the second door precisely because it had been fixed on
        the first and the two copies drifted apart. Both call this directly,
        ahead of the durable write, so a refused fill never reaches the log
        for recovery to fold into a phantom position. Each door holds the
        ledger lock across proof -> append -> book (AC-21), so the proof
        cannot go stale before the debits it guards, and
        ``CashLedger.apply_fill`` re-proves the same formula under that
        same lock when it books. One formula, two doors, one lock.

        A SELL is gated on net proceeds: max(0, fee - notional), so a sell
        whose proceeds cover its fee needs no idle cash (sells self-fund from
        proceeds); only a fee larger than the proceeds is refused. BUY proof
        is unchanged (notional + fee vs cash). It fails closed for BUYs and
        for sells whose fee exceeds proceeds.
        """
        if self._cash_ledger is None:
            return
        notional = fill.quantity.value * fill.price.value
        if fill.side is OrderSide.BUY:
            required = notional + charged_fee
        else:
            required = max(Decimal(0), charged_fee - notional)
        if required == 0:
            # Net proceeds cover the fee: the sell self-funds from its own
            # proceeds, so the proof is cash-independent. require_debit(0)
            # would still refuse when cash is already negative (the MP-4
            # adopted-overdraft state), blocking a self-funding exit.
            return
        try:
            self._cash_ledger.require_debit(required, f"fill {fill.order_id}")
        except ValueError as exc:
            raise FillCashRefused(str(exc)) from exc

    def _apply_fee(self, fill: Fill, charged: Decimal | None = None) -> None:
        """Deduct *fill*'s fee from the position's realized P&L and cash.

        *charged* is the already-computed amount from :class:`FeeProcessor`;
        omit it to compute and apply in one step.

        Failures propagate loudly — a silently-swallowed fee bug is exactly the
        accounting divergence the parity work exists to prevent.
        """
        if charged is None:
            charged = self._fee_processor.compute_fee(fill)
        if charged <= 0:
            return
        fee = Money(amount=charged)
        self._position_manager.on_fee(fill, fee)
        if self._cash_ledger is not None:
            self._cash_ledger.on_fee(fee)

    def _book_position(self, fill: Fill, charged_fee: Decimal) -> None:
        """Position-booker mutations for one fill: the fill, then its fee.

        Runs as ``CashLedger.apply_fill``'s ``book`` hook, i.e. while the single
        ledger lock is held, so the position, the notional debit and the fee
        debit are one operation (AC-21). The fee also lands in the position's
        realised P&L; that is a position-booker mutation, not a cash one, and it
        rides here so the whole per-fill position update sits inside the one lock.
        """
        self._position_manager.on_fill(fill)
        if charged_fee > 0:
            self._position_manager.on_fee(fill, Money(amount=charged_fee))

    def _apply_fill_effect(
        self, fill: Fill, charged_fee: Decimal,
        skip_proof: bool = False, allow_overdraft: bool = False,
    ) -> None:
        """Apply one fill's whole effect -- position, notional, fee -- atomically.

        Delegates to ``CashLedger.apply_fill``, the single operation by which a
        fill moves money. It holds the ledger's one lock across the affordability
        proof, this position booking, the notional debit and the fee debit, so two
        concurrent submits can never both pass the affordability check and both
        debit (AC-21). The proof inside apply_fill is the same
        ``require_debit`` check both doors and the negative controls exercise, so
        an unaffordable fill is still refused whole -- before ``_book_position``
        runs, so it books nothing and moves no cash.

        When the engine holds no ledger (``cash=`` was never supplied and
        ``restore_cash`` has not run) there is no cash state to guard, so the
        position booking and its fee run directly -- the position booker's own
        per-instrument lock still serialises them. This is the historical no-gate
        mode and its behaviour is unchanged.
        """
        if self._cash_ledger is None:
            self._position_manager.on_fill(fill)
            self._apply_fee(fill, charged_fee)
            return
        self._cash_ledger.apply_fill(
            fill.side,
            fill.quantity,
            fill.price,
            charged_fee,
            f"fill {fill.order_id}",
            book=lambda: self._book_position(fill, charged_fee),
            skip_proof=skip_proof,
            allow_overdraft=allow_overdraft,
        )

    def _make_order(self, request: OrderRequest, status: OrderStatus) -> Order:
        """Create an Order from a request with the given status."""
        return create_order(request, str(uuid.uuid4()), status=status)

    def _record_applied_fill(self, fill: Any) -> bool:
        """Insert the fill's fingerprint into the dedup LRU.

        Delegates to FillDedup. Returns True if duplicate (skip apply).
        """
        return self._fill_dedup.check_and_record(fill)

    def _seen_applied_fill(self, fill: Any) -> bool:
        """True when this exact fill was already applied (without recording)."""
        return self._fill_dedup.seen(fill)

    def _apply_fill(self, event: OrderFilled) -> None:
        """Apply an inbound OrderFilled to the OMS (live-fill bridge).

        Each ``OrderFilled`` event is one fill occurrence (broker order
        stream → bus). A re-published occurrence is skipped via the
        applied-fill fingerprint set, so duplicates never double-apply while
        distinct partial fills each land in full. The synchronous pipeline
        path marks the order FILLED before publishing, so its own event is a
        no-op here.

        Dedup key: when the venue provides a ``fill.fill_id`` (exchange trade
        id), it uniquely identifies the occurrence — two genuine equal-lot
        partial fills with distinct fill ids are both applied. Without a
        fill id the fingerprint falls back to (order, side, quantity, price),
        so equal-lot partials without venue ids remain indistinguishable from
        a re-publish.

        Affordability is proved before anything is booked, so an unaffordable
        fill is refused whole rather than half applied: no position, no cash
        movement, no durable record and no committed fingerprint, which is what
        makes a re-delivery of a refused fill still raise rather than vanish
        into the dedup. Booking, the notional debit and the fee debit are then
        one operation that cannot fail (AC-2).
        """
        fill = event.fill
        existing = self._cache.get_order(fill.order_id.value)
        if existing is not None and existing.status == OrderStatus.REJECTED:
            # REJECTED stays rejected — do not position-update.
            return
        # Honour the fee recorded on the event. Replaying a historical fill
        # under today's rate table would charge a different number than the one
        # the venue actually applied. When the event carries no fee, quoting
        # is deferred until after the dedup check below (inside the ledger
        # lock): quoting used to run here, before the check, so a skipped
        # duplicate still advanced the capped-brokerage accrual.
        charged_fee = event.fee_amount
        fee_accrued_after: Decimal | None = None
        owns_projection = getattr(self._fill, "position_projection_owned", False)
        # AC-21: hold the ledger's ONE lock across this door's entire critical
        # section -- the affordability proof, the durable append, the dedup
        # fingerprint and the booking/debits. Without the lock a concurrent
        # submit could pass this fill's proof on a balance the other fill was
        # about to consume, or slip between the append and the debits. With no
        # ledger there is no cash state to guard (the proof is already a no-op),
        # so the section runs unserialised exactly as before.
        scope = (
            self._cash_ledger.transaction()
            if self._cash_ledger is not None
            else nullcontext()
        )
        with scope:
            # Membership is checked WITHOUT recording: the fingerprint is committed
            # only after the durable write succeeds, so a failed write leaves the
            # venue's identical retry free to be applied rather than looking like a
            # duplicate forever. Runs inside the ledger lock (when present) so the
            # check->append->record window cannot be interleaved by another thread.
            if self._seen_applied_fill(fill):
                # Re-published fingerprint. Skip silently — before any
                # fee is quoted, so the skip leaves no accrual trace.
                return
            # Clamp once at the door, before quote/append/book: an overfill
            # (venue reports more than the order's remaining quantity) must
            # not book in full here while the OMS clamps it below — the two
            # would disagree permanently, and recovery folds this same fill.
            # shortcut: concurrent same-order fills both read remaining
            # before either books; the ledger lock + serialized bus make
            # that unreachable in live/paper wiring today.
            _clamp_order = self._cache.get_order(fill.order_id.value)
            if _clamp_order is not None:
                _remaining = (
                    _clamp_order.quantity.value - _clamp_order.filled_quantity.value
                )
                # Remaining == 0 is NOT clamped: for an unknown order the
                # cached minimal FILLED placeholder carries quantity == the
                # first fill, so a genuine second partial would clamp to 0.
                # Overfill against a known remaining quantity is the case
                # that must clamp before quote/append/book.
                if _remaining > 0 and fill.quantity.value > _remaining:
                    log.warning(
                        "inbound overfill clamped %s -> %s for %s",
                        fill.quantity.value,
                        max(_remaining, Decimal(0)),
                        fill.order_id,
                    )
                    fill = replace(
                        fill,
                        quantity=Quantity(value=max(_remaining, Decimal(0))),
                    )
            if charged_fee is None:
                # Quote pure against the current accrual; the advance is
                # committed only after the append and booking below land.
                if owns_projection:
                    charged_fee = Decimal(0)
                else:
                    charged_fee, fee_accrued_after = self._fee_processor.quote_fee(fill)
            _unaffordable = False
            if not owns_projection:
                # Prove affordability BEFORE booking anything, and BEFORE the two
                # records below that would make this fill un-refusable. The debits
                # that follow are notional and then fee, each of which can trip the
                # ledger's buying-power floor; the position is already booked by
                # then, so a failure there leaves a position with no cash movement
                # and the raise swallowed by the bus's subscriber isolation -- the
                # live book and the recovered book disagreeing for good (AC-2).
                #
                # This sits ahead of the durable write and the dedup fingerprint
                # (the synchronous door now proves ahead of its write too): a refused
                # fill in the log is folded by recovery into a position this book
                # never had, and a refused fill whose fingerprint is committed has
                # its own re-delivery skipped as a duplicate, so the fill is lost
                # with no error at all. Neither trace may exist for a fill that did
                # not apply. ``require_debit`` only reads, so "persist before
                # mutating" still holds for the first mutation, which is the
                # booking below.
                #
                # The failure is republished as ``ErrorOccurred`` because
                # ``ReactiveBus._isolate`` logs and drops a subscriber's exception:
                # without this the raise stops at a log line and a run fed this
                # door quietly loses a fill. ``BacktestEngine.run`` treats it as
                # run-ending; the live boot logs and counts it.
                try:
                    self._require_cash_for_fill(fill, charged_fee)
                except ValueError as exc:
                    # MP-4: a venue-confirmed fill that the local ledger deems
                    # unaffordable is still history. Book it, flag it, never
                    # drop it or raise into the bus's subscriber isolation.
                    marker = f"unaffordable_venue_fill={fill.order_id.value}"
                    flagged_exc = ValueError(f"{marker}: {exc}")
                    self._bus.publish(ErrorOccurred(error=flagged_exc))
                    if self._metrics is not None:
                        self._metrics.counter("bus.fill.unadoptable").inc()
                    try:
                        self._bus.publish(
                            DriftItem(
                                kind="unaffordable_venue_fill",
                                key=marker,
                                severity=DriftSeverity.HIGH,
                                reason=marker,
                            )
                        )
                    except Exception as drift_exc:
                        # The adoption itself must not be lost because the
                        # drift signal failed — but a swallowed exception left
                        # MP-4's drift half permanently invisible in the logs.
                        log.warning(
                            "DriftItem publish failed for %s: %s",
                            marker,
                            drift_exc,
                        )
                    # Mark for the booking step below to bypass the proof.
                    _unaffordable = True
                else:
                    _unaffordable = False
            # Persist BEFORE mutating, and hold the per-order lock across
            # append → re-read → cache write so a cancel/modify committing on
            # this same order cannot interleave a stale-snapshot write over this
            # fill. The re-read (not the entry snapshot) is what makes a fill
            # that landed mid-cancel/modify survive: OrderManager applies it to
            # the latest state and keeps a CANCELLED order cancelled.
            event_cid = fill.correlation_id or getattr(event, "correlation_id", None)
            if fill.correlation_id is None and event_cid is not None:
                fill = replace(fill, correlation_id=event_cid)
            deferred: list = []
            outcome = "applied"
            with self._cache.order_lock(fill.order_id):
                if not self._durable_append_locked(
                    OrderFilled(
                        fill=fill, fee_amount=charged_fee, correlation_id=event_cid,
                    ),
                    deferred,
                    publish=False,
                ):
                    outcome = "not_durable"
                elif self._record_applied_fill(fill):
                    # Another door committed this fingerprint between the seen()
                    # check and here (possible when no ledger means no scope): the
                    # durable dedup says duplicate, so the fill must NOT book twice.
                    outcome = "duplicate"
                else:
                    if not owns_projection:
                        # Position, notional and fee as ONE operation under the
                        # ledger lock that proved affordability above (AC-21), and
                        # BEFORE the order is marked: a filled order whose position
                        # is not booked yet would let the risk check prove a second
                        # close of the same shares. Lock order: ledger -> order ->
                        # position; no position-lock holder takes an order lock.
                        if _unaffordable:
                            self._apply_fill_effect(
                                fill, charged_fee, skip_proof=True, allow_overdraft=True,
                            )
                        else:
                            self._apply_fill_effect(fill, charged_fee)
                        if fee_accrued_after is not None:
                            self._fee_processor.commit_fee(fill, fee_accrued_after)
                    latest = self._cache.get_order(fill.order_id.value)
                    if latest is None:
                        # Unknown order — a minimal FILLED so reconciliation sees
                        # fills placed outside this engine.
                        self._cache.update_order(
                            create_order(
                                OrderRequest(
                                    instrument=fill.instrument,
                                    side=fill.side,
                                    order_type=OrderType.MARKET,
                                    quantity=fill.quantity,
                                    price=fill.price,
                                    time_in_force=TimeInForce.DAY,
                                    correlation_id=getattr(fill, "correlation_id", None),
                                    tag=getattr(fill, "tag", None),
                                ),
                                fill.order_id.value,
                                filled=fill.quantity.value,
                                status=OrderStatus.FILLED,
                            )
                        )
                    else:
                        self._order_manager.on_order_filled(latest, fill)
            # Order lock released before any deferred halt runs.
            self._drain_deferred(deferred)
            # M3: drop the idempotency-side-table entry so the mapping does not
            # outlive the order. The guard key itself is left alone: the submit
            # pipeline owns completing it (record_result), and releasing a
            # still-'reserved' row here could delete it before that lands.
            with self._cid_for_order_lock:
                self._cid_for_order.pop(fill.order_id, None)
            if outcome == "not_durable":
                log.error(
                    "Inbound fill not durable; leaving the book unchanged for %s",
                    fill.order_id,
                )
                return
            if outcome == "duplicate":
                log.info(
                    "Inbound fill recorded as duplicate at apply time; skipping "
                    "booking for %s",
                    fill.order_id,
                )
                return
        log.info(
            "Inbound fill applied: %s qty=%s price=%s (engine fill bridge)",
            fill.order_id, fill.quantity, fill.price,
        )

    def submit(self, request: OrderRequest) -> OrderReceipt:
        """Synchronous submit — the ONLY door to the venue (AC-22).

        Creates the order, runs the fill source, updates OMS, and
        publishes events. Returns an OrderReceipt immediately.

        There is no CQRS alternative: the bus is no longer an order-intake
        surface, so a caller that wants an order at the venue calls this.
        Any code path that reaches the venue without passing through here
        does not exist in this repository.

        A failure is BOTH raised to the caller and published as
        ``ErrorOccurred``. That is not belt-and-braces: before AC-22 the bus
        door published the event and ``submit()`` raised, and operators
        watching the bus were told about a halt they would otherwise have seen
        only as an exception in someone else's stack. With one door, one
        channel would have quietly dropped that signal, so the event is
        published here and the raise is kept — the two consumers are
        different (a live bus subscriber vs the calling code) and neither is
        served by the other.
        """
        submit_start = time.perf_counter()
        try:
            return self._submit_impl(request)
        except Exception as exc:
            # ``ReactiveBus._isolate`` logs and drops a subscriber's exception,
            # so an unpublished failure stops at a log line. Republish it the
            # way the reactive intake path always did before AC-22 removed it.
            self._bus.publish(ErrorOccurred(error=exc))
            raise
        finally:
            if self._metrics is not None:
                self._metrics.histogram("orders.submit_latency_seconds").observe(
                    time.perf_counter() - submit_start,
                )

    def advance_resting(
        self, order_id: OrderId, *, reference_timestamp: Any, price: Any
    ) -> Order | None:
        """Give a liquidity-capped resting order its next fill, as the SAME order.

        Only a fill source that rests orders (``advance``) supports this; for any
        other source, or an order that is unknown or already terminal, nothing
        happens and ``None`` is returned. The fill goes through the same
        durable-append, cash proof, fee and OMS path as a submit's own fill. If
        the account cannot pay for it the remainder is dropped (logged), never
        half applied.
        """
        advance = getattr(self._fill, "advance", None)
        order = self._cache.get_order(order_id.value)
        if advance is None or order is None or order.status in (
            OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
        ):
            return None
        fill = advance(order_id, reference_timestamp=reference_timestamp, price=price)
        if fill is None:
            return order
        if fill.correlation_id is None and order.correlation_id is not None:
            fill = replace(fill, correlation_id=order.correlation_id)
        try:
            return self._apply_fill_to_book(order, fill, None, None)
        except FillCashRefused as exc:
            self._fill.cancel(order_id)
            log.warning("Resting remainder of %s dropped: %s", order_id, exc)
            # R11: drop means terminal — journal REJECTED instead of stranding
            # the OMS order at ACK/PARTIALLY_FILLED forever.
            try:
                self._reject_after_cash_refusal(order, str(exc), order.correlation_id)
            except Exception:
                log.exception(
                    "resting cash-refusal REJECTED not durable for %s", order_id,
                )
            return self._cache.get_order(order_id.value)

    def rescale_resting(self, order_id: OrderId, ratio: Decimal) -> None:
        """Re-base a resting order for a split: shares times *ratio*, prices divided.

        Only a simulated fill source rests orders here; a venue adjusts its own.
        """
        with self._cache.order_lock(order_id):
            order = self._cache.get_order(order_id.value)
            if order is None or order.status in (
                OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
            ):
                return
            prices: dict[str, Any] = {
                name: Price(value=price.value / ratio)
                for name in (
                    "price", "trigger_price", "stop_loss_price", "target_price",
                    "trailing_jump", "avg_price_traded",
                )
                if (price := getattr(order, name)) is not None
            }
            self._cache.update_order(replace(
                order,
                quantity=Quantity(value=order.quantity.value * ratio),
                filled_quantity=Quantity(value=order.filled_quantity.value * ratio),
                **prices,
            ))
            self._fill.rescale_resting(order_id, ratio)

    def _submit_impl(self, request: OrderRequest) -> OrderReceipt:
        """Synchronous submit logic — delegates to the shared pipeline."""
        receipt = self._run_pipeline(request, sync=True)
        if receipt is None:
            raise RuntimeError("sync submit produced no receipt")  # pragma: no cover
        return receipt

    def trip_kill_switch(self, reason: str = "") -> list[str]:
        """Halt new submissions and cancel every open order.

        Delegates to :class:`KillSwitch`, which owns the halt logic; the cancel
        callable is the engine's own ``cancel`` so venue dispatch stays here.
        """
        return self.trip(reason, cancel=self.cancel)

    def reconcile(
        self,
        *,
        broker_orders: list[Order] | None = None,
        broker_positions: list[Position] | None = None,
        local_positions: list[Position] | None = None,
        record: bool = True,
    ) -> list[DriftItem]:
        """Compare local state vs broker snapshots. Side-effect free.

        ``record=False`` compares without appending a
        :class:`ReconciliationResult`. The compare itself was always
        side-effect free; the append is bookkeeping, and a caller that runs a
        comparison on a timer (the lane 5e reconciliation monitor, every 30
        seconds) does not want one durable marker per poll forever — 2,880
        rows a day that all say "nothing was found".

        The default stays ``True``, and *unconditionally*: the marker is what
        the safety surface's ``last_checked_at`` is derived from, so a clean
        run that appended nothing would leave a healthy session reporting
        "never reconciled" — a worse lie than a redundant row. A caller that
        suppresses it must record the check itself (the monitor seam calls
        ``session.record_reconciliation``, and the safety surface falls back to
        that timestamp), so a suppressed run is still visible.
        """
        drifts: list[DriftItem] = []
        if broker_positions is not None:
            local = local_positions
            if local is None:
                local = self._cache.all_positions()
            drifts.extend(
                self._reconciler.reconcile(local, broker_positions),
            )
        if broker_orders is not None:
            drifts.extend(
                self._reconciler.compare_orders(
                    self._cache.all_orders(), broker_orders,
                ),
            )
        # C3: emit reconciliation_drift_total per severity/kind so the
        # reconciliation-drift runbook alert can fire on HIGH+ items.
        if self._metrics is not None and drifts:
            for item in drifts:
                severity = (
                    item.severity.value
                    if hasattr(item.severity, "value")
                    else str(item.severity)
                )
                kind = item.kind or "position"
                self._metrics.counter(
                    f"reconciliation_drift_total.{severity.lower()}.{kind}"
                ).inc()
        # Wave C1: persist reconciliation outcome. Unconditional by default:
        # this marker is the safety surface's "last checked" evidence, and a
        # clean run that leaves no trace reads as "never reconciled". A timer
        # caller that opts out with record=False records the check itself.
        if record:
            self._append(ReconciliationResult(drift_count=len(drifts)))
        return drifts

    def adopt_venue_positions(
        self,
        *,
        broker: Any,
        local_positions: Sequence[Any] | None = None,
        cache: Any = None,
        unsettled_instruments: frozenset[str] | set[str] | None = None,
        known_instruments: Sequence[str] | None = None,
        last_read_at: datetime | None = None,
        now: datetime | None = None,
        adopt: bool = True,
        read: Any = None,
    ) -> AdoptionOutcome:
        """Adopt the venue's positions into this engine's book, or refuse.

        REF-12: the lane-5e adoption used to live in the HTTP edge
        (``tradex_interfaces.safety``); this method is its public entry. The
        flow — sealed venue read, refusal gates (failed / partial / stale /
        unsettled-guard), pure plan derivation, and the batch-atomic write —
        is :func:`tradex_execution.reconciliation.adopt_venue_positions`; this
        method binds it to the engine's own book. The engine has no broker of
        its own, so *broker* stays an explicit argument: a caller has to ask,
        which is the adoption's "explicit, never automatic" contract.

        The cache and the local book default to this engine's, so the common
        call is ``engine.adopt_venue_positions(broker=broker)``; the remaining
        arguments pass through unchanged (see the implementation for each
        guard's rationale). ``cache=`` accepts a stand-in for tests, exactly as
        the plain function always has.
        """
        outcome = _adopt_venue_positions_impl(
            broker=broker,
            local_positions=(
                local_positions
                if local_positions is not None
                else self._cache.all_positions()
            ),
            cache=cache if cache is not None else self._cache,
            unsettled_instruments=unsettled_instruments,
            known_instruments=known_instruments,
            last_read_at=last_read_at,
            now=now,
            adopt=adopt,
            read=read,
        )
        # T7: an applied adoption is a durable event, not a silent book
        # rewrite — a restart must be able to see the venue truth was adopted.
        if outcome.applied:
            self._append(ReconciliationResult(
                drift_count=0,
                detail=f"venue_adoption applied adopted={outcome.adopted_count}",
            ))
        return outcome

    def cancel(
        self,
        order_id: OrderId,
        correlation_id: CorrelationId | None = None,
    ) -> Order:
        """Cancel an order and publish ``OrderCancelled`` on the bus.

        ``correlation_id`` (optional) is the cancel mutation's own
        idempotency key (N2): reserved before the venue dispatch, recorded
        on success, released on venue failure, replayed on duplicate
        retries. When omitted (e.g. the kill switch), no reservation is
        made and the previous behavior applies.

        M2: also release the idempotency reservation that was made for
        this order in ``_run_pipeline``. Without this, every cancelled
        order whose cid was reserved leaked a slot in the guard's
        ``_reserved`` set. The reservation is looked up via the
        ``_cid_for_order`` side-table populated by the pipeline; an
        order that never had a cid reserved (e.g. risk-rejected) is
        not in the table and the lookup is a no-op.
        """
        log.info("Cancelling order %s", order_id)
        # N2: reserve the cancel's own idempotency key first. A completed
        # key replays the cancelled Order — no second venue cancel. The
        # replay is answered from the guard alone, so a rebuilt engine
        # (restart with a durable guard) replays without the local cache.
        cid = correlation_id
        if self._guard is not None and cid is not None:
            dup = self._guard.check_and_reserve(
                cid, request_hash=_cancel_fingerprint(order_id),
            )
            if dup is not None:
                log.info("Idempotency replay for cancel correlation %s", cid)
                return dup.result
        try:
            order = self._cache.get_order(order_id.value)
            if order is None:
                raise OrderRejectedError(f"Order {order_id.value} not found")
            # Validate the transition against the entry snapshot so a terminal
            # order is refused before any venue call. The committed state is
            # re-derived from the LATEST cache below, because a fill can settle
            # the order while the venue cancel is in flight.
            order.transition_to(OrderStatus.CANCELLED)
            event_cid = cid or order.correlation_id
            # Wave C1: persist cancel intent before venue dispatch, and
            # gate on it like submit's dispatch intent: a failed write
            # stops here — venue untouched, OMS unchanged, and the
            # except below hands the reservation back for a retry.
            if not self._append(
                CancelRequested(order_id=order_id.value, correlation_id=event_cid)
            ):
                log.error(
                    "Cancel intent not durable; order not sent to venue for %s",
                    order_id,
                )
                raise RuntimeError("cancel_intent_not_durable")
            if _is_bracket_order(order):
                # A bracket is a composite at the venue: cancel the whole
                # super order (entry + protective legs) through the fill
                # source's super-order seam. Venue-first — if the venue
                # rejects, the OMS stays untouched and the error propagates.
                cancel = getattr(self._fill, "cancel_super_order", None)
                if not callable(cancel):
                    raise OrderRejectedError(
                        f"Order {order_id.value} is a bracket and the execution "
                        "source does not support super-order cancellation"
                    )
                cancel(order_id)
            else:
                # Plain live orders: the venue cancel goes through the fill
                # source BEFORE the OMS flips (N1, principal review). Without
                # this, DELETE /orders left the venue order working and the
                # "cancelled" order could still fill. Paper/simulated sources
                # expose a no-op cancel, so OMS-local semantics are unchanged
                # for them. On venue rejection the exception propagates and
                # the OMS cache stays at its pre-cancel status.
                cancel = getattr(self._fill, "cancel", None)
                if callable(cancel):
                    cancel(order_id)
        except Exception:
            # Any failure — unknown order, illegal transition, venue refusal
            # — frees the key for a genuinely new attempt. Never leave the
            # reservation stuck in "reserved".
            if self._guard is not None and cid is not None:
                self._guard.release(cid)
            raise
        event_cid = cid or order.correlation_id
        deferred: list = []
        final_order: Order | None
        # Re-derive the cancelled state from the LATEST cache under the per-order
        # lock, not the entry snapshot. A fill delivered during the venue call may
        # have partially filled or completed the order in between; writing the
        # pre-venue snapshot would silently drop it.
        with self._cache.order_lock(order_id):
            latest = self._cache.get_order(order_id.value)
            if latest is None:
                raise OrderRejectedError(f"Order {order_id.value} not found")
            if latest.status in _TERMINAL_STATUSES:
                # The venue settled the order (typically FILLED) while the cancel
                # was in flight. Do not project a false CANCELLED over the fill or
                # append a cancellation the durable log would contradict.
                final_order = latest
            else:
                cancelled = latest.transition_to(OrderStatus.CANCELLED)
                # The venue cancel already succeeded above, so the book mirrors
                # the venue's real state whether or not the ack persists — unlike
                # a fill, where an unpersistable event must not move the book.
                # Projecting CANCELLED first also keeps the fail-closed trip (on a
                # dropped ack) from re-dispatching a second venue cancel for the
                # order currently being committed.
                self._cache.update_order(cancelled)
                _cancelled_event = OrderCancelled(
                    order=cancelled, correlation_id=event_cid,
                )
                # Wave C1: persist the cancel ack, gated like the intent append.
                # A failed write raises (the kill switch trips in
                # _drain_deferred); publish is deferred until the order lock is
                # released so no observer sees a terminal state the log lacks.
                if self._durable_append_locked(
                    _cancelled_event, deferred, publish=True,
                ):
                    final_order = cancelled
                else:
                    final_order = None
        self._drain_deferred(deferred, exclude_order_id=order_id.value)
        if final_order is None:
            log.error("OrderCancelled not durable for %s", order_id)
            with self._cid_for_order_lock:
                _submit_cid = self._cid_for_order.pop(order_id, None)
            if self._guard is not None and _submit_cid is not None:
                self._guard.release(_submit_cid)
            if self._guard is not None and cid is not None:
                self._guard.release(cid)
            raise RuntimeError("order_cancelled_not_durable")
        # M2: release the idempotency reservation that was made for this order.
        # release() is idempotent, so it is safe even if the pipeline already
        # released the cid. Pop the side-table so the mapping doesn't outlive
        # the order.
        with self._cid_for_order_lock:
            submit_cid = self._cid_for_order.pop(order_id, None)
        if self._guard is not None and submit_cid is not None:
            self._guard.release(submit_cid)
        # N2: the cancel itself is a completed idempotent request. Record the
        # final order — including a terminal-fill-won one — so a retry of this
        # key replays it without a second venue dispatch.
        if self._guard is not None and cid is not None:
            self._guard.record_result(cid, final_order)
        return final_order

    def modify(self, order_id: OrderId, request: OrderRequest) -> Order:
        """Modify an open order — the third mutation on the canonical spine.

        The broker side is reached through the fill source (live sources
        forward to the venue; simulated/paper/replay are no-ops), then the
        modified fields are projected into the OMS so the cache and the
        venue agree — previously modifications went straight to the broker
        and silently desynced the engine cache.

        A halted kill switch refuses the modify at entry, submit-style
        (see the gate below), and the outcome append is gated: its
        failure raises rather than reporting a success a restart would
        revert. (Modify has no intent append — unlike cancel, whose
        intent write gates the venue dispatch.)

        H5: re-runs ``RiskManager.check()`` on the modified request
        *before* the broker-side dispatch. An order within limits at entry
        could be modified to exceed ``max_position_value``; without this
        guard the position can grow past the configured cap. The gate
        precedes the venue call so a request risk would deny is never
        sent to the broker (a post-hoc denial would desync the OMS from
        the venue for real money).
        """
        log.info("Modifying order %s", order_id)
        # Kill switch first, submit-style: checked before reserving the
        # idempotency key so a halted modify neither dispatches nor
        # leaks a reservation. (Cancel is deliberately NOT gated this
        # way — the trip path itself cancels through it.)
        _gate = self.orders_allowed()
        if not _gate.allowed:
            raise OrderRejectedError(
                f"Order {order_id.value}: {_gate.reason or 'orders_not_allowed'}"
            )
        # N2: reserve the modification's idempotency key (bound to the
        # request hash) first. A completed key replays the original
        # modified Order — no second venue dispatch; a key reused with a
        # different payload raises IdempotencyKeyReuseMismatch. The replay
        # is answered from the guard alone, so a rebuilt engine (restart
        # with a durable guard) replays without the local cache.
        cid = request.correlation_id
        if self._guard is not None and cid is not None:
            dup = self._guard.check_and_reserve(
                cid, request_hash=_request_fingerprint(
                    request, operation="modify", target=order_id.value,
                ),
            )
            if dup is not None:
                log.info("Idempotency replay for modify correlation %s", cid)
                return dup.result
        try:
            order = self._cache.get_order(order_id.value)
            if order is None:
                raise OrderRejectedError(f"Order {order_id.value} not found")
            if order.status in _TERMINAL_STATUSES:
                raise OrderRejectedError(
                    f"Order {order_id.value} is {order.status.value} and cannot be modified"
                )
            if request.quantity.value <= order.filled_quantity.value:
                raise OrderRejectedError(
                    f"Order {order_id.value}: modified quantity "
                    f"{request.quantity.value} must exceed already-filled "
                    f"quantity {order.filled_quantity.value}"
                )
            # A bracket modification must carry the full composite so the venue
            # dispatch reaches modify_super_order — never the plain endpoint.
            if _is_bracket_order(order) and not isinstance(request, BracketOrderRequest):
                raise OrderRejectedError(
                    f"Order {order_id.value} is a bracket: modification must carry "
                    "price, stop_loss_price, and target_price"
                )
            # H5: re-run risk on the modified request BEFORE the broker-side
            # dispatch. Rejecting after the venue accepted the modify would
            # leave the OMS rolled back while the venue already changed — a
            # real-money cache/venue desync. Risk first: a denied request
            # never reaches the broker (simulated/paper/replay sources' no-op
            # modify is moot when the request never gets that far).
            if self._risk is not None and not self._risk.check(
                request, exclude_order_id=order_id.value
            ):
                raise OrderRejectedError(
                    f"Order {order_id.value}: modified request rejected by risk check"
                )
            modify_fn = getattr(self._fill, "modify", None)
            if callable(modify_fn):
                modify_fn(order_id, request)
            event_cid = request.correlation_id or order.correlation_id
            deferred: list = []
            final_order: Order | None
            reconciliation: Decimal | None = None
            # Re-derive from the LATEST cache under the per-order lock. A fill
            # delivered during the venue modify must be preserved, and the new
            # quantity compared against fills actually received — not the entry
            # snapshot's zero.
            with self._cache.order_lock(order_id):
                latest = self._cache.get_order(order_id.value)
                if latest is None:
                    raise OrderRejectedError(f"Order {order_id.value} not found")
                if latest.status in _TERMINAL_STATUSES:
                    # A fill completed the order mid-modify; honour it. Do not
                    # resurrect a settled order with a larger quantity or publish
                    # a modification the log contradicts.
                    final_order = latest
                elif request.quantity.value < latest.filled_quantity.value:
                    # The venue accepted a quantity below fills already received —
                    # a state that cannot be projected without discarding real
                    # executions. Fail closed for reconciliation.
                    final_order = None
                    reconciliation = latest.filled_quantity.value
                else:
                    modified = replace(
                        latest,
                        order_type=request.order_type,
                        quantity=request.quantity,
                        price=request.price,
                        trigger_price=request.trigger_price,
                        time_in_force=request.time_in_force,
                        # Project product_type and side too: the venue modify
                        # payload carries both, and this runs only after the
                        # dispatch returned without raising, so it mirrors what
                        # the venue accepted.
                        product_type=request.product_type,
                        side=request.side,
                        stop_loss_price=request.stop_loss_price,
                        target_price=request.target_price,
                        trailing_jump=request.trailing_jump,
                    )
                    if modified.filled_quantity.value >= modified.quantity.value:
                        # Fills already reach the new total: the modification
                        # settles the order rather than leaving it working.
                        modified = modified.transition_to(
                            OrderStatus.FILLED,
                            filled_quantity=modified.filled_quantity,
                        )
                    _modified_event = OrderModified(
                        order=modified, correlation_id=event_cid,
                    )
                    # Persist before projecting; a failed write raises (the except
                    # below hands the reservation back) rather than reporting a
                    # success the log contradicts. Publish is deferred past the lock.
                    if self._durable_append_locked(
                        _modified_event, deferred, publish=True,
                    ):
                        self._cache.update_order(modified)
                        final_order = modified
                    else:
                        final_order = None
            self._drain_deferred(deferred)
            if reconciliation is not None:
                # Freeze for reconciliation, but do not cascade-cancel: the venue
                # state of an order it just resized below its fills is precisely
                # what we no longer trust, so dispatching another venue action
                # against it would widen the divergence, not resolve it. The book
                # keeps the fills it holds and the kill switch halts new work.
                if not self._kill_switch.active:
                    self.trip(
                        f"order modify below filled quantity: {order_id.value}",
                        cancel=None,
                    )
                raise RuntimeError(
                    f"order_modified_below_filled_needs_reconciliation: {order_id.value} "
                    f"accepted quantity {request.quantity.value} < filled "
                    f"{reconciliation} — cannot project without discarding fills",
                )
            if final_order is None:
                log.error("OrderModified not durable for %s", order_id)
                raise RuntimeError("order_modified_not_durable")
        except Exception:
            # Any failure — unknown order, terminal order, risk denial, venue
            # refusal, or an unreconcilable modification — frees the key for a
            # genuinely new attempt. Never leave the reservation stuck.
            if self._guard is not None and cid is not None:
                self._guard.release(cid)
            raise
        if self._guard is not None and cid is not None:
            self._guard.record_result(cid, final_order)
        return final_order

    @property
    def kill_switch(self) -> bool:
        """Whether the kill switch is active."""
        return self._kill_switch.active

    @kill_switch.setter
    def kill_switch(self, value: bool) -> None:
        """Activate or deactivate the kill switch.

        Delegates to the ``KillSwitch.active`` setter so the boot path
        (``kill_switch_default``) disables the risk master gate exactly
        as a trip does; deactivation clears only the event (see the
        setter's docstring for the deliberate re-arm step).
        """
        self._kill_switch.active = value

    @property
    def kill_switch_reason(self) -> str:
        """Why the session halted, or "" when it did not."""
        return self._kill_switch.reason

    def get_order(self, order_id: OrderId) -> Order | None:
        """Look up an order by ID."""
        return self._cache.get_order(order_id.value)

    def all_orders(self) -> list[Order]:
        """Return all cached orders."""
        return self._cache.all_orders()

    @property
    def feed_supervisor(self) -> FeedReady | None:
        """Feed readiness gate bound at construction (shared with MarketFeed in live boot)."""
        return self._feed_supervisor

    @property
    def cache(self) -> TradingCache:
        """Access the trading cache."""
        return self._cache


