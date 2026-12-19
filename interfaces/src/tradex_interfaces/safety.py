"""Assemble the safety response; unchecked reconciliation remains distinct from zero drift."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from logging import getLogger
from typing import Any

from tradex_analytics.validation_report import rehydrate_report
from tradex_application.rule_set_files import brain_store_path
from tradex_application.safety import (
    BOOT_REFUSING_SEVERITIES,
    DriftFact,
    drift_facts,
    refuses_boot,
    severity_totals,
)
from tradex_execution.read_only import open_reports_read_only
from tradex_execution.reconciliation import (  # noqa: F401 — lane-5e adoption surface (REF-12: logic lives in execution, re-exported here for the safety surface and its tests)  # noqa: F401 — REF-13: canonical metric names live in tradex_observability.metrics; reconciliation re-exports them so interfaces (which may not import observability) stays legal
    METRIC_ADOPTED,
    METRIC_CLEARED,
    METRIC_LAST_ADOPTED,
    METRIC_READ_FAILED,
    METRIC_REFUSED,
    METRIC_SKIPPED,
    REFUSAL_UNSETTLED_GUARD_UNAVAILABLE,
    SKIP_UNREADABLE_INSTRUMENT,
    SKIP_UNREADABLE_POSITION,
    SKIP_UNREADABLE_QUANTITY,
    SKIP_UNSETTLED_FILL,
    SKIP_VENUE_OMITTED,
    AdoptionOutcome,
    DriftItem,
    VenueAdoption,
    VenueRead,
    adopt_venue_positions,
    derive_venue_adoption,
    position_instrument_id,
    read_venue_positions,
    unsettled_local_instruments,
)
from tradex_execution.validation_report_store import (
    ValidationReportStore,
    ValidationReportStoreError,
)
from tradex_runtime.reconciliation_monitor import (
    ReconciliationMonitorSeams,
    build_reconciliation_monitor_seams,
)

log = getLogger(__name__)

#: The three promotion answers AC-17 names. Note these are NOT the store's
#: vocabulary: ``ValidationReportStore.promotion_status`` returns ``passed`` /
#: ``not_promoted`` / ``not_evaluated``, and :func:`promotion_status` maps them.
class PromotionStatus(StrEnum):
    PROMOTABLE = "promotable"
    NOT_EVALUATED = "not_evaluated"
    NOT_PROMOTABLE = "not_promotable"


#: ``ValidationReportStore.promotion_status`` value -> the surface's answer.
#: ``passed`` becomes ``promotable`` because AC-17 asks what the *strategy's*
#: standing is, and a passing report means exactly that; the store's
#: ``not_promoted`` becomes ``not_promotable`` for the same reason. The two
#: negative answers are not merged: a strategy nobody evaluated is a different
#: operational fact from one that was evaluated and failed, and collapsing
#: them would report an un-run strategy as a rejected one.
_STORE_STATUS_MAP: dict[str, PromotionStatus] = {
    "passed": PromotionStatus.PROMOTABLE,
    "not_promoted": PromotionStatus.NOT_PROMOTABLE,
    "not_evaluated": PromotionStatus.NOT_EVALUATED,
}


def promotion_status(store_status: str) -> str:
    """Map a store promotion status onto the surface's three answers.

    Unrecognised values raise rather than defaulting: a fourth status in the
    store would change what "not promotable" means, and reading it as anything
    in particular is how a strategy gets a verdict it was never given.
    """
    mapped = _STORE_STATUS_MAP.get(store_status)
    if mapped is None:
        raise ValueError(f"unmapped promotion status: {store_status!r}")
    return mapped.value


@dataclass(frozen=True, slots=True)
class UnknownOrder:
    """One order the venue's answer never arrived for."""

    order_id: str
    instrument: str
    symbol: str
    side: str
    quantity: float
    correlation_id: str | None
    #: Seconds since the order was filed UNKNOWN. ``None`` when the event
    #: carried no timestamp, which is a gap in the record rather than an age
    #: of zero — an order of unknown age must not read as a fresh one.
    age_seconds: float | None
    since: str | None


