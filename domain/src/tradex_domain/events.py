"""Domain event types for the reactive bus.

Typed events that flow through the ReactiveBus as Observable emissions.
All events inherit from ``DomainEvent`` which provides ``timestamp`` and
``correlation_id`` via ``kw_only=True`` (Python 3.10+).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, ClassVar

from tradex_domain.enums import DayState
from tradex_domain.execution import BracketOrderRequest, Fill, Order, OrderRequest, Position
from tradex_domain.instruments import Instrument
from tradex_domain.market import Quote
from tradex_domain.research import EconomicCorrection, Reservation
from tradex_domain.value_objects import CorrelationId


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainEvent:
    """Base for all domain events. Subclasses carry specific payloads.

    ``stream`` is the durable stream an event is filed under when the caller
    does not name one explicitly. Every concrete subclass must declare it:
    routing by class-name membership (the old ``_ORDER_EVENT_CLASSNAMES``
    table) silently filed any unlisted event under ``"system"``, so a money
    event added later vanished from ``replay("orders")`` on restart.
    """

    stream: ClassVar[str]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super(DomainEvent, cls).__init_subclass__(**kwargs)
        if "stream" not in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} must declare stream = 'orders' or 'system'"
            )

    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    correlation_id: CorrelationId | None = None


@dataclass(frozen=True, slots=True)
class OrderPlaced(DomainEvent):
    stream: ClassVar[str] = "orders"
    order: Order


@dataclass(frozen=True, slots=True)
class OrderFilled(DomainEvent):
    stream: ClassVar[str] = "orders"
    """A fill occurred. ``fee_amount`` is the fee actually charged.

    The fee travels with the event because it cannot be re-derived on replay:
    the brokerage cap accrues across a partial-fill sequence, so recomputing
    from a fill in isolation yields a different number than the one charged.
    """

    fill: Fill
    fee_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OrderRejected(DomainEvent):
    stream: ClassVar[str] = "orders"
    order: Order
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PositionUpdated(DomainEvent):
    stream: ClassVar[str] = "system"
    """Position accounting or mark-to-market state changed."""

    position: Position
    quote: Quote | None = None


@dataclass(frozen=True, slots=True)
class ErrorOccurred(DomainEvent):
    stream: ClassVar[str] = "system"
    error: Exception


@dataclass(frozen=True, slots=True)
class OrderCancelled(DomainEvent):
    stream: ClassVar[str] = "orders"
    """An open order was cancelled (post-transition state)."""

    order: Order


@dataclass(frozen=True, slots=True)
class OrderModified(DomainEvent):
    stream: ClassVar[str] = "orders"
    """An open order was modified — carries the post-modification state."""

    order: Order


@dataclass(frozen=True, slots=True)
class PlaceOrderCommand(DomainEvent):
    stream: ClassVar[str] = "orders"
    """A fully-formed order request, wrapped for transport.

    **Not an order-intake surface any more (AC-22).** This type used to be the
    CQRS door: a strategy published one on the public bus and
    ``ExecutionEngine`` picked it up with a subscription, which meant anyone
    holding a bus reference could reach the venue while skipping the
    strategy-layer sizing (``PositionSizer``) and protective-pair gates. The
    subscription is gone and nothing publishes this, so it is inert.

    The type itself is deliberately RETAINED rather than deleted. The durable
    event store decodes its log with ``pickle``, so a log written before this
    change holds pickled commands that must still resolve to a class on
    restart; and ``EnvelopeTranslator.to_place_command`` remains a supported
    inbound adapter whose result is now handed to
    ``ExecutionEngine.submit()`` like any other request. Deleting the type
    would break historical-log decode for no safety gain — reachability is
    decided by who *subscribes*, not by whether a name exists.
    """

    request: OrderRequest


@dataclass(frozen=True, slots=True)
class StaleFeed(DomainEvent):
    stream: ClassVar[str] = "system"
    """Raised when a quote/depth feed has not been updated within the
    configured staleness threshold. Inherits from ``DomainEvent`` so it
    carries ``timestamp`` and ``correlation_id`` (L2 fix — previously
    was a bare dataclass, inconsistent with other domain events)."""

    instrument: Instrument
    age_seconds: float
    last_timestamp: datetime | None = None


@dataclass(frozen=True, slots=True)
class FeedGapDetected(DomainEvent):
    stream: ClassVar[str] = "system"
    """A feed integrity violation was observed on the live tape.

    ``kind`` is one of the :class:`tradex_trading.runtime.feed_integrity.GapKind`
    values (``duplicate_event``, ``out_of_order``, ``large_jump``,
    ``missing_bar``, ``duplicate_closed_bar``, ``session_boundary``).
    Publishing is observation-only: a gap never blocks the tape, it makes the
    defect visible to operators and downstream consumers.
    """

    instrument: Instrument | None = None
    kind: str = ""
    count: int = 1
    detail: str = ""


@dataclass(frozen=True, slots=True)
class FeedRecovered(DomainEvent):
    stream: ClassVar[str] = "system"
    """A resynchronising feed completed history replay and is safe to trade.

    Emitted only after the recovery coordinator has replayed subscribed
    instruments from the last accepted event and reconciled the recovered
    closed bars. A bare socket reconnect never reaches this event.
    """

    generation: int = 0
    recovered_through: datetime | None = None
    instruments: tuple[str, ...] = ()
    bars_replayed: int = 0
    missing_bars: int = 0


# ---------------------------------------------------------------------------
# Wave C1 — OMS full event set (appended to durable store, not bus)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class RiskDecision(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Risk gate verdict for a pending order request.

    ``approved=True`` is a pass; ``approved=False`` blocks submission and is
    accompanied by an ``OrderRejected`` event.  ``reason`` is empty on approval.
    """

    request: OrderRequest
    approved: bool = True
    reason: str = ""


