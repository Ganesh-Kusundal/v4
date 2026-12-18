"""RxPY Subject-backed ReactiveBus.

Replaces v3's imperative EventBus with reactive streams.
Every message is an Observable emission.

R2: Internally partitioned into lanes (order, market, diagnostics, default)
so ``of_type()`` subscribers only receive their lane's events. Delivery is
still synchronous and sequential (all-lane Subject, then lane Subject, under
``ThreadSafeReactiveBus``'s lock): a slow subscriber delays every later
delivery on the same drain, including other lanes. What the partition buys
is routing isolation, not timing isolation - see ``publish()``.
The public API (publish, subscribe, of_type, stream, dispose) is unchanged.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from datetime import time
from typing import Any

import rx
import rx.core
from rx import operators as ops
from rx.disposable import CompositeDisposable
from rx.subject import Subject
from tradex_domain.constants import MAX_LOG_SIZE

log = logging.getLogger(__name__)
SubscriberType = str


def _ts(m: object) -> time | None:  # type: ignore[type-arg]
    """Extract a comparable timestamp from a message, if present."""
    return getattr(m, "timestamp", None)


#: ponytail: nested-delivery cap — a buggy subscriber that republishes forever
#: must fail visibly (like the old RecursionError), not hang the bus silently.
_MAX_NESTED_DELIVERIES = MAX_LOG_SIZE

# ---------------------------------------------------------------------------
# R2: Lane classification
# ---------------------------------------------------------------------------

#: Lane names for the internal bus partition.
_LANE_ORDER = "order"
_LANE_MARKET = "market"
_LANE_DIAGNOSTICS = "diagnostics"
_LANE_DEFAULT = "default"

#: Event class names routed to each lane. Built from tradex_domain.events.
#: ``PlaceOrderCommand`` is deliberately ABSENT (AC-22). It used to be listed
#: here, which put it on the order lane and made the bus a public door to the
#: venue. An order-intake message has no reason to be routable at all now that
#: ``ExecutionEngine.submit()`` is the only path to the venue: a stray command
#: is now inert by construction (nothing subscribes to it) *and* falls to the
#: default lane, so it cannot masquerade as an order-lane event to a
#: consumer watching that lane.
_ORDER_EVENT_NAMES: frozenset[str] = frozenset({
    "OrderPlaced", "OrderFilled", "OrderRejected",
    "OrderCancelled", "OrderModified",
})
_MARKET_TYPE_NAMES: frozenset[str] = frozenset({
    "Quote", "Depth", "Candle", "Bar", "Tick", "StaleFeed",
    "OHLC", "MarketData",
})
_DIAGNOSTIC_EVENT_NAMES: frozenset[str] = frozenset({
    "ErrorOccurred",
})


def _lane_for(subject: object) -> str:
    """Map an event (instance) or event type (class) to its bus lane.

    Names (not isinstance) keep this module free of a ``tradex_domain``
    import; unknown names fall back to the default lane.
    """
    name = subject.__name__ if isinstance(subject, type) else type(subject).__name__
    if name in _ORDER_EVENT_NAMES:
        return _LANE_ORDER
    if name in _MARKET_TYPE_NAMES:
        return _LANE_MARKET
    if name in _DIAGNOSTIC_EVENT_NAMES:
        return _LANE_DIAGNOSTICS
    return _LANE_DEFAULT


class _IsolatedObserver:
    """Pass-through Observer whose ``on_next`` is pre-wrapped by the bus.

    Installed by :meth:`ReactiveBus._safe_observable` at the outermost edge
    of a published observable. Everything except ``on_next`` is forwarded
    verbatim, so rx 3.2's ``AutoDetachObserver`` still sees the original
    handlers and keeps its own auto-dispose semantics intact — only the
    ``on_next`` call gains a try/except from the bus's ``_isolate``.

    This is a delegate rather than an ``Observer`` subclass so no private
    rx attribute (``is_stopped`` and friends) is shadowed: ``fail()`` and
    ``dispose()`` invoked on this proxy keep working.
    """

    __slots__ = ("_target", "_safe_on_next")

    def __init__(self, target: Any, isolate: Callable[[Any], Any]) -> None:
        self._target = target
        # Wrapped once at subscribe time, not per message: this sits on the
        # hot delivery path and the bus is throughput-benchmarked.
        self._safe_on_next = isolate(self._deliver)

    def _deliver(self, value: Any) -> None:
        self._target.on_next(value)

    def on_next(self, value: Any) -> None:
        self._safe_on_next(value)

    def on_error(self, error: Any) -> None:
        self._target.on_error(error)

    def on_completed(self) -> None:
        self._target.on_completed()

    def fail(self, exn: Any) -> bool:
        return self._target.fail(exn)

    def dispose(self) -> None:
        dispose = getattr(self._target, "dispose", None)
        if dispose is not None:
            dispose()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class ReactiveBus:
    """RxPY Subject-backed message bus.

    R2: internally partitioned into lanes. Each lane has its own Subject
    so ``of_type(X)`` subscribers only receive events from X's lane —
    a slow market-data consumer DOES delay order-pipeline delivery on
    the same drain (sequential delivery; Increment 3c corrected the
    earlier 'cannot block' overclaim).
    ``stream()`` and plain ``subscribe()`` still see every event via the
    shared all-lane Subject.
    """

    def __init__(
        self,
        message_log: list[Any] | None = None,
        metrics: Any | None = None,
        on_overflow: Callable[[str], None] | None = None,
    ) -> None:
        #: R2: all-lane Subject — ``stream()`` and ``subscribe()`` listen here.
        self._subject: Subject = Subject()
        #: R2: per-lane Subjects for isolated ``of_type()`` delivery.
        self._lane_subjects: dict[str, Subject] = {
            _LANE_ORDER: Subject(),
            _LANE_MARKET: Subject(),
            _LANE_DIAGNOSTICS: Subject(),
            _LANE_DEFAULT: Subject(),
        }
        self._log: list[Any] | None = message_log
        self._disposables: CompositeDisposable = CompositeDisposable()
        self._metrics = metrics
        self._pending: deque[Any] = deque()
        self._draining = False
        #: Callbacks scheduled via :meth:`defer_after_drain` while a drain is
        #: active; executed FIFO right after ``_draining`` clears (and before
        #: the outermost ``publish()`` returns).
        self._post_drain: deque[Callable[[], None]] = deque()
        self._running_post_drain = False
        #: Task 20 item 5: publish-time overflow drops report the
        #: drain-exceeded log/metric once per episode, not per message.
        self._overflow_reported = False
        #: ponytail: per-subscriber max_queue_size / on_backpressure are
        #: now wired (C5). Each subscription that opts in via
        #: max_queue_size gets a per-subscriber remaining-capacity
        #: counter; the wrapped on_next decrements it, drops with a
        #: counter + on_backpressure call when it reaches zero. No
        #: separate queue — the bus is synchronous, so the gate is
        #: a delivery guard, not a buffer.
        self._subscriber_remaining: dict[int, int] = {}
        self._subscriber_backpressure: dict[int, Callable[[str], None]] = {}
        self._subscriber_type: dict[int, str] = {}
        #: Lock guarding gating-state dicts (subscribe/unsubscribe/dispose).
        self._overflow_callback: Callable[[str], None] | None = on_overflow
        #: Overflow episodes owed to the callback: edge-triggered (one
        #: entry per episode, however many drops), fired when the drain
        #: settles so the callback may itself publish without being
        #: dropped back into the at-cap queue. See :meth:`publish`.
        self._pending_overflow_notifications: list[str] = []
        self._state_lock: threading.RLock = threading.RLock()
        #: Disposables created by ``_safe_observable`` subscribers, tracked so
        #: they can be disposed on bus teardown (memory + on_completed).
        self._safe_disposables: set[Any] = set()
        #: M3: guard flag — ``publish()`` after ``dispose()`` raises
        #: ``RuntimeError`` instead of silently enqueuing to a completed
        #: Subject. Default False; flipped to True by ``dispose()``.
        self._disposed = False

    def set_message_log(self, log: Any) -> None:
        """Install an alternative message log (e.g. a bounded deque).

        Declared seam for :class:`ThreadSafeReactiveBus` — replaces the former
        ``wrapper._bus._log = ...`` private-attribute poke [REF-5].
        """
        self._log = log

    def set_overflow_callback(
        self, callback: Callable[[str], None] | None
    ) -> None:
        """Register (or clear, with ``None``) the overflow callback.

        Declared seam for :class:`ExecutionEngine` (fail-closed halt) and
        :class:`ThreadSafeReactiveBus` plumbing. The callback receives a
        short reason string, fires exactly once per overflow episode on
        both overflow paths of :meth:`publish`, after the saturated drain
        settles, and is isolated: a raising callback is logged and never
        breaks delivery. ``None`` (the default) restores the legacy
        counted fail-open behaviour exactly.
        """
        self._overflow_callback = callback

    def _queue_overflow_notification(self) -> None:
        """Record one overflow episode for the callback (edge-triggered).

        Called only where ``_overflow_reported`` flips False->True (or the
        drain-exceeded path first fires), so a burst of drops queues one
        notification, not one per drop.
        """
        if self._overflow_callback is not None:
            self._pending_overflow_notifications.append(
                f"bus_overflow: pending queue at cap "
                f"{_MAX_NESTED_DELIVERIES} during drain; nested publishes dropped"
            )

    def defer_after_drain(self, callback: Callable[[], None]) -> bool:
        """Schedule *callback* to run immediately after the active drain clears.

        Returns ``True`` when a drain is currently active and *callback* was
        queued (FIFO, executed before the outermost :meth:`publish` returns and,
        under :class:`ThreadSafeReactiveBus`, while its lock is still held).
        Returns ``False`` when no drain is active so callers run inline.
        """
        if not self._draining:
            return False
        self._post_drain.append(callback)
        return True

    def _run_post_drain(self) -> None:
        """Run queued post-drain callbacks FIFO at the outermost boundary."""
        if self._running_post_drain or not self._post_drain:
            return
        self._running_post_drain = True
        try:
            while self._post_drain:
                callback = self._post_drain.popleft()
                try:
                    callback()
                except Exception:  # noqa: BLE001 – match overflow callback isolation
                    log.exception("Bus post-drain callback failed")
        finally:
            self._running_post_drain = False

    def _fire_overflow_notifications(self) -> None:
        """Invoke the overflow callback once per queued episode.

        Runs after ``_draining`` is cleared, so a callback that publishes
        (the engine's ``ErrorOccurred``) starts a fresh drain instead of
        being dropped into the just-saturated queue. Exceptions are
        isolated and logged — the callback must never break delivery.
        """
        while self._pending_overflow_notifications:
            reason = self._pending_overflow_notifications.pop(0)
            callback = self._overflow_callback
            if callback is None:
                continue
            try:
                callback(reason)
            except Exception:  # noqa: BLE001 – callback must not break delivery
                log.exception("Bus overflow callback failed")

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------

    def publish(self, message: object) -> None:
        """Publish a message to all subscribers.

        Delivery is synchronous and latency-neutral: a nested ``publish()``
        made from inside a subscriber is enqueued and drained by the outermost
        ``publish()`` before it returns, so stream order is always causal
        (matching the message log) and effects are visible before ``publish``
        returns.

        R2: each message is dispatched to both the all-lane Subject (for
        ``stream()`` / plain ``subscribe()`` consumers) and its lane-specific
        Subject (for ``of_type()`` consumers), sequentially, under the
        caller's lock when wrapped in ``ThreadSafeReactiveBus``. Lane
        Subjects isolate *routing* only: a slow market consumer DOES delay
        order delivery on the same drain (the drain is sequential; the
        earlier "cannot block" wording overstated this - corrected in
        Increment 3c). Below the nested cap, nested publishes are enqueued
        and delivered in order. At the cap, excess nested publishes are
        dropped with the ``bus.messages.dropped`` counter, a
        ``bus.drain.exceeded`` counter, and a critical log once per overflow
        episode.

        Inc3 fail-closed hook: ``publish()`` itself NEVER raises on
        overflow (handlers publish nested from inside delivery — raising
        would break them). Instead a registered overflow callback (see
        :meth:`set_overflow_callback`; default ``None`` = the legacy
        counted fail-open above, unchanged) is invoked exactly once per
        overflow episode — edge-triggered by the same
        ``_overflow_reported`` latch that gates the critical log, on both
        the publish-time drop path and the drain-exceeded path — after
        the saturated drain settles, so the callback may itself publish.
        Callback exceptions are isolated and logged; they never break
        delivery. The execution engine binds this hook at construction to
        trip its kill switch (halt new exposure, cancel working orders
        through the existing trip path) and publish ``ErrorOccurred``.

        Single-threaded only: the drain state (``_pending``/``_draining``) is
        not locked. Publish from one thread, or wrap the bus in
        ``ThreadSafeReactiveBus`` for concurrent publishers.

        M3: a ``publish()`` after ``dispose()`` raises ``RuntimeError``
        instead of silently dropping the message. Subscribers on a
        disposed bus are torn down; new messages have nowhere to go.
        """
        if self._disposed:
            raise RuntimeError(
                "ReactiveBus.publish: cannot publish on a disposed bus"
            )
        # Task 20 item 5: enforce the nested cap HERE, before appending.
        # The drain-loop check alone never ran while a handler looped
        # publishing — ``_pending`` grew unboundedly inside that one
        # invocation. Drop semantics match the drain path: dropped
        # counter per message, drain.exceeded + critical log once per
        # overflow episode.
        if self._draining and len(self._pending) >= _MAX_NESTED_DELIVERIES:
            if self._metrics is not None:
                self._metrics.counter("bus.messages.dropped").inc()
                if not self._overflow_reported:
                    self._metrics.counter("bus.drain.exceeded").inc()
            if not self._overflow_reported:
                log.critical(
                    "Bus pending queue at cap %d during drain; dropping nested publish",
                    _MAX_NESTED_DELIVERIES,
                )
                self._queue_overflow_notification()
            self._overflow_reported = True
            return
        if self._log is not None:
            self._log.append(message)
        self._pending.append(message)
        if self._draining:
            return
        self._draining = True
        try:
            delivered = 0
            while self._pending:
                delivered += 1
                if delivered > _MAX_NESTED_DELIVERIES:
                    log.critical(
                        "Bus drain exceeded %d nested deliveries; dropping backlog",
                        _MAX_NESTED_DELIVERIES,
                    )
                    if not self._overflow_reported:
                        self._queue_overflow_notification()
                        self._overflow_reported = True
                    if self._metrics is not None:
                        # C5: one clean increment per overflow, not the
                        # opaque formula from the previous implementation.
                        self._metrics.counter("bus.drain.exceeded").inc()
                        dropped = len(self._pending)
                        self._metrics.counter("bus.messages.dropped").inc(dropped)
                    self._pending.clear()
                    break
                msg = self._pending.popleft()
                try:
                    # R2: dispatch to all-lane Subject first (stream/subscribe),
                    # then to the lane-specific Subject (of_type).
                    self._subject.on_next(msg)
                    lane = _lane_for(msg)
                    self._lane_subjects[lane].on_next(msg)
                except Exception as exc:
                    log.error("Bus publish error: %s", exc)
                if self._metrics is not None:
                    self._metrics.counter("bus.messages.published").inc()
        finally:
            self._draining = False
            self._overflow_reported = False
        # Inc3: fire queued overflow episodes only after the drain has
        # settled (and outside the loop above), so a callback that
        # publishes starts a fresh drain rather than being dropped into
        # the at-cap queue — and never raises back into the handler whose
        # nested publish overflowed.
        self._fire_overflow_notifications()
        self._run_post_drain()

    # ------------------------------------------------------------------
    # Subscribing
    # ------------------------------------------------------------------

    def of_type(
        self,
        msg_type: type,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> rx.Observable:
        """Typed stream — only messages of the given type.

        R2: routes to the lane-specific Subject for the requested type,
        providing isolation between lanes. Unknown types fall back to the
        all-lane Subject so backward compatibility is preserved.

        CRITICAL: the returned Observable is built with :meth:`_safe_observable`
        so that EVERY subscriber's ``on_next`` is routed through ``_isolate``,
        exactly like :meth:`subscribe`. Callers subscribe by calling
        ``.subscribe()`` on the returned Observable, bypassing
        :meth:`subscribe` entirely, and rx 3.2's ``AutoDetachObserver.on_next``
        does NOT catch exceptions. Without this wrap, one raising ``of_type``
        handler escapes ``publish()`` and is never disposed, permanently
        starving every sibling observer on the same Subject. The engine
        (``engine.py:285/295/304``) and the durable fill store
        (``sqlite_store.py:587``) both subscribe this way.

        ``on_subscriber_error`` is the money-path opt-out of *silent* isolation:
        the hook receives each ``on_next`` exception (non-terminally, so the
        subscription and its siblings survive) instead of the error existing
        only as a log line. Chosen over ``isolate=False`` routing to
        ``on_error``: rx ``on_error`` is terminal and would dispose the
        engine's fill subscription after the first refused fill.
        """
        lane = _lane_for(msg_type)
        subject = self._lane_subjects.get(lane)
        if subject is not None and lane != _LANE_DEFAULT:
            return self._safe_observable(
                subject.pipe(ops.filter(lambda m: isinstance(m, msg_type))),
                on_subscriber_error=on_subscriber_error,
            )
        # Default lane or unknown type: use the all-lane Subject so
        # subscribers to non-domain types still work.
        return self._safe_observable(
            self._subject.pipe(ops.filter(lambda m: isinstance(m, msg_type))),
            on_subscriber_error=on_subscriber_error,
        )

    def stream(
        self,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> rx.Observable:
        """Raw Observable of ALL messages."""
        return self._safe_observable(self._subject, on_subscriber_error=on_subscriber_error)

    def _safe_observable(
        self,
        source: rx.Observable,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> rx.Observable:
        """Wrap *source* so that every subscriber is error-isolated.

        Isolation is applied by wrapping the *inbound observer* rather than
        the source chain: ``_subscribe_core`` hands downstream a
        :class:`_IsolatedObserver` whose ``on_next`` is already
        ``_isolate``-wrapped. This is entry-point agnostic, so the callback
        form (``obs.subscribe(fn)``), the Observer form
        (``obs.subscribe(observer)``) and any operator pipelined via
        ``obs.pipe(...)`` are all protected, and nothing upstream can raise
        out of ``publish()``.

        The lane/type filter stays *inside* ``source``, and the operator
        chain is not re-``share()``d, so a second ``of_type(X)`` subscriber
        cannot have its handler mangled by the first one's isolation.

        With ``on_subscriber_error``, a raising ``on_next`` is still isolated
        from siblings but is also reported to the hook (see :meth:`_isolate`).
        """
        if on_subscriber_error is None:
            isolate = self._isolate
        else:

            def isolate(fn: Any) -> Any:
                return self._isolate(fn, on_subscriber_error)

        def subscribe_core(observer: Any, scheduler: Any = None) -> Any:
            # Dispatch through the *source's own* _subscribe_core: Subject
            # overrides it to register the observer, and the Observable
            # base-class version would silently register nothing.
            # ``_IsolatedObserver`` is a structural (duck-typed) delegate, not
            # an rx ``Observer`` subclass — subclassing would shadow rx's
            # private attrs (see its docstring) — so it satisfies the hook by
            # shape, not by type. The ``Any`` annotation marks that genuinely
            # dynamic boundary; the rest of the closure is untyped to match.
            wrapped: Any = _IsolatedObserver(observer, isolate)
            disp = source._subscribe_core(  # noqa: SLF001 – rx has no public hook
                wrapped, scheduler
            )
            # Track the disposable so bus.dispose() can tear it down and
            # avoid leaking _safe_observable subscribers.
            self._safe_disposables.add(disp)

            class _TrackedDisposable:
                __slots__ = ("_inner", "_safe_disposables")

                def __init__(self, inner: Any, safe_disposables: set[Any]) -> None:
                    self._inner = inner
                    self._safe_disposables = safe_disposables

                def dispose(self) -> None:
                    try:
                        self._inner.dispose()
                    finally:
                        self._safe_disposables.discard(self._inner)

                def __getattr__(self, name: str) -> Any:
                    return getattr(self._inner, name)

            return _TrackedDisposable(disp, self._safe_disposables)

        return rx.core.Observable(subscribe_core)

    def subscribe(
        self,
        on_next: Any = None,
        on_error: Any = None,
        on_completed: Any = None,
        max_queue_size: int | None = None,
        on_backpressure: Callable[[SubscriberType], None] | None = None,
        subscriber_type: SubscriberType | None = None,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> Any:
        """Subscribe and track the disposable for cleanup on dispose().

        ``max_queue_size`` and ``on_backpressure`` are now wired (C5).
        When ``max_queue_size`` is set, the subscription receives at
        most that many messages cumulatively; on overflow,
        ``on_backpressure`` is called and the dropped message is
        counted under ``bus.messages.dropped``. A subscription
        without ``max_queue_size`` is unchanged.

        ``on_subscriber_error``, when given, receives each ``on_next``
        exception (non-terminally) in addition to the log/metrics reporting;
        without it the default silent isolation is unchanged.
        """
        gating_key: int | None = None
        if on_next is not None:
            on_next = self._isolate(on_next, on_subscriber_error)
            if max_queue_size is not None:
                gating_key = id(on_next)
                on_next = self._gate(
                    on_next,
                    max_queue_size,
                    on_backpressure,
                    subscriber_type,
                    key=gating_key,
                )
        d = self._subject.subscribe(
            on_next=on_next, on_error=on_error, on_completed=on_completed,
        )

        # Wrap the disposable so per-subscriber gating state is cleared on
        # unsubscribe/dispose (prevents unbounded memory growth).
        if gating_key is not None:
            inner = d

            class _GatedDisposable:
                __slots__ = ("_inner", "_key", "_bus", "_disposed")

                def __init__(self, inner: Any, key: int, bus: Any) -> None:
                    self._inner = inner
                    self._key = key
                    self._bus = bus
                    self._disposed = False

                def dispose(self) -> None:
                    if self._disposed:
                        return
                    self._disposed = True
                    try:
                        self._inner.dispose()
                    finally:
                        self._bus._clear_gating_state(self._key)

                def __getattr__(self, name: str) -> Any:
                    return getattr(self._inner, name)

            d = _GatedDisposable(inner, gating_key, self)  # type: ignore[assignment]

        self._disposables.add(d)
        return d

    def _gate(
        self,
        on_next: Callable[[object], None],
        max_queue_size: int,
        on_backpressure: Callable[[SubscriberType], None] | None,
        subscriber_type: SubscriberType | None,
        key: int | None = None,
    ) -> Callable[[object], None]:
        """Wrap ``on_next`` with a remaining-capacity guard (C5).

        Maintains a counter on ``self._subscriber_remaining`` keyed by
        id(on_next). When the counter reaches 0, the message is
        dropped, the dropped-message counter is incremented, and
        ``on_backpressure`` is called (once per drop).
        """
        if key is None:
            key = id(on_next)
        with self._state_lock:
            self._subscriber_remaining[key] = int(max_queue_size)
            self._subscriber_backpressure[key] = on_backpressure  # type: ignore[assignment]
            self._subscriber_type[key] = subscriber_type or ""

        def gated(value: object) -> None:
            with self._state_lock:
                remaining = self._subscriber_remaining.get(key, 0)
            if remaining <= 0:
                if self._metrics is not None:
                    self._metrics.counter("bus.messages.dropped").inc()
                cb = self._subscriber_backpressure.get(key)
                if cb is not None:
                    try:
                        cb(self._subscriber_type.get(key, ""))
                    except Exception as exc:  # noqa: BLE001
                        log.warning("on_backpressure callback failed: %s", exc)
                return
            with self._state_lock:
                self._subscriber_remaining[key] = remaining - 1
            on_next(value)

        return gated

    def _clear_gating_state(self, key: int) -> None:
        with self._state_lock:
            self._subscriber_remaining.pop(key, None)
            self._subscriber_backpressure.pop(key, None)
            self._subscriber_type.pop(key, None)

    def _isolate(
        self,
        on_next: Any,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> Any:
        """Wrap ``on_next`` so errors don't propagate to other subscribers.

        A failure is logged with its traceback and counted; when an
        ``on_subscriber_error`` hook is supplied it also receives the
        exception (non-terminally — the subscription stays alive for later
        messages). A failing hook is logged and swallowed for the same
        sibling-protection reason.
        """

        def safe(value: object) -> None:
            try:
                on_next(value)
            except Exception as exc:  # noqa: BLE001 – subscriber isolation
                log.exception("Subscriber error: %s", exc)
                if self._metrics is not None:
                    self._metrics.counter("bus.messages.subscriber_errors").inc()
                if on_subscriber_error is not None:
                    try:
                        on_subscriber_error(exc)
                    except Exception:  # noqa: BLE001 – hook must not break delivery
                        log.exception("on_subscriber_error hook failed")

        return safe

    # ------------------------------------------------------------------
    # Replay / historical
    # ------------------------------------------------------------------

    def replay(
        self,
        start: Any | None = None,
        end: Any | None = None,
    ) -> rx.Observable:
        """Replay logged messages as an Observable sequence."""
        if not self._log:
            return rx.empty()
        iterable = self._log
        return (
            rx.from_iterable(iterable)
            .pipe(
                ops.filter(
                    lambda m: (
                        (start is None or _ts(m) >= start)
                        and (end is None or _ts(m) <= end)
                    ),
                ),
            )
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def dispose(self) -> None:
        """Clean teardown — dispose all subscriptions.

        M3: ``dispose()`` is idempotent. The ``_disposed`` guard is set
        before teardown so a concurrent ``publish()`` from another
        thread surfaces ``RuntimeError`` rather than silently enqueuing
        into a torn-down bus.

        R2: completes all lane Subjects in addition to the all-lane Subject.
        """
        if self._disposed:
            return
        self._disposed = True
        # Complete subjects first so subscribers receive on_completed.
        try:
            self._subject.on_completed()
        except Exception:  # pragma: no cover – defensive
            pass
        for subject in self._lane_subjects.values():
            try:
                subject.on_completed()
            except Exception:  # pragma: no cover – defensive
                pass
        # Then tear down disposables.
        self._disposables.dispose()
        for disp in list(self._safe_disposables):
            try:
                disp.dispose()
            except Exception:  # pragma: no cover – defensive
                pass
        self._safe_disposables.clear()
        with self._state_lock:
            self._subscriber_remaining.clear()
            self._subscriber_backpressure.clear()
            self._subscriber_type.clear()
        self._pending.clear()
        self._pending_overflow_notifications.clear()
        self._post_drain.clear()