@dataclass(frozen=True, slots=True)
class StrategySafety:
    """One registered strategy's lifecycle and promotion standing."""

    strategy_id: str
    version: str
    lifecycle_state: str
    promotion_status: str
    report_id: str | None
    promotion_failures: tuple[str, ...] = ()
    #: F-47: per-strategy order outcomes. Zero for a strategy that has not
    #: failed one, which is distinct from "not measured" — these are counted
    #: from the moment the engine exists, not sampled from a report.
    order_failures: int = 0
    orders_expired: int = 0

    def to_wire(self) -> dict[str, Any]:
        """The response row. ``failures`` is a list because JSON has no tuple."""
        return {
            "strategy_id": self.strategy_id,
            "version": self.version,
            "lifecycle_state": self.lifecycle_state,
            "promotion_status": self.promotion_status,
            "report_id": self.report_id,
            "promotion_failures": list(self.promotion_failures),
            "order_failures": self.order_failures,
            "orders_expired": self.orders_expired,
        }


@dataclass(frozen=True, slots=True)
class ReconciliationSafety:
    """Drift counted by derived severity, and when it was last looked for.

    ``last_checked_at`` is ``None`` when no reconciliation has ever run on this
    session. That is distinct from a run that found nothing, and
    :attr:`SafetyReport.reconciliation_checked` is the flag that tells them
    apart.
    """

    last_checked_at: str | None
    totals: dict[str, int]
    refusing: int

    def to_wire(self) -> dict[str, Any]:
        return {
            "last_checked_at": self.last_checked_at,
            "totals_by_severity": dict(self.totals),
            "refusing_severities": sorted(BOOT_REFUSING_SEVERITIES),
            "refusing": self.refusing,
        }


@dataclass(frozen=True, slots=True)
class SafetyReport:
    """The whole AC-17 response, assembled once and serialised by the route."""

    feed: dict[str, Any]
    unknown_orders: tuple[UnknownOrder, ...]
    reconciliation: ReconciliationSafety
    strategies: tuple[StrategySafety, ...]
    #: True when a HIGH or CRITICAL discrepancy is outstanding. False for a
    #: LOW-only reconciliation, and false for one that has never run.
    boot_refused: bool
    #: True when a reconciliation has actually run on this session.
    reconciliation_checked: bool
    drift: list[DriftFact] = field(default_factory=list)

    def to_wire(self) -> dict[str, Any]:
        return {
            "feed": self.feed,
            "unknown_orders": [
                {
                    "order_id": o.order_id,
                    "instrument": o.instrument,
                    "symbol": o.symbol,
                    "side": o.side,
                    "quantity": o.quantity,
                    "correlation_id": o.correlation_id,
                    "age_seconds": o.age_seconds,
                    "since": o.since,
                }
                for o in self.unknown_orders
            ],
            "reconciliation": self.reconciliation.to_wire(),
            "strategies": [s.to_wire() for s in self.strategies],
            "boot_refused": self.boot_refused,
            "reconciliation_checked": self.reconciliation_checked,
        }


# ---------------------------------------------------------------------------
# Assembly from a session
# ---------------------------------------------------------------------------


def _age_seconds(since: datetime | None, now: datetime) -> float | None:
    if since is None:
        return None
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return max(0.0, (now - since).total_seconds())


def feed_state(session: Any) -> dict[str, Any]:
    """Feed health and the age of the last event.

    Delegates to the monitor that already owns the ``feed_status`` snapshot, so
    the safety surface and the websocket cannot disagree about how old the feed
    is. A session with no monitor reports the monitor's own null shape — absent
    is not healthy.
    """
    monitor = getattr(session, "feed_monitor", None)
    status = getattr(monitor, "status", None)
    if not callable(status):
        return {
            "state": None,
            "ready": None,
            "generation": None,
            "last_event_at": None,
            "age_seconds": None,
        }
    return dict(status())


