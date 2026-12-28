"""Automatic reconciliation: drift reporting that *adopts* the venue's positions.

``ExecutionEngine.reconcile`` is side-effect free by design — it compares the local
book to the venue's and returns :class:`DriftItem`\\ s, and the caller decides what
to do. That is correct for a report, and it is why nothing ever fixed the book: a
strategy that filled at the venue while the local book lagged stayed wrong
forever, because the only object that knew the answer was the drift item nobody
acted on. The venue's figures were compared and discarded.

:class:`ReconciliationMonitor` closes that loop. It owns a bounded daemon thread —
the same lifecycle :class:`~tradex_runtime.feed_monitor.FeedStaleMonitor` uses —
that reconciles on a timer, reports drift exactly as before, and additionally
*adopts* the venue's positions into the book when it is safe to.

The adoption is the new behaviour and it is the dangerous one, so it is gated by
the venue-read contract (:class:`~tradex_execution.reconciliation.VenueRead` and
friends, surfaced through :mod:`tradex_interfaces.safety`):

* **A failed read never adopts.** ``broker.get_positions()`` raising produces a
  *failed* :class:`VenueRead`, and a failed read carries no positions at all, so
  adopting from it is not expressible. The monitor counts the failure and moves
  on; the book is untouched.
* **A partial read never adopts.** A venue that answers with gaps is refused
  rather than interpreted, because the unread instruments would be read as flat —
  which is the corruption this monitor exists to prevent.
* **A stale read never adopts.** The monitor keeps the stamp of its last
  successful read and refuses one that arrives older, so a retried snapshot that
  lands out of order cannot move the book backwards.
* **An unsettled fill is never adopted over.** An instrument the book believes is
  mid-flight is skipped, because the venue's snapshot cannot yet have seen the
  fill and adopting would undo it — silently, while logging a "correction".

Why this module owns both the seam and the timer (T19b)
--------------------------------------------------------
``tradex_runtime`` may not import ``tradex_interfaces`` (``tests/test_import_boundaries.py``
pins it), so the seam builder — which needs only
:mod:`tradex_execution.reconciliation` and the standard library — lives here
beside the timer rather than in ``tradex_interfaces.safety`` (which re-exports
it for its existing import surface). Since REF-12/REF-13 the adoption logic
itself — the read, the plan, the refusal, the write — lives in
:mod:`tradex_execution.reconciliation` and is exposed as
:meth:`tradex_execution.engine.ExecutionEngine.adopt_venue_positions`; the
seam builder hands this module callables that prefer that engine entry.
Nothing is duplicated: the same adoption path the monitor calls is the one
the HTTP surface calls for a dry-run, so a "what would change" shown to an
operator and a change written by the timer cannot disagree.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tradex_domain.constants import RECONCILIATION_INTERVAL
from tradex_domain.ports import Clock
from tradex_execution.reconciliation import (
    REFUSAL_UNSETTLED_GUARD_UNAVAILABLE,
    AdoptionOutcome,
    VenueAdoption,
    VenueRead,
    adopt_venue_positions,
    position_instrument_id,
    read_venue_positions,
    unsettled_local_instruments,
)
from tradex_observability.metrics import METRIC_ADOPTED as _METRIC_ADOPTED
from tradex_observability.metrics import METRIC_CLEARED as _METRIC_CLEARED
from tradex_observability.metrics import METRIC_LAST_ADOPTED as _METRIC_LAST_ADOPTED
from tradex_observability.metrics import METRIC_READ_FAILED as _METRIC_READ_FAILED
from tradex_observability.metrics import METRIC_REFUSED as _METRIC_REFUSED
from tradex_observability.metrics import METRIC_SKIPPED as _METRIC_SKIPPED

log = logging.getLogger(__name__)
_UNLOGGED = object()

#: Reconcile this often. The venue's own position stream pushes updates, so this
#: poll is the *correction* path, not the delivery path: it exists to catch the
#: drift a missed push left behind. Twice a minute is fast enough that a fill the
#: book missed is corrected within one bar, and slow enough that it does not
#: interrogate the venue's rate-limited positions endpoint on every tick.
RECONCILIATION_INTERVAL_SECONDS = RECONCILIATION_INTERVAL

#: Metrics emitted per poll. The drift counter follows the existing convention
#: (``reconciliation_drift_total.<severity>.<kind>`` in
#: ``deploy/prometheus-rules.yml``) and is emitted by the injected adopter, which
#: is the same code path the safety route reports from. The adoption metrics are
#: new with this module.
#:
#: REF-13: the names are imported from :mod:`tradex_observability.metrics`, the
#: single canonical home (a metric name is a wire contract with Prometheus, not
#: a code dependency). ``tradex_runtime`` may import ``tradex_observability``
#: (allowed by ``tests/test_import_boundaries.py``); the underscore aliases keep
#: this module's private surface unchanged for the tests that pin the names.


class ReconciliationMonitor:
    """Owns the periodic reconcile-and-adopt poll for one trading session.

    The monitor holds three injected seams and no domain knowledge of its own:

    ``reconcile``
        Runs the drift comparison and returns the drift items. Usually bound to
        ``engine.reconcile``. Never called when omitted.
    ``adopt``
        The adoption itself: reads the venue, refuses a bad read, derives the
        plan, applies it to the cache and returns an outcome describing what
        changed. Bound by the composition root
        (:func:`tradex_interfaces.safety.build_reconciliation_monitor_seams`) to
        :meth:`tradex_execution.engine.ExecutionEngine.adopt_venue_positions` —
        the same path the safety route calls for a dry-run, so an operator's
        "what would change" and the timer's change are the same code path.
    ``metrics``
        Optional ``MetricsRegistry``.

    Both seams are wrapped so a monitor can never die from them, and the two are
    called in one order on every poll: reconcile first (the book's own state is
    the input), then adopt (the correction). The adoption is *also* the thing that
    reports drift now, because an adoption that found nothing to change is the
    strongest possible reading of "no drift".
    """

    def __init__(
        self,
        *,
        reconcile: Callable[[], Sequence[Any]] | None = None,
        adopt: Callable[[], Any] | None = None,
        metrics: Any | None = None,
        interval_seconds: float = RECONCILIATION_INTERVAL_SECONDS,
        clock: Callable[[], datetime] | Clock | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self._reconcile_fn = reconcile
        self._adopt_fn = adopt
        self._metrics = metrics
        self._interval = float(interval_seconds)
        # W3C T5: a Clock port (now() -> datetime) is accepted alongside the
        # legacy zero-arg callable; both normalise to a zero-arg now-fn.
        if isinstance(clock, Clock):
            self._clock: Callable[[], datetime] = clock.now
        else:
            self._clock = clock or (lambda: datetime.now(UTC))
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        #: The drift items from the most recent reconciliation, so a caller can
        #: state what was found rather than merely that the poll ran.
        self._last_drifts: tuple[Any, ...] = ()
        #: The last adoption outcome. ``None`` means no adopter was given.
        self._last_adoption: Any | None = None
        #: When the most recent poll ran, per the injected clock (W3C T5).
        #: ``None`` until the first poll. The safety surface's "last checked
        #: at" reads this rather than a wall-clock stamp taken elsewhere.
        self._last_checked_at: datetime | None = None
        #: Signature of the outcome whose adoption verdict was last logged.
        #: Identical consecutive outcomes (the 30s "no changes" poll) are not
        #: re-logged; any change to the verdict/plan logs again.
        self._last_adoption_log_signature: Any = _UNLOGGED

    # -- lifecycle ----------------------------------------------------------

    @property
    def running(self) -> bool:
        """Whether the polling thread is currently alive."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def interval_seconds(self) -> float:
        """The configured poll period."""
        return self._interval

    def start(self) -> None:
        """Start the poll loop. Idempotent — never spawns a second timer.

        The guard is ``self._thread`` being live, not merely non-``None``: a dead
        thread is still an object, and a monitor whose thread died on an unhandled
        error must be restartable rather than refused by its own corpse. Guards on
        ``self.running`` instead would leave a crashed monitor unrestartable for
        the rest of the session.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            thread = threading.Thread(
                target=self._run,
                name="reconciliation-monitor",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        """Signal the poll loop to exit and join it. Idempotent.

        Clears :attr:`_thread` under the lock *before* joining, so a concurrent
        ``start()`` sees a dead monitor as stopped rather than as a live thread to
        be refused by, and the join cannot deadlock with it.
        """
        with self._lock:
            thread = self._thread
            self._thread = None
            self._stop.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_seconds)
            if thread.is_alive():  # pragma: no cover - defensive
                log.warning(
                    "reconciliation monitor did not stop within %.1fs",
                    timeout_seconds,
                )

    def __enter__(self) -> ReconciliationMonitor:
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.stop()

    # -- introspection -------------------------------------------------------

    @property
    def last_drifts(self) -> tuple[Any, ...]:
        """The drift items from the most recent reconciliation."""
        with self._lock:
            return self._last_drifts

    @property
    def last_adoption(self) -> Any | None:
        """The most recent adoption outcome, or ``None`` if it never adopted."""
        with self._lock:
            return self._last_adoption

    @property
    def last_checked_at(self) -> datetime | None:
        """When the most recent poll ran, per the injected clock (W3C T5)."""
        with self._lock:
            return self._last_checked_at

    @property
    def adopted_count(self) -> int:
        """Instruments the last adoption actually wrote.

        Reads the outcome's own ``adopted_count`` rather than the ``applied`` flag:
        a refused adoption is still an adoption an operator needs the size of. A
        missing outcome or a missing attribute is 0, never a raise.
        """
        with self._lock:
            adoption = self._last_adoption
        if adoption is None:
            # No adoption has run yet, or the seam raised: the count is 0 rather
            # than a raise, because a gauge that explodes is worse than an absent one.
            return 0
        try:
            return int(getattr(adoption, "adopted_count", 0))
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return 0

    # -- polling -------------------------------------------------------------

    def poll_once(self) -> tuple[tuple[Any, ...], Any | None]:
        """Run one bounded reconciliation; return the drift items and the adoption.

        Never raises. This is the single load-bearing method: it is what the owned
        thread calls, what a test drives, and what a caller can invoke directly to
        reconcile on demand. Every failure path degrades to a logged warning and a
        returned empty result rather than an exception, because a monitor that dies
        is a monitor that stopped reconciling — the opposite of the safe direction.
        """
        drifts = self._reconcile()
        adoption = self._adopt() if self._adopt_fn is not None else None
        self._publish_metrics(drifts, adoption)
        with self._lock:
            self._last_checked_at = self._clock()
        return drifts, adoption

    # -- internals -----------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.poll_once()
            except Exception:  # pragma: no cover - defensive belt
                log.exception("reconciliation monitor poll failed")

    def _reconcile(self) -> tuple[Any, ...]:
        """Run the drift comparison. Never raises."""
        reconcile = self._reconcile_fn
        if reconcile is None:
            with self._lock:
                self._last_drifts = ()
            return ()
        try:
            drifts = tuple(reconcile())
        except Exception:  # noqa: BLE001 - monitoring must not crash
            log.warning("reconciliation comparison failed", exc_info=True)
            with self._lock:
                self._last_drifts = ()
            return ()
        with self._lock:
            self._last_drifts = drifts
        return drifts

    def _adopt(self) -> Any:
        """Run the adoption seam, or record the failure. Never raises."""
        adopt = self._adopt_fn
        try:
            outcome = adopt()
        except Exception:  # noqa: BLE001 - monitoring must not crash
            log.warning("venue position adoption failed", exc_info=True)
            return None
        with self._lock:
            self._last_adoption = outcome
        self._log_outcome(outcome)
        return outcome

    def _log_outcome(self, outcome: Any) -> None:
        """Log the adoption, per instrument it acted on and once for the verdict."""
        if outcome is None:
            return
        try:
            signature = self._outcome_log_signature(outcome)
            with self._lock:
                if signature == self._last_adoption_log_signature:
                    return
            self._write_outcome_log(outcome)
            with self._lock:
                self._last_adoption_log_signature = signature
        except Exception:  # noqa: BLE001 - a log must never kill the poll
            log.warning("reconciliation adoption log failed", exc_info=True)

    def _outcome_log_signature(self, outcome: Any) -> Any:
        """A stable fingerprint of everything :meth:`_write_outcome_log` emits."""
        applied = bool(getattr(outcome, "applied", False))
        read = getattr(outcome, "read", None)
        read_dict = None
        if read is not None:
            as_dict = getattr(read, "as_log_dict", None)
            read_dict = as_dict() if callable(as_dict) else None
        read_sig = self._normalise_log_value(read_dict)
        venue_count = len(getattr(read, "positions", ()) or ())
        if not applied:
            return ("refused", str(getattr(outcome, "refusal", "")), read_sig)
        plan = getattr(outcome, "adoption", None)
        if plan is None or bool(getattr(plan, "is_empty", False)):
            return ("empty", venue_count, read_sig)
        rows = getattr(plan, "as_log_rows", None)
        row_sig = self._normalise_log_value(list(rows()) if callable(rows) else [])
        counts = tuple(
            self._len(plan, bucket)
            for bucket in ("positions", "retained", "cleared", "skipped")
        )
        return ("applied", counts, row_sig, venue_count)

    @staticmethod
    def _normalise_log_value(value: Any) -> Any:
        if isinstance(value, dict):
            return tuple(
                sorted(
                    (str(key), ReconciliationMonitor._normalise_log_value(item))
                    for key, item in value.items()
                )
            )
        if isinstance(value, (list, tuple)):
            return tuple(
                ReconciliationMonitor._normalise_log_value(item) for item in value
            )
        if isinstance(value, (str, int, float, bool, type(None))):
            return value
        return repr(value)

    def _write_outcome_log(self, outcome: Any) -> None:
        applied = bool(getattr(outcome, "applied", False))
        read = getattr(outcome, "read", None)
        if not applied:
            log.warning(
                "venue position adoption refused: %s (read=%s)",
                getattr(outcome, "refusal", ""),
                read.as_log_dict() if read is not None else None,
            )
            return
        plan = getattr(outcome, "adoption", None)
        if plan is None or bool(getattr(plan, "is_empty", False)):
            log.info(
                "venue position adoption: no changes (venue=%d positions)",
                len(read.positions) if read is not None else 0,
            )
            return
        for row in plan.as_log_rows():
            log.warning("venue position adoption: %s", row)
        log.warning(
            "venue position adoption complete: adopted=%d retained=%d cleared=%d "
            "skipped=%d",
            len(plan.positions),
            len(plan.retained),
            len(plan.cleared),
            len(plan.skipped),
        )

    def _publish_metrics(
        self,
        drifts: Sequence[Any],
        adoption: Any | None,
    ) -> None:
        """Emit the counters and gauges for one poll.

        The drift counters are the adopter's business to emit (it is the code path
        that already derives severity and owns the label convention); this module
        emits only the adoption metrics, which are its own. Splitting it this way
        keeps one metric family owned by one module — a counter incremented in two
        places is a counter that can disagree with itself.

        Never raises. A metrics backend that dies is a hole in the graph, and a
        hole is what a logged warning is for; letting it escape would cost the
        reconciliation itself, which is strictly worse.
        """
        metrics = self._metrics
        if metrics is None or adoption is None:
            return
        try:
            self._write_metrics(metrics, adoption)
        except Exception:  # noqa: BLE001 - metrics must not kill the poll
            log.warning("reconciliation metrics publish failed", exc_info=True)

    def _write_metrics(self, metrics: Any, adoption: Any) -> None:
        read = getattr(adoption, "read", None)
        if read is not None and bool(getattr(read, "failed", False)):
            metrics.counter(_METRIC_READ_FAILED).inc()
        plan = getattr(adoption, "adoption", None)
        skipped = dict(getattr(plan, "skipped", {}) or {})
        if bool(getattr(adoption, "applied", False)):
            metrics.counter(_METRIC_ADOPTED).inc(float(self._len(plan, "positions")))
            metrics.counter(_METRIC_CLEARED).inc(float(self._len(plan, "cleared")))
            metrics.gauge(_METRIC_LAST_ADOPTED).set(
                float(self._len(plan, "positions")),
            )
        else:
            refusal = getattr(adoption, "refusal", "")
            if refusal:
                metrics.counter(_METRIC_REFUSED).inc(1, reason=str(refusal))
            # A refused read still reports what it would have skipped, because a
            # refusal that hides its reasons is a refusal an operator cannot clear.
            for reason in frozenset(skipped.values()):
                metrics.counter(_METRIC_SKIPPED).inc(
                    float(sum(1 for value in skipped.values() if value == reason)),
                    reason=str(reason),
                )
            return
        for reason in frozenset(skipped.values()):
            metrics.counter(_METRIC_SKIPPED).inc(
                float(sum(1 for value in skipped.values() if value == reason)),
                reason=str(reason),
            )

    @staticmethod
    def _len(plan: Any, name: str) -> int:
        """The size of a plan bucket, ``0`` when the plan or bucket is absent."""
        if plan is None:
            return 0
        bucket = getattr(plan, name, None) or ()
        return len(bucket)

@dataclass(frozen=True, slots=True)
class ReconciliationMonitorSeams:
    """The two callables a reconciliation monitor needs, bound to a live session.

    ``tradex_runtime`` owns the timer but may not import this module
    (``tests/test_import_boundaries.py`` pins ``runtime`` below ``interfaces``),
    so the adoption and the reconciliation are handed to the monitor as plain
    callables and the binding lives here: ``interfaces`` is the layer that
    sees the execution book and the analytics promotion bar, so the join belongs
    here rather than in a package that can only see one side.

    The seams are deliberately *closures over a session*, not a protocol the
    monitor implements: the monitor's contract is "call these, never die", and a
    class hierarchy here would be an indirection the runtime package could not
    import anyway.
    """

    reconcile: Callable[[], Sequence[Any]]
    adopt: Callable[[], AdoptionOutcome]


def build_reconciliation_monitor_seams(
    *,
    broker: Any,
    cache: Any,
    engine: Any | None = None,
    adopt: bool = True,
    clock: Callable[[], datetime] | None = None,
) -> ReconciliationMonitorSeams:
    """Bind the adoption and the reconciliation to one live session.

    The seams close over the objects that already own the state:

    * :meth:`ExecutionEngine.reconcile` runs the drift comparison and returns the
      items. It is side-effect free, so calling it from a timer changes nothing
      until the adoption acts.
    * :meth:`ExecutionEngine.adopt_venue_positions` is the mutation (REF-12: the
      adoption logic lives in execution; this binding is the timer trigger). It
      reads the venue through a sealed :class:`VenueRead`, refuses a
      failed/partial/stale read, derives the plan and applies it to the book
      atomically. An engine that does not offer the method (a paper or test
      engine, or no engine at all) falls back to the same implementation as a
      plain function — one implementation, two doors.

    ``known_instruments`` is derived from the book on every adoption rather than
    captured once, because the set the book holds is exactly what a partial read
    must be measured against and it changes as positions open and close. The
    unsettled set is derived from the engine's *orders* — the book's own in-flight
    state, which the venue's snapshot cannot yet have seen.
    """
    last_read_at: datetime | None = None

    def _unsettled() -> frozenset[str] | None:
        """The instruments the book believes are mid-flight.

        ``None`` means *unknown* — the order book could not be read — which is
        deliberately not the same answer as an empty set. The caller refuses the
        adoption on ``None`` (fail closed, P0-F2); an engine that cannot
        *offer* an order listing at all (no engine, or a book with no such
        method) is not a broken guard and yields an empty set, because a
        session with no engine has nothing in flight.
        """
        if engine is None:
            return frozenset()
        orders = getattr(engine, "all_orders", None)
        if not callable(orders):
            orders = getattr(getattr(engine, "cache", None), "all_orders", None)
        if not callable(orders):
            return frozenset()
        try:
            inflight = getattr(engine, "inflight_instruments", None)
            mid_submit = inflight() if callable(inflight) else frozenset()
            return unsettled_local_instruments(list(orders())) | frozenset(mid_submit)
        except Exception:  # noqa: BLE001 - unknown is not "nothing in flight"
            log.warning("could not read orders for unsettled adoption guard")
            return None

    def _local() -> list[Any]:
        positions = getattr(cache, "all_positions", None)
        if not callable(positions):
            return []
        try:
            return list(positions())
        except Exception:  # noqa: BLE001 - never take the poll down
            log.warning("could not read local positions for adoption")
            return []

    def _open_known(positions: Sequence[Any]) -> list[str]:
        """Instrument ids of *open* local rows — the partial-read yardstick.

        Flat (qty-0) rows are retained in the cache after a close, and the
        venue does not report them, so including one makes its absence
        read as a silently-dropped half of the book and refuses adoption
        on every poll after the first close. Only open rows are evidence
        a venue answer is partial. An unreadable quantity counts as open:
        excluding a row we cannot read would weaken the guard in exactly
        the direction it must never fail.
        """
        known: list[str] = []
        for position in positions:
            iid = position_instrument_id(position)
            if iid is None:
                continue
            quantity = getattr(position, "quantity", None)
            value = getattr(quantity, "value", quantity)
            qty: Decimal | None = None
            if value is not None:
                try:
                    qty = Decimal(str(value))
                except (ArithmeticError, TypeError, ValueError):
                    qty = None
            if qty is not None and qty == 0:
                continue
            known.append(iid)
        return known

    #: The venue snapshot for the current poll, and the thread that took it.
    #: ``get_positions`` is rate-limited and the two seams must see the same
    #: snapshot, so it is read once and replayed (P0-F1).
    _read_cache: dict[str, Any] = {}
    _read_owner: dict[str, Any] = {}

    def _read_clock() -> datetime:
        return clock() if clock is not None else datetime.now(UTC)

    def _record_check(drifts: Sequence[Any]) -> None:
        """Retain *drifts* on the session, if there is one to retain them on.

        The engine's durable ``ReconciliationResult`` is now appended only when
        drift was found (see :meth:`ExecutionEngine.reconcile`), so the safety
        surface's "last checked at" would otherwise mean "last time something
        was found" and a quiet session would report as never reconciled. The
        session's own record carries the check, and its type already separates
        "never reconciled" (``None``) from "reconciled, found nothing" (``()``).
        """
        recorder = getattr(engine, "record_reconciliation", None)
        if not callable(recorder):
            return
        try:
            recorder(drifts)
        except Exception:  # noqa: BLE001 - reporting must not break reconciling
            log.warning("could not record the reconciliation check")

    def _shared_read() -> VenueRead:
        """This poll's venue read, taken once and replayed for the second seam.

        The read is scoped to the calling *thread* and is good for exactly one
        pair of seam calls: :meth:`ReconciliationMonitor.poll_once` calls
        ``reconcile()`` then ``adopt()`` back to back on its own thread, so
        both see one read. A third call, or a call from another thread, takes a
        fresh one — so a second poll (30s later, same thread) never adopts from
        a 30-second-old snapshot, which is exactly the staleness the
        ``last_read_at`` guard exists to catch.

        The stored read is only handed out *again* once the owner thread has
        advanced the clock past it, which is what the freshness baseline
        measures: reusing a read is only ever a de-duplication, never a
        silent freeze of the snapshot.
        """
        owner = threading.current_thread()
        stamp = _read_clock() if clock is not None else None
        cached = _read_cache.get("read")
        if (
            cached is not None
            and _read_owner.get("owner") is owner
            and (stamp is None or _read_owner.get("at") == stamp)
        ):
            # Consume it: the pair is complete, so the next call re-reads.
            _read_cache["read"] = None
            return cached
        local_positions = _local()
        read = read_venue_positions(
            broker,
            known_instruments=_open_known(local_positions),
            now=stamp,
        )
        _read_cache["read"] = read
        _read_owner["owner"] = owner
        _read_owner["at"] = stamp
        return read

    def _adopt() -> AdoptionOutcome:
        nonlocal last_read_at
        unsettled = _unsettled()
        if unsettled is None:
            # Fail closed (P0-F2): the guard is unknown, so no adoption is
            # derived. Refused before the venue is read at all, which also means
            # no read is consumed and the freshness baseline cannot advance on
            # this poll.
            log.warning(
                "venue position adoption refused: %s (the local order book "
                "could not be read, so what is in flight is unknown)",
                REFUSAL_UNSETTLED_GUARD_UNAVAILABLE,
            )
            return AdoptionOutcome(
                adoption=VenueAdoption(),
                applied=False,
                refusal=REFUSAL_UNSETTLED_GUARD_UNAVAILABLE,
            )
        # Share the poll's venue read with the reconcile seam (P0-F1): the two
        # halves of a poll must describe the SAME snapshot, and get_positions is
        # a rate-limited endpoint. The read is taken at most once per poll and
        # replayed for the second seam, so the two cannot disagree about what
        # the venue said and the request rate does not double.
        read = _shared_read()
        # Read the guard again now the venue has answered: an order submitted
        # while that read was on the wire is in the snapshot's blind spot, and
        # the guard taken before the read cannot know about it.
        unsettled = unsettled | (_unsettled() or frozenset())
        local_positions = _local()
        adopt_kwargs: dict[str, Any] = dict(
            broker=broker,
            local_positions=local_positions,
            cache=cache,
            unsettled_instruments=unsettled,
            known_instruments=_open_known(local_positions),
            last_read_at=last_read_at,
            now=clock() if clock is not None else None,
            adopt=adopt,
            read=read,
        )
        # REF-12: the engine owns the adoption, so the timer calls the engine
        # entry when the engine offers one. An engine without the method (a
        # paper/test engine, or no engine) still adopts through the same
        # implementation as a plain function — one implementation, two doors.
        engine_adopt = (
            getattr(engine, "adopt_venue_positions", None)
            if engine is not None
            else None
        )
        if callable(engine_adopt):
            outcome = engine_adopt(**adopt_kwargs)
        else:
            outcome = adopt_venue_positions(**adopt_kwargs)
        # The freshness baseline advances only on a usable read. A failed or
        # partial read must not become the bar a later read is judged stale
        # against, or a read carrying no data would refuse every read after it.
        read = outcome.read
        if read is not None and read.ok and read.read_at is not None:
            last_read_at = read.read_at
        return outcome

    def _reconcile() -> Sequence[Any]:
        """Compare the local book against the venue, and report what was found.

        The compare is what the monitor is for, so it must actually run
        (P0-F1). :meth:`ExecutionEngine.reconcile` is keyword-only and each of
        its two compare blocks is gated on the matching argument being
        supplied, so a no-argument call compares nothing and returns ``[]`` —
        which is what this seam used to do, leaving ``last_drifts`` permanently
        empty while the adoption half did its work. The snapshots are passed
        explicitly, from the same venue read the adoption uses.

        An engine whose ``reconcile`` takes no keyword arguments at all (a
        paper or test engine that owns its own comparison) is still called
        with no arguments rather than skipped: its own compare is the
        authoritative one, and refusing to call it would be a *different*
        silent hole in the reporting.
        """
        if engine is None:
            return ()
        reconcile = getattr(engine, "reconcile", None)
        if not callable(reconcile):
            return ()
        try:
            read = _shared_read()
            if read.ok:
                try:
                    drifts = tuple(
                        reconcile(
                            broker_positions=list(read.positions),
                            local_positions=_local(),
                            # The monitor polls on a timer: a durable event
                            # per poll would be ~2,880 rows a day saying
                            # "nothing found". Drift is still recorded by the
                            # engine; the check itself is recorded below.
                            record=False,
                        ),
                    )
                except TypeError:
                    # The engine does not accept snapshots (see docstring):
                    # call its own no-argument comparison instead.
                    drifts = tuple(reconcile())
                _record_check(drifts)
                return drifts
            # A failed or partial read is not drift. Comparing half a book
            # against the whole book is noise, and "we could not check" must
            # never be reported as "we checked and found nothing" - the
            # adoption half carries the refusal that distinguishes them.
            return ()
        except Exception:  # noqa: BLE001 - a monitor that dies stops reconciling
            log.warning("reconciliation comparison failed", exc_info=True)
            return ()

    return ReconciliationMonitorSeams(reconcile=_reconcile, adopt=_adopt)


def build_reconciliation_monitor(broker, cache, engine, metrics):
    """Build the reconciliation daemon for a live session.

    The composition helper formerly in ``tradex_interfaces.cli``: the seam
    builder and ``ReconciliationMonitor`` now live in this module, so the
    runtime composition root (``boot``) builds the daemon itself when the
    caller injects neither a monitor nor a factory. ``boot()`` invokes this
    *before* ``session.start()`` — a monitor assigned post-hoc would be
    constructed and never started, because ``boot()`` starts the session
    before it returns.
    """
    seams = build_reconciliation_monitor_seams(
        broker=broker, cache=cache, engine=engine,
    )
    return ReconciliationMonitor(
        reconcile=seams.reconcile,
        adopt=seams.adopt,
        metrics=metrics,
    )


__all__ = [
    "RECONCILIATION_INTERVAL_SECONDS",
    "ReconciliationMonitor",
    "ReconciliationMonitorSeams",
    "build_reconciliation_monitor",
    "build_reconciliation_monitor_seams",
]