@dataclass(frozen=True, slots=True)
class BrokerOrderRequested(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Order dispatched to the broker / fill-source — before venue response."""

    request: OrderRequest


@dataclass(frozen=True, slots=True)
class BrokerOrderAcknowledged(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Broker / fill-source returned an order id — venue accepted the request."""

    order: Order


@dataclass(frozen=True, slots=True)
class CancelRequested(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Cancel intent dispatched to broker before venue confirmation."""

    order_id: str


@dataclass(frozen=True, slots=True)
class UnknownSubmission(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Order crossed the broker boundary; outcome unknown (network fault etc.).

    Emitted when ``FillSource.submission_boundary_crossed`` is set and the
    submission call raises — the order may or may not be live at the venue.
    """

    request: OrderRequest
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ReconciliationResult(DomainEvent):
    stream: ClassVar[str] = "system"
    """Reconciliation run completed; ``drift_count`` is the number of discrepancies."""

    drift_count: int = 0
    detail: str = ""


@dataclass(frozen=True, slots=True)
class CashAccountInitialized(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Opening cash anchor for an account.

    Cash cannot be folded from fills alone — a ledger needs a starting balance.
    The anchor is written once per account (from broker funds on a cold live
    boot, from configuration in paper/backtest) and every later balance is that
    anchor plus the fills, fees, and adjustments in the log. Its absence means
    cash is *unknown*, which is distinct from zero and must not be guessed.
    """

    amount: Decimal


@dataclass(frozen=True, slots=True)
class CashReconciled(DomainEvent):
    stream: ClassVar[str] = "orders"
    """An accepted correction to cash after comparing against broker funds.

    Written when drift between the folded local balance and the broker's
    reported balance has been acknowledged by an operator, so the fold stays
    consistent with the venue without silently overwriting history.
    """

    previous: Decimal
    amount: Decimal
    reason: str = ""


@dataclass(frozen=True, slots=True)
class KillSwitchTripped(DomainEvent):
    stream: ClassVar[str] = "system"
    """Kill switch tripped (W1A T2/T8). ``timestamp`` is when it tripped.

    Journaled so a tripped switch survives a restart: boot rebuilds the
    tripped state from the latest safety event instead of starting armed.
    ``shutdown()`` deliberately does NOT emit this — stopping a process is
    not a trip, and a clean restart must not boot halted.
    """

    reason: str = ""


@dataclass(frozen=True, slots=True)
class KillSwitchReset(DomainEvent):
    stream: ClassVar[str] = "system"
    """Kill switch explicitly reset (W1A T8). Clears the trip only — it does
    not arm live orders; arming stays a separate ``LiveOrdersArmed`` step."""


@dataclass(frozen=True, slots=True)
class LiveOrdersArmed(DomainEvent):
    stream: ClassVar[str] = "system"
    """Live order entry armed (W1A T8). The second explicit step after a
    reset: reset clears the halt, arming re-opens admission."""


@dataclass(frozen=True, slots=True)
class LiveOrdersDisarmed(DomainEvent):
    stream: ClassVar[str] = "system"
    """Live order entry disarmed (W1A T8). Admission denied until armed."""


@dataclass(frozen=True, slots=True)
class BarRevised(DomainEvent):
    stream: ClassVar[str] = "system"
    """A closed bar was corrected by a print that arrived late.

    Its own event, not a second ``Candle``: a strategy already acted on the
    original bar, so a duplicate ``Candle`` would be counted as a new bar and
    could fire a second signal. Consumers that want the correction subscribe
    here; ``Candle`` subscribers keep seeing one bar per timestamp.
    """

    frame: Any
    reason: str


# ---------------------------------------------------------------------------
# Capital reservations and economic corrections (research contracts C05/C08)
#
# These events are ADDITIVE. Every event that existed before keeps its
# class, its field order and its behaviour, so a durable log written by an
# older build still decodes: the store's versioned decoders are untouched
# and the new types are simply new rows. No historic field is invented for
# an old event version — an old row decodes as the old row.
#
# The reservation events carry the whole :class:`Reservation` contract
# rather than loose fields, so the commitment (cash, margin, stop risk,
# remaining quantity, slot) and the reservation state travel together and
# cannot drift apart.
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CapitalReserved(DomainEvent):
    stream: ClassVar[str] = "orders"
    """Capital was reserved for an intent (reservation state ``RESERVED``).

    The commitment exists before anything is dispatched, so an interruption
    between reservation and dispatch can never lose the commitment.
    """

    reservation: Reservation


@dataclass(frozen=True, slots=True)
class ReservationDispatched(DomainEvent):
    stream: ClassVar[str] = "orders"
    """The reservation was handed to the venue (state ``DISPATCHING``)."""

    reservation: Reservation


@dataclass(frozen=True, slots=True)
class ReservationWorking(DomainEvent):
    stream: ClassVar[str] = "orders"
    """The venue acknowledged the order; the reservation is working.

    A zero-fill acknowledgement lands here too: the order is live and the
    reservation keeps its commitment.
    """

    reservation: Reservation


@dataclass(frozen=True, slots=True)
class ReservationUncertain(DomainEvent):
    stream: ClassVar[str] = "orders"
    """The dispatch outcome is unknown (state ``UNKNOWN``).

    The commitment is RETAINED and reconciliation is required. An uncertain
    dispatch is never silently released and never automatically resubmitted.
    """

    reservation: Reservation


@dataclass(frozen=True, slots=True)
class ReservationReleased(DomainEvent):
    stream: ClassVar[str] = "orders"
    """The reservation was released (state ``RELEASED``)."""

    reservation: Reservation


@dataclass(frozen=True, slots=True)
class EconomicCorrectionRecorded(DomainEvent):
    stream: ClassVar[str] = "system"
    """An approved economic correction was applied to the projection.

    The correction carries the projection sequence it was checked against,
    so a stale correction is refused at commit instead of overwriting
    intervening fills.
    """

    correction: EconomicCorrection


# ---------------------------------------------------------------------------
# Later-wave events, declared here because their consumers do not own this file
# (W2A T11). Payloads are the minimum each consumer's brief names.
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class DayAdvanced(DomainEvent):
    stream: ClassVar[str] = "system"
    """The trading day moved ``from_state`` -> ``to_state``. Restart rebuilds the
    day by folding the latest one, so ``trading_day`` is load-bearing."""

    from_state: DayState
    to_state: DayState
    trading_day: date
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DayTransitionBlocked(DomainEvent):
    stream: ClassVar[str] = "system"
    """A day transition was refused. ``reason`` names the failed precondition.
    (The exception the machine raises is ``DayTransitionBlockedError``.)"""

    from_state: DayState
    to_state: DayState
    reason: str


@dataclass(frozen=True, slots=True)
class ProposalCreated(DomainEvent):
    stream: ClassVar[str] = "orders"
    """A desk proposal was registered. Carries the full intent so a confirm after
    a restart submits under the same idempotency key."""

    proposal_id: str
    idempotency_key: str
    kind: str  # "bracket" | "plain"
    request: OrderRequest | BracketOrderRequest
    source: str  # "intraday" | "chat"
    expires_at: datetime
    candidate_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProposalConfirmed(DomainEvent):
    stream: ClassVar[str] = "orders"
    """The person confirmed a proposal and the order was submitted."""

    proposal_id: str
    idempotency_key: str
    order_id: str
    status: str


@dataclass(frozen=True, slots=True)
class ProposalExpired(DomainEvent):
    stream: ClassVar[str] = "orders"
    """A still-``proposed`` proposal timed out. Uncertain proposals never expire."""

    proposal_id: str
    idempotency_key: str
    expires_at: datetime
    reason: str = "expired"


@dataclass(frozen=True, slots=True)
class ProposalUncertain(DomainEvent):
    stream: ClassVar[str] = "orders"
    """A confirm could not tell whether the venue took the order (timeout,
    transport, no id). Distinct from ``UnknownSubmission``, which is the
    venue-boundary record; this is the desk-intent record."""

    proposal_id: str
    idempotency_key: str
    detail: str
    status: int = 202


@dataclass(frozen=True, slots=True)
class PlanPromotionRequested(DomainEvent):
    stream: ClassVar[str] = "system"
    """A plan was proposed for the next rung of the promotion ladder."""

    plan_id: str
    spec_hash: str
    from_stage: str
    to_stage: str
    requested_by: str


@dataclass(frozen=True, slots=True)
class PlanPromotionConfirmed(DomainEvent):
    stream: ClassVar[str] = "system"
    """A person confirmed the promotion requested for ``spec_hash``."""

    plan_id: str
    spec_hash: str
    from_stage: str
    to_stage: str
    requested_by: str
    confirmed_by: str


@dataclass(frozen=True, slots=True)
class ScreenEvaluated(DomainEvent):
    stream: ClassVar[str] = "system"
    """The pipeline screen stage ran over the plan universe (W3A T11).

    Emitted at pipeline build, including the pass-through case where the
    plan carries no screen spec (``spec_present=False``, screened ==
    universe): the stage evidence is journalled either way so a run's
    journal proves the chain executed, not merely that it was configured.
    """

    run_id: str
    spec_hash: str | None = None
    universe_count: int = 0
    screened_count: int = 0
    spec_present: bool = False


@dataclass(frozen=True, slots=True)
class ScanCompleted(DomainEvent):
    stream: ClassVar[str] = "system"
    """The pipeline scan stage finished and produced bindings (W3A T11).

    Pass-through plans (no scan spec) emit with ``spec_present=False`` and
    bindings derived from the screened universe.
    """

    run_id: str
    spec_hash: str | None = None
    candidate_count: int = 0
    bindings_count: int = 0
    spec_present: bool = False


__all__ = [
    "BarRevised",
    "BrokerOrderAcknowledged",
    "BrokerOrderRequested",
    "CancelRequested",
    "CapitalReserved",
    "CashAccountInitialized",
    "CashReconciled",
    "DayAdvanced",
    "DayTransitionBlocked",
    "DomainEvent",
    "EconomicCorrectionRecorded",
    "ErrorOccurred",
    "FeedGapDetected",
    "FeedRecovered",
    "KillSwitchReset",
    "KillSwitchTripped",
    "LiveOrdersArmed",
    "LiveOrdersDisarmed",
    "OrderCancelled",
    "OrderFilled",
    "OrderModified",
    "OrderPlaced",
    "OrderRejected",
    "PlaceOrderCommand",
    "PlanPromotionConfirmed",
    "PlanPromotionRequested",
    "PositionUpdated",
    "ProposalConfirmed",
    "ProposalCreated",
    "ProposalExpired",
    "ProposalUncertain",
    "ReconciliationResult",
    "ReservationDispatched",
    "ReservationReleased",
    "ReservationUncertain",
    "ReservationWorking",
    "RiskDecision",
    "ScanCompleted",
    "ScreenEvaluated",
    "StaleFeed",
    "UnknownSubmission",
]