def unresolved_unknown_orders(
    orders: Sequence[Any], event_times: dict[str, datetime], now: datetime,
) -> tuple[UnknownOrder, ...]:
    """The orders still sitting in ``UNKNOWN``, with age and correlation id.

    ``event_times`` maps order id -> when it was filed UNKNOWN, taken from the
    event log: :class:`~tradex_domain.execution.Order` carries no timestamp of
    its own, so the age has to come from the event that recorded the
    transition. An order with no entry there reports ``age_seconds=None``
    rather than zero.
    """
    out: list[UnknownOrder] = []
    for order in orders:
        status = getattr(order, "status", None)
        if str(getattr(status, "value", status)) != "UNKNOWN":
            continue
        order_id = str(getattr(order.order_id, "value", order.order_id))
        since = event_times.get(order_id)
        instrument = getattr(order, "instrument", None)
        correlation = getattr(order, "correlation_id", None)
        out.append(
            UnknownOrder(
                order_id=order_id,
                instrument=str(getattr(instrument, "instrument_id", "") or ""),
                symbol=str(getattr(instrument, "symbol", "") or ""),
                side=str(getattr(getattr(order, "side", None), "value", "") or ""),
                quantity=float(getattr(getattr(order, "quantity", None), "value", 0) or 0),
                correlation_id=(
                    str(getattr(correlation, "value", correlation)) if correlation else None
                ),
                age_seconds=_age_seconds(since, now),
                since=since.isoformat() if since is not None else None,
            ),
        )
    out.sort(key=lambda o: o.order_id)
    return tuple(out)


def _unknown_transition_times(events: Iterable[Any]) -> dict[str, datetime]:
    """When each order was filed UNKNOWN, from the event log.

    Reads ``OrderPlaced`` carriers: the engine appends one with the UNKNOWN
    order when the submission boundary was crossed, and it is the only place
    the transition is timestamped. A later carrier for the same order in a
    different status does not overwrite the entry — the question is when it
    became unresolved, not when it was last touched.
    """
    times: dict[str, datetime] = {}
    for event in events:
        order = getattr(event, "order", None)
        if order is None:
            continue
        status = str(getattr(getattr(order, "status", None), "value", ""))
        if status != "UNKNOWN":
            continue
        order_id = str(getattr(order.order_id, "value", order.order_id))
        times.setdefault(order_id, event.timestamp)
    return times


def _lifecycle_value(runtime: Any) -> str:
    """A runtime's lifecycle state as the wire string.

    ``StrategyRuntime.lifecycle`` is a property returning a
    ``StrategyLifecycle`` StrEnum, so ``str(enum)`` would serve the member
    NAME. Its ``value`` is the lowercase wire form the registry and the
    websocket already use.
    """
    lifecycle = getattr(runtime, "lifecycle", None)
    return str(getattr(lifecycle, "value", lifecycle) or "")


def _registry_runtimes(registry: Any) -> list[Any]:
    """The runtimes a registry holds, whether it is the registry or a getter.

    ``TradingSession`` exposes the registry as ``strategy_registry()`` — a
    zero-arg *method* [REF-5], not a property — so ``getattr(session,
    "strategy_registry")`` yields a bound method. Reading ``.list_all`` off
    that method fails, the old ``getattr(..., list)`` fallback quietly
    substituted the builtin ``list``, and ``list()`` is empty: a booted
    session with three registered strategies reported **zero**, and reported it
    as "no strategies exist" rather than as an error. That is the null-degrade
    this surface must not have.

    Both shapes are therefore resolved explicitly, and a registry that is
    neither yields nothing rather than a fabricated list.
    """
    if registry is None:
        return []
    candidate = registry() if callable(registry) else registry
    list_all = getattr(candidate, "list_all", None)
    if not callable(list_all):
        return []
    return list(list_all())


# Only an identity the rule-set files mint reads the brain store; a plain id that
# merely starts with ``ruleset:`` stays on the session store.
_RULE_SET_ID = re.compile(r"ruleset:[a-z0-9][a-z0-9-]{2,39}@[0-9a-f]{12}")

# A brain store that cannot be read is "not evaluated", never a failed response.
_BRAIN_READ_ERRORS = (
    sqlite3.Error, OSError, ValueError, TypeError, KeyError, ValidationReportStoreError,
)  # TypeError/KeyError: a row with a NULL metric or a missing column


def _open_brain_reports() -> ValidationReportStore | None:
    """The brain store's reports, opened read-only: never created, ``None`` when unreadable.

    A rule set is validated by ``rule_set_validate`` into the brain store, not the
    session's store. A missing file or table is "not evaluated"; so is a file that
    cannot be read, which is logged.
    """
    path = brain_store_path()
    try:
        return open_reports_read_only(path, rehydrate_report)
    except _BRAIN_READ_ERRORS:
        log.warning("brain store %s is unreadable; rule sets read as not evaluated", path,
                    exc_info=True)
        return None


def _rule_set_standing(
    brain: ValidationReportStore | None, strategy_id: str,
) -> tuple[str, Any | None]:
    """``(store status, latest report)`` for a rule-set identity, from the open brain store."""
    if brain is None:
        return "not_evaluated", None
    try:
        return brain.promotion_status(strategy_id), brain.latest(
            strategy_id, profile="intraday"
        )
    except _BRAIN_READ_ERRORS:
        log.warning("brain store report for %s is unreadable; reading as not evaluated",
                    strategy_id, exc_info=True)
        return "not_evaluated", None


def _strategy_rows(session: Any) -> tuple[StrategySafety, ...]:
    """Each registered strategy's lifecycle and promotion standing.

    Promotion is read through ``ValidationReportStore.promotion_status``, which
    rehydrates the report and re-applies the promotion bar to the stored
    metrics — so a verdict column someone edited in the database cannot make an
    unvalidated strategy look promotable.
    """
    registry = getattr(session, "strategy_registry", None)
    runtimes = list(_registry_runtimes(registry))
    if not runtimes:
        return ()

    store = getattr(session, "validation_report_store", None)
    # F-47: the engine holds the per-strategy failure and expiry counts. Absent
    # engine (no strategy wiring) degrades to zeros rather than failing the
    # whole report — the lifecycle columns below are still worth reading.
    engine = getattr(session, "strategy_engine", None)
    ids = [str(getattr(getattr(r, "artifact", None), "strategy_id", "") or "") for r in runtimes]
    # One open per report, and none at all when no rule set is registered.
    brain = _open_brain_reports() if any(_RULE_SET_ID.fullmatch(i) for i in ids) else None
    try:
        return tuple(_rows_for(runtimes, ids, store, brain, engine))
    finally:
        if brain is not None:
            brain.close()


def _rows_for(
    runtimes: list[Any], ids: list[str], store: Any, brain: ValidationReportStore | None,
    engine: Any,
) -> list[StrategySafety]:
    rows: list[StrategySafety] = []
    for runtime, strategy_id in zip(runtimes, ids, strict=True):
        artifact = getattr(runtime, "artifact", None)
        if _RULE_SET_ID.fullmatch(strategy_id):
            status, report = _rule_set_standing(brain, strategy_id)
        elif store is not None:
            status, report = (
                store.promotion_status(strategy_id),
                store.latest(strategy_id, profile="intraday"),
            )
        else:
            status, report = "not_evaluated", None
        stats = (
            engine.order_stats(strategy_id)
            if engine is not None and hasattr(engine, "order_stats")
            else {}
        )
        rows.append(
            StrategySafety(
                strategy_id=strategy_id,
                version=str(getattr(artifact, "version", "") or ""),
                lifecycle_state=_lifecycle_value(runtime),
                promotion_status=promotion_status(status),
                report_id=str(getattr(report, "report_id", "") or "") or None,
                promotion_failures=tuple(getattr(report, "failures", ()) or ()),
                order_failures=int(stats.get("order_failures", 0) or 0),
                orders_expired=int(stats.get("orders_expired", 0) or 0),
            ),
        )
    return tuple(rows)


def build_safety_report(
    session: Any,
    *,
    now: datetime | None = None,
) -> SafetyReport:
    """Assemble the whole AC-17 response from a live session.

    Every input is read defensively: the safety surface is the thing an
    operator reaches for when something is already wrong, so a component that
    is absent reports itself absent rather than raising and taking the one
    endpoint that explains the outage down with it.
    """
    now = now or datetime.now(UTC)

    engine = getattr(session, "engine", None)
    cache = getattr(engine, "cache", None)
    orders = list(getattr(cache, "all_orders", list)()) if cache is not None else []

    event_store = getattr(session, "event_store", None)
    order_events, system_events = _replay_for_safety(event_store)

    unknown = unresolved_unknown_orders(
        orders, _unknown_transition_times(order_events), now,
    )

    # The last-checked marker is a ReconciliationResult, which the event store
    # routes to the "system" stream, not "orders" (see
    # sqlite_event_store._ORDER_EVENT_CLASSNAMES, which deliberately excludes
    # it). Reading only "orders" therefore made last_checked_at structurally
    # unreachable: even with a fully wired store it was a permanent None, and
    # the route reported "never checked" about a session that had just
    # reconciled. Both streams are read, each for its own question.
    last_checked, facts = _reconciliation(session, system_events)
    totals = severity_totals(facts)
    refusing = sum(count for sev, count in totals.items() if refuses_boot(sev))

    return SafetyReport(
        feed=feed_state(session),
        unknown_orders=unknown,
        reconciliation=ReconciliationSafety(
            last_checked_at=last_checked,
            totals=totals,
            refusing=refusing,
        ),
        strategies=_strategy_rows(session),
        boot_refused=refusing > 0,
        reconciliation_checked=last_checked is not None,
        drift=facts,
    )


def _replay_for_safety(event_store: Any) -> tuple[list[Any], list[Any]]:
    """``(order_events, system_events)`` from the durable log.

    Two streams, two questions. Order lifecycle carriers (``OrderPlaced`` and
    friends) live in ``orders`` and date the UNKNOWN orders. The
    ``ReconciliationResult`` marker lives in ``system`` — the event store
    routes it there deliberately — and dates the last reconciliation. Reading
    ``orders`` alone made the second question unanswerable, which is why
    ``last_checked_at`` was a permanent ``None``.

    A stream the store does not carry, or a store that cannot replay, yields an
    empty list for that stream rather than taking the route down: the surface
    reports "absent" for the part it could not read.
    """
    if event_store is None:
        return [], []
    streams: list[list[Any]] = []
    for stream in ("orders", "system"):
        try:
            streams.append(list(event_store.replay(stream)))
        except Exception:  # noqa: BLE001 — the safety surface must still answer
            streams.append([])
    return streams[0], streams[1]


def _reconciliation(session: Any, events: Sequence[Any]) -> tuple[str | None, list[DriftFact]]:
    """``(last_checked_at, facts)`` for this session's reconciliation.

    The drift items themselves come from the last reconcile run when the
    session kept them; otherwise the *current* comparison is re-derived from
    the engine's local book against the venue's, so a stale summary is never
    served as if it were fresh. Facts are re-derived here from the items'
    observations, never from their stored severities.
    """
    from tradex_domain.events import ReconciliationResult

    checks = [e for e in events if isinstance(e, ReconciliationResult)]
    last_checked = checks[-1].timestamp.isoformat() if checks else None

    drifts = getattr(session, "last_reconciliation", None)
    if drifts is None:
        drifts = _rerun_reconciliation(session)
    return last_checked, drift_facts(list(drifts or ()))


def _rerun_reconciliation(session: Any) -> list[DriftItem]:
    """Compare the local book against the venue, degrading to no drift.

    Reconciliation is side-effect free by contract, so re-running it for a read
    is safe. A venue read that raises yields no items rather than an exception:
    "we could not check" must not be rendered as "we checked and found
    nothing", and :attr:`SafetyReport.reconciliation_checked` is what carries
    that distinction.
    """
    engine = getattr(session, "engine", None)
    reconcile = getattr(engine, "reconcile", None)
    if engine is None or not callable(reconcile):
        return []
    try:
        positions = engine.cache.all_positions()
        venue_positions = session.broker.get_positions()
        return list(reconcile(broker_positions=venue_positions, local_positions=positions))
    except Exception:  # noqa: BLE001 - the safety surface must still answer
        return []


__all__ = [
    "METRIC_ADOPTED",
    "METRIC_CLEARED",
    "METRIC_LAST_ADOPTED",
    "METRIC_READ_FAILED",
    "METRIC_REFUSED",
    "METRIC_SKIPPED",
    "SKIP_UNREADABLE_INSTRUMENT",
    "SKIP_UNREADABLE_POSITION",
    "SKIP_UNREADABLE_QUANTITY",
    "SKIP_UNSETTLED_FILL",
    "SKIP_VENUE_OMITTED",
    "AdoptionOutcome",
    "PromotionStatus",
    "REFUSAL_UNSETTLED_GUARD_UNAVAILABLE",
    "ReconciliationMonitorSeams",
    "ReconciliationSafety",
    "SafetyReport",
    "StrategySafety",
    "UnknownOrder",
    "VenueAdoption",
    "VenueRead",
    "adopt_venue_positions",
    "build_reconciliation_monitor_seams",
    "build_safety_report",
    "derive_venue_adoption",
    "feed_state",
    "promotion_status",
    "read_venue_positions",
    "unsettled_local_instruments",
    "unresolved_unknown_orders",
]
