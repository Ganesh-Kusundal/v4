"""Shared research contracts for TradeX v4 (convergence blueprint C01-C10).

This module is the single home for the contract models that every research
consumer shares: market availability, universe/coverage, screening,
strategy bindings, risk decisions and capital reservations, execution and
charged fees, attributed positions/equity/trades/metrics, replay envelopes
and economic corrections, experiment inputs and the research-job request and
response shapes.

Rules encoded here (blueprint section 5):

* Money is ``Decimal`` and always carries an explicit currency code
  (:class:`tradex_domain.value_objects.Money`); monetary values serialize as
  strings, never as floats.
* Instants are timezone-aware ``datetime`` values and serialize as
  timezone-aware ISO 8601. Naive instants are rejected at construction.
* A missing optional observation is ``None`` **with a reason**, never zero.
* No NaN or infinity is a valid metric value.
* Validation failures raise :class:`ContractValidationError`, a subclass of
  :class:`tradex_domain.errors.SDKError` (the repository's stable domain
  error) that is also a ``ValueError`` so existing ``except ValueError``
  call sites keep working.

Scope notes:

* The module imports nothing outside ``tradex_domain`` (the domain package
  never imports another TradeX package).
* Existing domain models are referenced, never redefined:
  :class:`tradex_domain.execution.OrderRequest` / ``Fill`` / ``OrderStatus``,
  :class:`tradex_domain.market.Candle` / ``Quote`` / ``Depth`` and
  :class:`tradex_domain.value_objects.Money`.
* Quantity rounding policy (lot rounding down) is deliberately **not**
  implemented here: these contracts carry the fields, the sizing layer owns
  the policy.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Sequence
from dataclasses import MISSING, dataclass, field, fields
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from enum import StrEnum
from typing import Any, cast

from tradex_domain.enums import OrderStatus
from tradex_domain.errors import SDKError
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.market import Candle, Depth, Quote
from tradex_domain.serialization import Serializable, from_dict
from tradex_domain.value_objects import Money

#: Version stamped on the shared research contracts (blueprint: "All contracts
#: below are version 1 proposals").
CONTRACT_SCHEMA_VERSION = 1

#: Reference timezone of the reference research policy (blueprint C10).
REFERENCE_TIMEZONE = "Asia/Kolkata"

#: Currency of the reference research policy (blueprint C10: ``currency: INR``).
REFERENCE_CURRENCY = "INR"

#: Side policy of the reference research policy (blueprint C10: ``LONG_ONLY``).
REFERENCE_LEVERAGE = Decimal("1")

_LOCAL_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ContractValidationError(SDKError, ValueError):
    """Invalid contract input.

    Subclasses :class:`tradex_domain.errors.SDKError` — the stable v4 domain
    error — so callers can catch either the SDK error family or
    ``ValueError``.
    """


# ---------------------------------------------------------------------------
# Enums (blueprint C01, C03, C04, C05, C10)
# ---------------------------------------------------------------------------

class ObservationCompletion(StrEnum):
    """C01 bar/quote completion state."""

    CLOSED = "CLOSED"
    FORMING = "FORMING"


class ReservationState(StrEnum):
    """C05 reservation lifecycle."""

    RESERVED = "RESERVED"
    DISPATCHING = "DISPATCHING"
    WORKING = "WORKING"
    UNKNOWN = "UNKNOWN"
    RELEASED = "RELEASED"


class QualificationLevel(StrEnum):
    """C10 qualification state (separate from run state)."""

    UNQUALIFIED = "UNQUALIFIED"
    RESEARCH_QUALIFIED = "RESEARCH_QUALIFIED"
    PAPER_QUALIFIED = "PAPER_QUALIFIED"
    LIVE_QUALIFIED = "LIVE_QUALIFIED"


class RunState(StrEnum):
    """C10 run states."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


class ValidationVerdict(StrEnum):
    """C10 validation verdict (computed by the producer, never by a request)."""

    NOT_RUN = "NOT_RUN"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    FAILED = "FAILED"
    PASSED = "PASSED"


class RunMode(StrEnum):
    """C10 research run mode."""

    BACKTEST = "BACKTEST"
    RECORDED_REPLAY = "RECORDED_REPLAY"


class CoveragePolicy(StrEnum):
    """C10 coverage policy for the requested universe."""

    STRICT = "STRICT"
    EXPLORATORY_NAMED_SUBSET = "EXPLORATORY_NAMED_SUBSET"


class SidePolicy(StrEnum):
    """C10 side policy of the reference research policy."""

    LONG_ONLY = "LONG_ONLY"


class SelectionCombine(StrEnum):
    """C03/C10 rule used to combine multiple screens."""

    UNION = "UNION"
    INTERSECTION = "INTERSECTION"


class BindingLifecycle(StrEnum):
    """C04 binding lifecycle."""

    WARMING = "WARMING"
    ACTIVE = "ACTIVE"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"


class RankDirection(StrEnum):
    """C03 ranking direction of one rank term."""

    ASCENDING = "ASCENDING"
    DESCENDING = "DESCENDING"


class PredicateOperator(StrEnum):
    """C03 leaf comparison operator."""

    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    EQ = "eq"
    BETWEEN = "between"


class ProvenanceQuality(StrEnum):
    """C09 provenance quality of an experiment manifest."""

    LEGACY = "LEGACY"
    PARTIAL = "PARTIAL"
    STRICT = "STRICT"


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{name} must be a non-empty string, got {value!r}")
    return value


def _require_aware(value: Any, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ContractValidationError(f"{name} must be a datetime, got {value!r}")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ContractValidationError(
            f"{name} must be timezone-aware, got naive {value!r}"
        )
    return value


def _require_date(value: Any, name: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ContractValidationError(f"{name} must be a date, got {value!r}")
    return value


def _require_decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise ContractValidationError(f"{name} must be a decimal, got {value!r}")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ContractValidationError(f"{name} must be a decimal, got {value!r}") from exc
    if not number.is_finite():
        raise ContractValidationError(
            f"{name} must be finite (NaN/Infinity rejected), got {value!r}"
        )
    return number


#: C03 quantizes ranking operands and the score to eight decimal places with
#: half-even rounding, in both evaluators.
_EIGHT_DP = Decimal("1E-8")


def _quantize_eight(value: Decimal) -> Decimal:
    """Round *value* to eight decimal places, half-even.

    The precision is raised for the call so that a large magnitude does not
    fail the quantization instead of being rounded.  The bound has to cover
    the *coefficient* of the result, which for a large magnitude is the
    integer digits plus the eight decimals, not the significant digits of
    the input: ``1E+30`` carries one significant digit and still needs
    thirty nine of them once it is written to eight decimal places.
    """
    if not value.is_finite():
        raise ContractValidationError(
            f"a value to quantize must be finite, got {value!r}"
        )
    with localcontext() as ctx:
        ctx.prec = max(
            28,
            len(value.as_tuple().digits) + 12,
            value.adjusted() + 12,
        )
        return value.quantize(_EIGHT_DP, rounding=ROUND_HALF_EVEN)


def _decimal_exponent(value: Decimal) -> int:
    """The base ten exponent of *value*, or zero when it has none.

    A NaN and an infinity carry the string ``'n'`` or ``'F'`` in place of an
    exponent, so a precision bound that added one to an integer raised a
    ``TypeError`` instead of letting the value reach the quantizer, which is
    where a non finite value is refused as a contract error.
    """
    exponent = value.as_tuple().exponent
    return exponent if isinstance(exponent, int) else 0


def _exact_sum_precision(terms: Sequence[tuple[Decimal, Decimal]]) -> int:
    """Significant digits needed to sum *terms* exactly.

    Each product of two decimals carries at most the sum of their significant
    digits, and the products have to be brought to a common exponent before
    they are added, so the exponent spread counts too.  A bound that ignored
    it would round ``1E+100 + 1`` down to ``1E+100`` and quietly change the
    score.
    """
    exponents = [
        _decimal_exponent(weight) + _decimal_exponent(value)
        for weight, value in terms
    ]
    if not exponents:
        return 28
    lowest = min(exponents)
    digits = 0
    for (weight, value), exponent in zip(terms, exponents):
        digits += (
            len(weight.as_tuple().digits)
            + len(value.as_tuple().digits)
            + (exponent - lowest)
        )
    return max(28, digits + 12)


def _require_quantized(value: Any, name: str) -> Decimal:
    """Require a decimal that is already quantized to eight decimal places.

    The contract refuses an unquantized operand rather than quietly rounding
    it: C03 fixes the quantization in the evaluator, and a value that arrives
    with more precision than the rule allows means the producer and the
    contract disagree about the rule.
    """
    number = _require_decimal(value, name)
    if number != _quantize_eight(number):
        raise ContractValidationError(
            f"{name} must be quantized to eight decimal places with half-even "
            f"rounding, got {value!r}"
        )
    return number


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractValidationError(f"{name} must be an int, got {value!r}")
    if value <= 0:
        raise ContractValidationError(f"{name} must be positive, got {value!r}")
    return value


def _require_non_negative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractValidationError(f"{name} must be an int, got {value!r}")
    if value < 0:
        raise ContractValidationError(f"{name} must not be negative, got {value!r}")
    return value


def _require_fraction(value: Any, name: str) -> Decimal:
    number = _require_decimal(value, name)
    if not (Decimal("0") < number <= Decimal("1")):
        raise ContractValidationError(
            f"{name} must be a fraction in (0, 1], got {value!r}"
        )
    return number


def _require_currency(value: Any, name: str) -> str:
    """Reject an ambiguous currency: exactly three uppercase letters."""
    text = _require_text(value, name)
    if len(text) != 3 or not text.isalpha() or not text.isupper():
        raise ContractValidationError(
            f"{name} must be an unambiguous ISO-4217 style code "
            f"(three uppercase letters), got {value!r}"
        )
    return text


def _require_local_time(value: Any, name: str) -> str:
    text = _require_text(value, name)
    if not _LOCAL_TIME_RE.match(text):
        raise ContractValidationError(
            f"{name} must be a local session time in HH:MM form, got {value!r}"
        )
    return text


def _require_money(value: Any, name: str) -> Money:
    if not isinstance(value, Money):
        raise ContractValidationError(f"{name} must be a Money value, got {value!r}")
    _require_currency(value.currency, f"{name}.currency")
    _require_decimal(value.amount, f"{name}.amount")
    return value


def _require_money_same_currency(*values: Money) -> None:
    currencies = {money.currency for money in values}
    if len(currencies) > 1:
        raise ContractValidationError(
            f"monetary values must share one currency, got {sorted(currencies)}"
        )


def _require_sha256(value: Any, name: str) -> str:
    text = _require_text(value, name)
    if not _SHA256_RE.match(text.lower()):
        raise ContractValidationError(
            f"{name} must be a sha256 hex digest, got {value!r}"
        )
    return text.lower()


def _require_enum(value: Any, enum_cls: type, name: str) -> Any:
    """Refuse a state that is not one of the declared enum members.

    A bare string would otherwise sail through the dataclass and only fail
    much later, at a comparison against a state that never matches.
    """
    if not isinstance(value, enum_cls):
        allowed = [member.value for member in enum_cls]  # type: ignore[attr-defined]
        raise ContractValidationError(
            f"{name} must be one of {allowed}, got {value!r}"
        )
    return value


#: Secret-looking path fragments. C09 forbids credentials, tokens, account
#: secrets and live runtime files from entering a manifest.
_SECRET_PATH_FRAGMENTS = (
    ".env",
    "credential",
    "secret",
    "token",
    "password",
    "apikey",
    "api_key",
)


def _reject_secret_path(path: str, name: str) -> None:
    lowered = path.lower()
    for fragment in _SECRET_PATH_FRAGMENTS:
        if fragment in lowered:
            raise ContractValidationError(
                f"{name} must not reference a credential/secret/live-runtime "
                f"file ({fragment!r} in {path!r})"
            )


# ---------------------------------------------------------------------------
# C01 — market events and historical availability
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MarketObservation(Serializable):
    """C01 envelope around an existing Candle, Quote or Depth.

    * ``event_time`` keeps the original event meaning. Candle timestamps
      remain bucket starts in the stored source.
    * ``interval_end`` is **exclusive**. A closed start-stamped M1 bar at
      09:49 (``interval_start=09:49``, ``interval_end=09:50``) can enter a
      09:50 decision; the 09:50 bar (``interval_end=09:51``) cannot.
    * ``available_at`` comes from captured availability or a manifest
      declared closure/latency policy — it is never invented.
    * ``received_at`` is ``None`` when the capture did not record it.
    """

    schema_version: int
    event_id: str
    source_id: str
    instrument_id: str
    event_time: datetime
    available_at: datetime
    completion: ObservationCompletion
    provenance_ref: str
    payload: Candle | Quote | Depth | dict[str, Any]
    source_sequence: int | None = None
    received_at: datetime | None = None
    interval_start: datetime | None = None
    interval_end: datetime | None = None

    def __post_init__(self) -> None:
        if self.schema_version != CONTRACT_SCHEMA_VERSION:
            raise ContractValidationError(
                f"unsupported MarketObservation schema_version {self.schema_version!r}"
            )
        _require_text(self.event_id, "event_id")
        _require_text(self.source_id, "source_id")
        _require_text(self.instrument_id, "instrument_id")
        _require_text(self.provenance_ref, "provenance_ref")
        _require_enum(self.completion, ObservationCompletion, "completion")
        _require_aware(self.event_time, "event_time")
        _require_aware(self.available_at, "available_at")
        if self.received_at is not None:
            _require_aware(self.received_at, "received_at")
        if self.interval_start is not None:
            _require_aware(self.interval_start, "interval_start")
        if self.interval_end is not None:
            _require_aware(self.interval_end, "interval_end")
        if self.source_sequence is not None:
            _require_non_negative_int(self.source_sequence, "source_sequence")
        if (
            self.interval_start is not None
            and self.interval_end is not None
            and self.interval_end <= self.interval_start
        ):
            raise ContractValidationError(
                "interval_end is exclusive and must be after interval_start "
                f"({self.interval_start!r} >= {self.interval_end!r})"
            )
        if self.interval_start is not None and self.interval_end is None:
            # A bucketed observation without its exclusive end cannot be
            # clipped against a decision watermark, so it may not enter a
            # decision.
            raise ContractValidationError(
                "a bucketed MarketObservation requires interval_end (the "
                "exclusive end of its bucket)"
            )


def is_available_for_decision(
    observation: MarketObservation,
    decision_at: datetime,
    *,
    closed_only: bool = True,
) -> bool:
    """Pure availability check used by every decision path (C01).

    An observation may inform a decision only when

    1. it is closed (forming bars stay display-only) — unless
       ``closed_only`` is turned off for display/warm-up paths,
    2. it was available (``available_at``) at or before the decision instant,
    3. its bucket had already ended (``interval_end``, exclusive) at or
       before the decision instant.

    Rule 3 is what keeps the completed 09:50 bar out of a 09:50 decision
    while the closed 09:49 bar is admitted.
    """
    _require_aware(decision_at, "decision_at")
    if closed_only and observation.completion is not ObservationCompletion.CLOSED:
        return False
    if observation.available_at > decision_at:
        return False
    if observation.interval_end is not None and observation.interval_end > decision_at:
        return False
    if observation.interval_start is not None and observation.interval_start > decision_at:
        return False
    return True


def select_available_observations(
    observations: tuple[MarketObservation, ...] | list[MarketObservation],
    decision_at: datetime,
    *,
    closed_only: bool = True,
) -> tuple[MarketObservation, ...]:
    """Clip *observations* to the ones available at *decision_at* (C01).

    Constituent observations are clipped **before** any aggregation; the
    function returns them in the order given, so a caller can sort by the
    declared stable instrument ordering itself.
    """
    return tuple(
        observation
        for observation in observations
        if is_available_for_decision(observation, decision_at, closed_only=closed_only)
    )


# ---------------------------------------------------------------------------
# C02 — universe, actions and coverage
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class UniverseMember(Serializable):
    """One member of a :class:`UniverseSnapshot`.

    ``valid_to`` is ``None`` for a member that was still valid at the
    snapshot's decision instant.
    """

    instrument_id: str
    symbol: str
    exchange: str
    series: str
    valid_from: datetime
    known_at: datetime
    source_ref: str
    isin: str | None = None
    valid_to: datetime | None = None

    def __post_init__(self) -> None:
        _require_text(self.instrument_id, "instrument_id")
        _require_text(self.symbol, "symbol")
        _require_text(self.exchange, "exchange")
        _require_text(self.series, "series")
        _require_text(self.source_ref, "source_ref")
        _require_aware(self.valid_from, "valid_from")
        _require_aware(self.known_at, "known_at")
        if self.valid_to is not None:
            _require_aware(self.valid_to, "valid_to")
            if self.valid_to < self.valid_from:
                raise ContractValidationError(
                    "valid_to must not precede valid_from "
                    f"({self.valid_from!r} > {self.valid_to!r})"
                )


@dataclass(frozen=True, slots=True)
class UniverseSnapshot(Serializable):
    """C02 point-in-time universe membership.

    Membership must be valid *as of* the decision: ``known_at`` records when
    the membership became knowable, ``membership_hash`` pins the exact
    member set used by a run.
    """

    universe_id: str
    decision_at: datetime
    effective_session: date
    source_version: str
    membership_hash: str
    members: tuple[UniverseMember, ...]

    def __post_init__(self) -> None:
        _require_text(self.universe_id, "universe_id")
        _require_text(self.source_version, "source_version")
        _require_text(self.membership_hash, "membership_hash")
        _require_aware(self.decision_at, "decision_at")
        _require_date(self.effective_session, "effective_session")
        seen: set[str] = set()
        for member in self.members:
            if member.instrument_id in seen:
                raise ContractValidationError(
                    f"duplicate universe member {member.instrument_id!r}"
                )
            seen.add(member.instrument_id)
            if member.known_at > self.decision_at:
                raise ContractValidationError(
                    f"universe member {member.instrument_id!r} became knowable at "
                    f"{member.known_at.isoformat()}, after the decision at "
                    f"{self.decision_at.isoformat()}"
                )
            if member.valid_to is not None and member.valid_to < self.decision_at:
                raise ContractValidationError(
                    f"universe member {member.instrument_id!r} stopped being valid at "
                    f"{member.valid_to.isoformat()}, before the decision at "
                    f"{self.decision_at.isoformat()}"
                )


@dataclass(frozen=True, slots=True)
class CoverageReport(Serializable):
    """C02 coverage of a declared window for a universe snapshot.

    A strict qualification requires a disposition for every historically
    eligible member and complete declared input windows; a documented
    suspension is an *excluded* member with a reason, never a fabricated bar.
    """

    universe_snapshot_id: str
    required_window: tuple[datetime, datetime]
    calendar_version: str
    expected_members: int
    evaluated_members: int
    per_member_status: dict[str, str]
    missing_intervals: tuple[tuple[datetime, datetime], ...]
    excluded_members_with_reason: dict[str, str]
    qualification: QualificationLevel = QualificationLevel.UNQUALIFIED

    def __post_init__(self) -> None:
        _require_text(self.universe_snapshot_id, "universe_snapshot_id")
        _require_text(self.calendar_version, "calendar_version")
        _require_enum(self.qualification, QualificationLevel, "qualification")
        start, end = self.required_window
        _require_aware(start, "required_window[0]")
        _require_aware(end, "required_window[1]")
        if end < start:
            raise ContractValidationError(
                f"required_window end must not precede its start ({start!r} > {end!r})"
            )
        _require_non_negative_int(self.expected_members, "expected_members")
        _require_non_negative_int(self.evaluated_members, "evaluated_members")
        if self.evaluated_members > self.expected_members:
            raise ContractValidationError(
                "evaluated_members must not exceed expected_members "
                f"({self.evaluated_members} > {self.expected_members})"
            )
        for window in self.missing_intervals:
            _require_aware(window[0], "missing_intervals[0]")
            _require_aware(window[1], "missing_intervals[1]")


@dataclass(frozen=True, slots=True)
class ActionEvidence(Serializable):
    """C02 evidence of a corporate action.

    ``known_at`` proves the action was knowable at the decision instant; a
    symbol rename is a mapping, not permission to rewrite historical
    identity.
    """

    action_id: str
    instrument_id: str
    action_type: str
    ex_date: date
    known_at: datetime
    source_ref: str
    source_hash: str
    original_values: dict[str, Any]
    adjustment_policy: str

    def __post_init__(self) -> None:
        _require_text(self.action_id, "action_id")
        _require_text(self.instrument_id, "instrument_id")
        _require_text(self.action_type, "action_type")
        _require_text(self.source_ref, "source_ref")
        _require_text(self.adjustment_policy, "adjustment_policy")
        _require_sha256(self.source_hash, "source_hash")
        _require_date(self.ex_date, "ex_date")
        _require_aware(self.known_at, "known_at")


# ---------------------------------------------------------------------------
# C03 — screening, ranking and selection
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class FeatureDefinition(Serializable):
    """C03 declaration of one feature used by a screen.

    Only registered calculations are accepted; a request cannot supply an
    executable formula.
    """

    feature_id: str
    calculation_id: str
    version: str
    input_field: str
    timeframe: str
    lookback: int
    unit: str
    parameters: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text(self.feature_id, "feature_id")
        _require_text(self.calculation_id, "calculation_id")
        _require_text(self.version, "version")
        _require_text(self.input_field, "input_field")
        _require_text(self.timeframe, "timeframe")
        _require_text(self.unit, "unit")
        _require_non_negative_int(self.lookback, "lookback")


@dataclass(frozen=True, slots=True)
class RankTerm(Serializable):
    """C03 one lexicographic ranking term."""

    feature_id: str
    direction: RankDirection

    def __post_init__(self) -> None:
        _require_text(self.feature_id, "feature_id")
        _require_enum(self.direction, RankDirection, "direction")


@dataclass(frozen=True, slots=True)
class WarmupRequirement(Serializable):
    """C03 warmup needed by a screen before its first decision."""

    feature_id: str
    timeframe: str
    bars: int

    def __post_init__(self) -> None:
        _require_text(self.feature_id, "feature_id")
        _require_text(self.timeframe, "timeframe")
        _require_non_negative_int(self.bars, "bars")


@dataclass(frozen=True, slots=True)
class ScreenExpression(Serializable):
    """C03 explicit nested ``all``/``any`` predicate tree.

    A node is either a branch (``kind`` ``"all"``/``"any"`` with children)
    or a leaf (``kind`` ``"leaf"`` naming a declared feature, one of
    ``gt/gte/lt/lte/eq/between`` and decimal bounds).
    """

    kind: str
    operator: PredicateOperator | None = None
    feature_id: str | None = None
    bounds: tuple[Decimal, ...] = ()
    children: tuple[ScreenExpression, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"all", "any", "leaf"}:
            raise ContractValidationError(
                f"screen expression kind must be 'all', 'any' or 'leaf', "
                f"got {self.kind!r}"
            )
        if self.kind == "leaf":
            if self.operator is None:
                raise ContractValidationError("a leaf expression requires an operator")
            _require_enum(self.operator, PredicateOperator, "operator")
            _require_text(self.feature_id, "feature_id")
            if self.children:
                raise ContractValidationError("a leaf expression cannot have children")
            expected = 2 if self.operator is PredicateOperator.BETWEEN else 1
            if len(self.bounds) != expected:
                raise ContractValidationError(
                    f"operator {self.operator.value!r} requires {expected} bound(s), "
                    f"got {len(self.bounds)}"
                )
            for bound in self.bounds:
                _require_decimal(bound, "bounds")
            if (
                self.operator is PredicateOperator.BETWEEN
                and self.bounds[0] > self.bounds[1]
            ):
                raise ContractValidationError(
                    "a 'between' bound pair must be ordered (lower <= upper)"
                )
        else:
            if not self.children:
                raise ContractValidationError(
                    f"an {self.kind!r} expression requires at least one child"
                )
            if self.operator is not None or self.feature_id is not None or self.bounds:
                raise ContractValidationError(
                    f"an {self.kind!r} expression cannot carry a leaf operator, "
                    "feature or bounds"
                )


@dataclass(frozen=True, slots=True)
class ScreenSpec(Serializable):
    """C03 declarative screen: expression, features, ranking and schedule."""

    id: str
    version: str
    expression: ScreenExpression
    feature_definitions: tuple[FeatureDefinition, ...]
    rank_terms: tuple[RankTerm, ...]
    top_n: int
    decision_schedule: tuple[str, ...]
    warmup_requirements: tuple[WarmupRequirement, ...] = ()
    score_weights: tuple[tuple[str, Decimal], ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.id, "id")
        _require_text(self.version, "version")
        _require_positive_int(self.top_n, "top_n")
        if not self.feature_definitions:
            raise ContractValidationError("a screen must declare its features")
        if not self.rank_terms:
            raise ContractValidationError("a screen must declare its rank terms")
        if not self.decision_schedule:
            raise ContractValidationError("a screen must declare a decision schedule")
        for moment in self.decision_schedule:
            _require_local_time(moment, "decision_schedule entry")
        declared = {definition.feature_id for definition in self.feature_definitions}
        for term in self.rank_terms:
            if term.feature_id not in declared:
                raise ContractValidationError(
                    f"rank term {term.feature_id!r} is not a declared feature"
                )
        for requirement in self.warmup_requirements:
            if requirement.feature_id not in declared:
                raise ContractValidationError(
                    f"warmup requirement {requirement.feature_id!r} is not a "
                    "declared feature"
                )
        for feature_id in self._expression_features(self.expression):
            if feature_id not in declared:
                raise ContractValidationError(
                    f"expression references undeclared feature {feature_id!r}"
                )
        weighted: set[str] = set()
        for entry in self.score_weights:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ContractValidationError(
                    "a score weight must be a (feature_id, weight) pair, got "
                    f"{entry!r}"
                )
            feature_id, weight = entry
            if feature_id not in declared:
                raise ContractValidationError(
                    f"score weight {feature_id!r} is not a declared feature"
                )
            if feature_id in weighted:
                raise ContractValidationError(
                    f"duplicate score weight for feature {feature_id!r}"
                )
            weighted.add(feature_id)
            _require_quantized(weight, f"score_weights[{feature_id!r}]")

    def expected_score(self, values: dict[str, Decimal]) -> Decimal | None:
        """The score C03 defines for one row, or ``None`` when it has none.

        An optional score is a configured weighted sum of explicitly declared
        features, so the score is computed from the declared weights and the
        row's own feature values, quantized to eight decimal places with
        half-even rounding. A screen that declares no weights has no score,
        and a row whose weighted feature is missing has an unknown score, not
        a zero: a missing value is UNKNOWN, never a disguised zero.

        Parameters
        ----------
        values:
            The row's feature values, keyed by feature id.

        Returns
        -------
        Decimal or None
            The expected score, or ``None`` when the screen declares no
            weights or a weighted feature is missing from *values*.
        """
        if not self.score_weights:
            return None
        terms: list[tuple[Decimal, Decimal]] = []
        for feature_id, weight in self.score_weights:
            value = values.get(feature_id)
            if value is None:
                return None
            terms.append((weight, value))
        with localcontext() as ctx:
            ctx.prec = _exact_sum_precision(terms)
            total = Decimal(0)
            for weight, value in terms:
                total += weight * value
        return _quantize_eight(total)

    @staticmethod
    def _expression_features(expression: ScreenExpression) -> list[str]:
        if expression.kind == "leaf":
            return [cast(str, expression.feature_id)]
        found: list[str] = []
        for child in expression.children:
            found.extend(ScreenSpec._expression_features(child))
        return found


def verify_screen_row_score(spec: ScreenSpec, row: ScreenRow) -> None:
    """Check one row's score against the screen that produced it.

    A score is a configured weighted sum of declared features, so it is not a
    free number: it has to be the sum the screen's own weights define. This is
    the check that makes an emitted score auditable, and it is where a
    producer that mixed units or rounded differently is caught.

    Raises
    ------
    ContractValidationError
        When the row carries a score the screen does not define, carries no
        score while the screen defines one, or carries a score that differs
        from the weighted sum.
    """
    if not spec.score_weights:
        if row.score is not None:
            raise ContractValidationError(
                f"row {row.instrument_id!r} carries a score but the screen "
                "declares no score weights"
            )
        return
    missing = sorted(
        feature_id
        for feature_id, _ in spec.score_weights
        if row.values.get(feature_id) is None
    )
    if missing:
        # A missing feature is UNKNOWN, so the score is unknown too.  A row
        # that carries a score here carries one nothing can check, which is
        # the thing this function exists to catch.
        if row.score is not None:
            raise ContractValidationError(
                f"row {row.instrument_id!r} carries a score but the weighted "
                f"feature(s) {missing} are missing, so the score cannot be "
                "verified against the screen's weighted sum"
            )
        return
    expected = spec.expected_score(row.values)
    if row.score is None:
        raise ContractValidationError(
            f"row {row.instrument_id!r} carries no score while the screen "
            "declares score weights"
        )
    if row.score != expected:
        raise ContractValidationError(
            f"row {row.instrument_id!r} carries score {row.score}, which is not "
            f"the screen's weighted sum {expected}"
        )


@dataclass(frozen=True, slots=True)
class ScreenRow(Serializable):
    """C03 one instrument's evaluation inside a screen result.

    A missing feature is UNKNOWN, not FALSE disguised as zero: an
    unavailable row carries a reason and can never be eligible.

    The feature values and the score are quantized to eight decimal places
    with half-even rounding, the rule C03 fixes for the ranking operands and
    the score, so two runs of the same screen cannot differ in the ninth
    decimal and still both satisfy the contract.
    """

    instrument_id: str
    eligible: bool
    values: dict[str, Decimal] = field(default_factory=dict)
    score: Decimal | None = None
    predicate_results: dict[str, bool] = field(default_factory=dict)
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.instrument_id, "instrument_id")
        for name, value in self.values.items():
            _require_quantized(value, f"values[{name!r}]")
        if self.score is not None:
            _require_quantized(self.score, "score")
        if self.unavailable_reason is not None:
            _require_text(self.unavailable_reason, "unavailable_reason")
            if self.eligible:
                raise ContractValidationError(
                    "a row with an unavailable_reason must not be eligible"
                )
            if self.score is not None:
                raise ContractValidationError(
                    "a row with an unavailable_reason must not carry a score"
                )
        elif not self.eligible and not self.predicate_results:
            raise ContractValidationError(
                "an ineligible row must record why (predicate_results or "
                "unavailable_reason)"
            )


@dataclass(frozen=True, slots=True)
class ScreenResult(Serializable):
    """C03 evaluation of one screen at one decision instant."""

    screen_id: str
    decision_at: datetime
    universe_snapshot_id: str
    coverage_id: str
    feature_snapshot_hash: str
    rows: tuple[ScreenRow, ...]
    qualification: QualificationLevel = QualificationLevel.UNQUALIFIED

    def __post_init__(self) -> None:
        _require_text(self.screen_id, "screen_id")
        _require_text(self.universe_snapshot_id, "universe_snapshot_id")
        _require_text(self.coverage_id, "coverage_id")
        _require_text(self.feature_snapshot_hash, "feature_snapshot_hash")
        _require_enum(self.qualification, QualificationLevel, "qualification")
        _require_aware(self.decision_at, "decision_at")
        seen: set[str] = set()
        for row in self.rows:
            if row.instrument_id in seen:
                raise ContractValidationError(
                    f"duplicate screen row {row.instrument_id!r}"
                )
            seen.add(row.instrument_id)


@dataclass(frozen=True, slots=True)
class Selection(Serializable):
    """C03 ranked and selected instruments for one decision instant."""

    selection_id: str
    decision_at: datetime
    screen_result_ids: tuple[str, ...]
    policy_version: str
    ranked_instrument_ids: tuple[str, ...]
    selected_instrument_ids: tuple[str, ...]
    top_n: int
    exclusions: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text(self.selection_id, "selection_id")
        _require_text(self.policy_version, "policy_version")
        _require_aware(self.decision_at, "decision_at")
        if not self.screen_result_ids:
            raise ContractValidationError("a selection must reference its screens")
        _require_positive_int(self.top_n, "top_n")
        if len(self.selected_instrument_ids) > self.top_n:
            raise ContractValidationError(
                f"selected {len(self.selected_instrument_ids)} instruments for "
                f"top_n={self.top_n}"
            )
        if len(set(self.ranked_instrument_ids)) != len(self.ranked_instrument_ids):
            raise ContractValidationError("ranked_instrument_ids must be unique")
        if len(set(self.selected_instrument_ids)) != len(self.selected_instrument_ids):
            raise ContractValidationError("selected_instrument_ids must be unique")
        unknown = set(self.selected_instrument_ids) - set(self.ranked_instrument_ids)
        if unknown:
            raise ContractValidationError(
                f"selected instruments missing from the ranking: {sorted(unknown)}"
            )


# ---------------------------------------------------------------------------
# C04 — strategy initialization, events and order intents
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Binding(Serializable):
    """C04 binding of a strategy artifact to a selection and an account."""

    binding_id: str
    strategy_artifact_id: str
    instrument_ids: tuple[str, ...]
    selection_id: str
    account_id: str
    budget_id: str
    lifecycle: BindingLifecycle
    warmup_watermark: datetime
    parameter_hash: str

    def __post_init__(self) -> None:
        _require_text(self.binding_id, "binding_id")
        _require_text(self.strategy_artifact_id, "strategy_artifact_id")
        _require_text(self.selection_id, "selection_id")
        _require_text(self.account_id, "account_id")
        _require_text(self.budget_id, "budget_id")
        _require_text(self.parameter_hash, "parameter_hash")
        _require_enum(self.lifecycle, BindingLifecycle, "lifecycle")
        _require_aware(self.warmup_watermark, "warmup_watermark")
        if not self.instrument_ids:
            raise ContractValidationError("a binding must name its instruments")
        if len(set(self.instrument_ids)) != len(self.instrument_ids):
            raise ContractValidationError("instrument_ids must be unique")


@dataclass(frozen=True, slots=True)
class DecisionContext(Serializable):
    """C04 immutable context handed to a strategy at one decision instant."""

    decision_at: datetime
    observation_watermark: datetime
    selection_id: str
    account_equity_snapshot_id: str
    immutable_market_view: tuple[MarketObservation, ...] = ()
    attributed_positions: tuple[AttributedLot, ...] = ()

    def __post_init__(self) -> None:
        _require_aware(self.decision_at, "decision_at")
        _require_aware(self.observation_watermark, "observation_watermark")
        _require_text(self.selection_id, "selection_id")
        _require_text(self.account_equity_snapshot_id, "account_equity_snapshot_id")
        if self.observation_watermark > self.decision_at:
            raise ContractValidationError(
                "observation_watermark must not be after decision_at "
                f"({self.observation_watermark!r} > {self.decision_at!r})"
            )


@dataclass(frozen=True, slots=True)
class IntentEnvelope(Serializable):
    """C04 order intent envelope.

    Identifiers are deterministically derived from manifest, binding and
    decision sequence so a replay can reproduce them.
    """

    intent_id: str
    binding_id: str
    selection_id: str
    decision_sequence: int
    decision_at: datetime
    observation_watermark: datetime
    request: OrderRequest

    def __post_init__(self) -> None:
        _require_text(self.intent_id, "intent_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.selection_id, "selection_id")
        _require_non_negative_int(self.decision_sequence, "decision_sequence")
        _require_aware(self.decision_at, "decision_at")
        _require_aware(self.observation_watermark, "observation_watermark")
        if not isinstance(self.request, OrderRequest):
            raise ContractValidationError(
                f"request must be an OrderRequest, got {self.request!r}"
            )
        if self.observation_watermark > self.decision_at:
            raise ContractValidationError(
                "observation_watermark must not be after decision_at "
                f"({self.observation_watermark!r} > {self.decision_at!r})"
            )


# ---------------------------------------------------------------------------
# C05 — risk decisions and capital reservations
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ResearchRiskDecision(Serializable):
    """C05 verdict of the risk gate for one intent.

    This is the *contract* verdict; the OMS event of the same name
    (:class:`tradex_domain.events.RiskDecision`) stays the bus-level
    approval record.
    """

    intent_id: str
    account_id: str
    binding_id: str
    snapshot_sequence: int
    policy_version: str
    allowed: bool
    reason_codes: tuple[str, ...]
    permitted_quantity: Decimal
    required_cash: Money
    fee_buffer: Money
    required_margin: Money
    stop_risk: Money
    position_slots: int
    halt_epoch: int
    reservation_id: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.intent_id, "intent_id")
        _require_text(self.account_id, "account_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.policy_version, "policy_version")
        _require_non_negative_int(self.snapshot_sequence, "snapshot_sequence")
        _require_non_negative_int(self.halt_epoch, "halt_epoch")
        _require_non_negative_int(self.position_slots, "position_slots")
        quantity = _require_decimal(self.permitted_quantity, "permitted_quantity")
        if quantity < 0:
            raise ContractValidationError(
                f"permitted_quantity must not be negative, got {quantity!r}"
            )
        for name, money in (
            ("required_cash", self.required_cash),
            ("fee_buffer", self.fee_buffer),
            ("required_margin", self.required_margin),
            ("stop_risk", self.stop_risk),
        ):
            _require_money(money, name)
        if not self.allowed and not self.reason_codes:
            raise ContractValidationError(
                "a refused ResearchRiskDecision must carry at least one reason code"
            )


@dataclass(frozen=True, slots=True)
class Reservation(Serializable):
    """C05 capital reservation.

    The state is one of ``RESERVED``, ``DISPATCHING``, ``WORKING``,
    ``UNKNOWN``, ``RELEASED``. ``UNKNOWN`` keeps the commitment: an
    unresolved dispatch is never silently released and never resubmitted.
    """

    reservation_id: str
    intent_id: str
    account_id: str
    binding_id: str
    cash: Money
    margin: Money
    stop_risk: Money
    remaining_quantity: Decimal
    slot_instrument_id: str
    state: ReservationState
    event_sequence: int
    halt_epoch: int

    def __post_init__(self) -> None:
        _require_text(self.reservation_id, "reservation_id")
        _require_text(self.intent_id, "intent_id")
        _require_text(self.account_id, "account_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.slot_instrument_id, "slot_instrument_id")
        _require_money(self.cash, "cash")
        _require_money(self.margin, "margin")
        _require_money(self.stop_risk, "stop_risk")
        _require_enum(self.state, ReservationState, "state")
        quantity = _require_decimal(self.remaining_quantity, "remaining_quantity")
        if quantity < 0:
            raise ContractValidationError(
                f"remaining_quantity must not be negative, got {quantity!r}"
            )
        _require_non_negative_int(self.event_sequence, "event_sequence")
        _require_non_negative_int(self.halt_epoch, "halt_epoch")
        if self.state is ReservationState.RELEASED and quantity != 0:
            raise ContractValidationError(
                "a RELEASED reservation must not keep remaining quantity "
                f"({quantity!r})"
            )


# ---------------------------------------------------------------------------
# C06 — execution, fills and fees
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ExecutionReport(Serializable):
    """C06 one venue execution report.

    A zero-fill acknowledgement leaves the order working: ``leaves_qty``
    stays positive. Venue order IDs are mapped, never compared literally.
    """

    account_id: str
    intent_id: str
    logical_order_id: str
    report_id: str
    observed_at: datetime
    status: OrderStatus
    cumulative_qty: Decimal
    leaves_qty: Decimal
    source_ref: str
    venue_order_id: str | None = None
    report_sequence: int | None = None
    fill: Fill | None = None
    rejection_reason: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.account_id, "account_id")
        _require_text(self.intent_id, "intent_id")
        _require_text(self.logical_order_id, "logical_order_id")
        _require_text(self.report_id, "report_id")
        _require_text(self.source_ref, "source_ref")
        _require_aware(self.observed_at, "observed_at")
        _require_enum(self.status, OrderStatus, "status")
        cumulative = _require_decimal(self.cumulative_qty, "cumulative_qty")
        leaves = _require_decimal(self.leaves_qty, "leaves_qty")
        if cumulative < 0 or leaves < 0:
            raise ContractValidationError(
                "cumulative_qty and leaves_qty must not be negative"
            )
        if self.report_sequence is not None:
            _require_non_negative_int(self.report_sequence, "report_sequence")
        if self.status is OrderStatus.REJECTED and not self.rejection_reason:
            raise ContractValidationError(
                "a rejected ExecutionReport must carry a rejection_reason"
            )


@dataclass(frozen=True, slots=True)
class FeeComponent(Serializable):
    """C06 one itemized fee line of a charged fill."""

    code: str
    amount: Money
    taxable_base: Decimal
    rounding_rule: str
    evidence_ref: str

    def __post_init__(self) -> None:
        _require_text(self.code, "code")
        _require_money(self.amount, "amount")
        _require_decimal(self.taxable_base, "taxable_base")
        _require_text(self.rounding_rule, "rounding_rule")
        _require_text(self.evidence_ref, "evidence_ref")


@dataclass(frozen=True, slots=True)
class ChargedFill(Serializable):
    """C06 envelope of a booked fill with the fee actually charged.

    This is a projection of the existing booked event, not a second fill
    ledger: the charged total and its itemization are persisted so recovery
    never reprices an old fill with a newer schedule.
    """

    fill: Fill
    logical_order_id: str
    intent_id: str
    binding_id: str
    fee_amount: Money
    fee_components: tuple[FeeComponent, ...]
    fee_schedule_id: str
    booking_sequence: int

    def __post_init__(self) -> None:
        if not isinstance(self.fill, Fill):
            raise ContractValidationError(f"fill must be a Fill, got {self.fill!r}")
        _require_text(self.logical_order_id, "logical_order_id")
        _require_text(self.intent_id, "intent_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.fee_schedule_id, "fee_schedule_id")
        _require_non_negative_int(self.booking_sequence, "booking_sequence")
        _require_money(self.fee_amount, "fee_amount")
        total = Decimal("0")
        for component in self.fee_components:
            _require_money(component.amount, "fee component amount")
            total += component.amount.amount
        if total != self.fee_amount.amount:
            raise ContractValidationError(
                "fee_amount must equal the sum of its fee components "
                f"({self.fee_amount.amount} != {total})"
            )
        if not self.fee_components and self.fee_amount.amount != 0:
            raise ContractValidationError(
                "a non-zero fee must carry its itemization (fee_components)"
            )


# ---------------------------------------------------------------------------
# C07 — positions, portfolio equity, trades and metrics
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class AttributedLot(Serializable):
    """C07 attribution of an open lot to one strategy binding.

    A projection of the same fills the broker net position is built from:
    one ``Position.strategy_id`` cannot represent several strategies.
    """

    account_id: str
    binding_id: str
    instrument_id: str
    opening_fill_id: str
    open_quantity: Decimal
    entry_price: Decimal
    remaining_entry_fee: Money
    realized_gross: Money
    allocated_fees: Money

    def __post_init__(self) -> None:
        _require_text(self.account_id, "account_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.instrument_id, "instrument_id")
        _require_text(self.opening_fill_id, "opening_fill_id")
        quantity = _require_decimal(self.open_quantity, "open_quantity")
        if quantity < 0:
            raise ContractValidationError(
                f"open_quantity must not be negative, got {quantity!r}"
            )
        _require_decimal(self.entry_price, "entry_price")
        _require_money(self.remaining_entry_fee, "remaining_entry_fee")
        _require_money(self.realized_gross, "realized_gross")
        _require_money(self.allocated_fees, "allocated_fees")
        if self.remaining_entry_fee.amount < 0:
            raise ContractValidationError("remaining_entry_fee must not be negative")
        if self.allocated_fees.amount < 0:
            raise ContractValidationError("allocated_fees must not be negative")


@dataclass(frozen=True, slots=True)
class EquityPoint(Serializable):
    """C07 one sampled portfolio equity observation.

    Sampled once after all events at an observation boundary, with actual
    timestamps. The cash identity is the authority:
    ``net_equity == cash + positions_value``.
    """

    account_id: str
    timestamp: datetime
    sequence: int
    cash: Money
    positions_value: Money
    net_equity: Money
    cumulative_fees: Money
    external_flows: Money
    mark_provenance: str
    stale_marks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.account_id, "account_id")
        _require_text(self.mark_provenance, "mark_provenance")
        _require_aware(self.timestamp, "timestamp")
        _require_non_negative_int(self.sequence, "sequence")
        for name, money in (
            ("cash", self.cash),
            ("positions_value", self.positions_value),
            ("net_equity", self.net_equity),
            ("cumulative_fees", self.cumulative_fees),
            ("external_flows", self.external_flows),
        ):
            _require_money(money, name)
        _require_money_same_currency(
            self.cash, self.positions_value, self.net_equity
        )
        if self.net_equity.amount != self.cash.amount + self.positions_value.amount:
            raise ContractValidationError(
                "net_equity must equal cash + positions_value "
                f"({self.net_equity.amount} != "
                f"{self.cash.amount + self.positions_value.amount})"
            )


@dataclass(frozen=True, slots=True)
class FillAllocation(Serializable):
    """C07 one fill's share of a trade."""

    fill_id: str
    quantity: Decimal
    price: Decimal
    fee: Money

    def __post_init__(self) -> None:
        _require_text(self.fill_id, "fill_id")
        quantity = _require_decimal(self.quantity, "quantity")
        if quantity <= 0:
            raise ContractValidationError(
                f"allocation quantity must be positive, got {quantity!r}"
            )
        _require_decimal(self.price, "price")
        _require_money(self.fee, "fee")


@dataclass(frozen=True, slots=True)
class TradeRecord(Serializable):
    """C07 a closed round trip of one instrument for one binding."""

    trade_id: str
    account_id: str
    binding_id: str
    instrument_id: str
    entry_fill_allocations: tuple[FillAllocation, ...]
    exit_fill_allocations: tuple[FillAllocation, ...]
    quantity: Decimal
    entry_time: datetime
    exit_time: datetime
    gross_pnl: Money
    entry_fees: Money
    exit_fees: Money
    costs: Money
    net_pnl: Money

    def __post_init__(self) -> None:
        _require_text(self.trade_id, "trade_id")
        _require_text(self.account_id, "account_id")
        _require_text(self.binding_id, "binding_id")
        _require_text(self.instrument_id, "instrument_id")
        quantity = _require_decimal(self.quantity, "quantity")
        if quantity <= 0:
            raise ContractValidationError(
                f"trade quantity must be positive, got {quantity!r}"
            )
        if not self.entry_fill_allocations or not self.exit_fill_allocations:
            raise ContractValidationError(
                "a TradeRecord must carry its entry and exit fill allocations"
            )
        _require_aware(self.entry_time, "entry_time")
        _require_aware(self.exit_time, "exit_time")
        if self.exit_time < self.entry_time:
            raise ContractValidationError(
                f"exit_time must not precede entry_time ({self.exit_time!r})"
            )
        for name, money in (
            ("gross_pnl", self.gross_pnl),
            ("entry_fees", self.entry_fees),
            ("exit_fees", self.exit_fees),
            ("costs", self.costs),
            ("net_pnl", self.net_pnl),
        ):
            _require_money(money, name)
        _require_money_same_currency(
            self.gross_pnl, self.entry_fees, self.exit_fees, self.costs, self.net_pnl
        )


@dataclass(frozen=True, slots=True)
class MetricValue(Serializable):
    """C07 one metric with its unit, basis and sample window.

    An unavailable metric is ``value=None`` **with** a reason — never a
    zero. NaN and infinity are rejected: no NaN or infinity is a valid JSON
    metric.
    """

    value: Decimal | None
    unit: str
    basis: str
    sample_start: datetime
    sample_end: datetime
    sample_count: int
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.unit, "unit")
        _require_text(self.basis, "basis")
        _require_aware(self.sample_start, "sample_start")
        _require_aware(self.sample_end, "sample_end")
        if self.sample_end < self.sample_start:
            raise ContractValidationError(
                f"sample_end must not precede sample_start ({self.sample_end!r})"
            )
        _require_non_negative_int(self.sample_count, "sample_count")
        if self.value is None:
            if not self.unavailable_reason:
                raise ContractValidationError(
                    "an unavailable metric needs an unavailable_reason"
                )
            return
        number = _require_decimal(self.value, "value")
        if not number.is_finite():
            raise ContractValidationError(
                f"metric value must be finite (NaN/Infinity rejected), got {self.value!r}"
            )
        if self.unavailable_reason is not None:
            raise ContractValidationError(
                "a metric with a value must not carry an unavailable_reason"
            )


# ---------------------------------------------------------------------------
# C08 — replay and recovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ReplayEnvelope(Serializable):
    """C08 one durable journal entry.

    ``previous_hash``/``payload_hash`` chain the stream; the order is
    monotonic per account stream.
    """

    schema_version: int
    account_scope: str
    stream_id: str
    sequence: int
    event_id: str
    event_time: datetime
    available_at: datetime
    event_type: str
    payload: dict[str, Any]
    previous_hash: str
    payload_hash: str
    provenance_ref: str
    causation_id: str | None = None
    correlation_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != CONTRACT_SCHEMA_VERSION:
            raise ContractValidationError(
                f"unsupported ReplayEnvelope schema_version {self.schema_version!r}"
            )
        _require_text(self.account_scope, "account_scope")
        _require_text(self.stream_id, "stream_id")
        _require_text(self.event_id, "event_id")
        _require_text(self.event_type, "event_type")
        _require_text(self.previous_hash, "previous_hash")
        _require_text(self.payload_hash, "payload_hash")
        _require_text(self.provenance_ref, "provenance_ref")
        _require_aware(self.event_time, "event_time")
        _require_aware(self.available_at, "available_at")
        _require_non_negative_int(self.sequence, "sequence")


@dataclass(frozen=True, slots=True)
class PositionChange(Serializable):
    """C08 one position correction inside an economic correction."""

    instrument_id: str
    quantity_delta: Decimal
    marked_price: Decimal | None = None

    def __post_init__(self) -> None:
        _require_text(self.instrument_id, "instrument_id")
        _require_decimal(self.quantity_delta, "quantity_delta")
        if self.marked_price is not None:
            _require_decimal(self.marked_price, "marked_price")


@dataclass(frozen=True, slots=True)
class EconomicCorrection(Serializable):
    """C08 an approved correction of the economic projection.

    ``expected_projection_sequence`` is checked again at commit: a stale
    correction is refused rather than applied over intervening fills.
    """

    correction_id: str
    account_scope: str
    snapshot_ref: str
    expected_projection_sequence: int
    position_changes: tuple[PositionChange, ...]
    cash_change: Money
    reason: str
    approval_ref: str
    created_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.correction_id, "correction_id")
        _require_text(self.account_scope, "account_scope")
        _require_text(self.snapshot_ref, "snapshot_ref")
        _require_text(self.reason, "reason")
        _require_text(self.approval_ref, "approval_ref")
        _require_non_negative_int(
            self.expected_projection_sequence, "expected_projection_sequence"
        )
        _require_money(self.cash_change, "cash_change")
        _require_aware(self.created_at, "created_at")


# ---------------------------------------------------------------------------
# C09 — experiment inputs (the manifest itself lives in tradex_strategy)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class InputFile(Serializable):
    """C09 one immutable input file of an experiment.

    Input files are checked before and after a run: mutating a file without
    changing its path invalidates the run.
    """

    path: str
    sha256: str
    bytes: int

    def __post_init__(self) -> None:
        _require_text(self.path, "path")
        _require_sha256(self.sha256, "sha256")
        _require_non_negative_int(self.bytes, "bytes")
        if self.path.startswith("/") or self.path.startswith("\\"):
            raise ContractValidationError(
                f"input file path must be relative, got {self.path!r}"
            )
        if ".." in self.path.replace("\\", "/").split("/"):
            raise ContractValidationError(
                f"input file path must not traverse upwards, got {self.path!r}"
            )
        _reject_secret_path(self.path, "path")


#: Hash-bearing inputs a *strict* experiment manifest must carry (C09). A
#: manifest that is missing any of them cannot claim strict provenance.
REQUIRED_STRICT_HASHES: tuple[str, ...] = (
    "source_tree_hash",
    "dependency_lock_hash",
    "data_snapshot_id",
    "universe_membership_hash",
    "calendar_version_hash",
    "action_evidence_hash",
    "screen_spec_hash",
    "selection_policy_hash",
)


def require_strict_input_hashes(hashes: dict[str, str]) -> None:
    """Reject a strict manifest that is missing an input hash (C09).

    ``hashes`` maps the C09 field names to their values. Every name in
    :data:`REQUIRED_STRICT_HASHES` must be present and non-blank; a missing
    hash is a refusal, not a warning, because a run without it cannot be
    reproduced or attributed.
    """
    missing = [
        name
        for name in REQUIRED_STRICT_HASHES
        if not str(hashes.get(name, "") or "").strip()
    ]
    if missing:
        raise ContractValidationError(
            f"strict input hashes are missing: {sorted(missing)}"
        )


# ---------------------------------------------------------------------------
# C10 — research job request/response shapes
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class StrategyBudget(Serializable):
    """C10 per-strategy capital and open-risk budget."""

    budget_id: str
    capital_fraction: Decimal
    open_risk_fraction: Decimal

    def __post_init__(self) -> None:
        _require_text(self.budget_id, "budget_id")
        _require_fraction(self.capital_fraction, "capital_fraction")
        _require_fraction(self.open_risk_fraction, "open_risk_fraction")


@dataclass(frozen=True, slots=True)
class RiskPolicy(Serializable):
    """C10 account and strategy risk policy.

    The reference policy is long-only cash equity with no leverage. A
    leverage other than 1 or a side policy other than ``LONG_ONLY`` is
    refused — those are assumptions that must never be inferred silently.
    """

    risk_fraction: Decimal
    max_open_risk_fraction: Decimal
    max_position_slots: int
    max_instrument_notional_fraction: Decimal
    max_session_loss_fraction: Decimal
    max_equity_drawdown_fraction: Decimal
    leverage: Decimal = REFERENCE_LEVERAGE
    side_policy: SidePolicy = SidePolicy.LONG_ONLY
    strategy_budgets: tuple[StrategyBudget, ...] = ()

    def __post_init__(self) -> None:
        _require_fraction(self.risk_fraction, "risk_fraction")
        _require_fraction(self.max_open_risk_fraction, "max_open_risk_fraction")
        _require_fraction(
            self.max_instrument_notional_fraction, "max_instrument_notional_fraction"
        )
        _require_fraction(self.max_session_loss_fraction, "max_session_loss_fraction")
        _require_fraction(
            self.max_equity_drawdown_fraction, "max_equity_drawdown_fraction"
        )
        _require_positive_int(self.max_position_slots, "max_position_slots")
        leverage = _require_decimal(self.leverage, "leverage")
        if leverage != REFERENCE_LEVERAGE:
            raise ContractValidationError(
                f"the reference risk policy forbids leverage, got {leverage!r}"
            )
        _require_enum(self.side_policy, SidePolicy, "side_policy")
        if self.side_policy is not SidePolicy.LONG_ONLY:
            raise ContractValidationError(
                f"the reference risk policy is long-only, got {self.side_policy!r}"
            )
        total = sum(
            (budget.capital_fraction for budget in self.strategy_budgets),
            Decimal("0"),
        )
        if total > Decimal("1"):
            raise ContractValidationError(
                f"strategy capital fractions must sum to at most one, got {total}"
            )
        budget_ids: set[str] = set()
        for budget in self.strategy_budgets:
            if budget.budget_id in budget_ids:
                raise ContractValidationError(
                    f"duplicate strategy budget id {budget.budget_id!r}"
                )
            budget_ids.add(budget.budget_id)


@dataclass(frozen=True, slots=True)
class SelectionPolicy(Serializable):
    """C10 rule used to combine screens and rank the survivors."""

    combine: SelectionCombine
    rank_terms: tuple[RankTerm, ...]
    top_n: int

    def __post_init__(self) -> None:
        _require_enum(self.combine, SelectionCombine, "combine")
        if not self.rank_terms:
            raise ContractValidationError("a selection policy must declare rank terms")
        _require_positive_int(self.top_n, "top_n")


@dataclass(frozen=True, slots=True)
class StrategyBindingSpec(Serializable):
    """C10 one strategy binding requested by a run."""

    strategy_artifact_id: str
    parameter_hash: str
    screen_ids: tuple[str, ...]
    budget_id: str

    def __post_init__(self) -> None:
        _require_text(self.strategy_artifact_id, "strategy_artifact_id")
        _require_text(self.parameter_hash, "parameter_hash")
        _require_text(self.budget_id, "budget_id")
        if not self.screen_ids:
            raise ContractValidationError("a strategy binding must name its screens")


@dataclass(frozen=True, slots=True)
class ValidationPlan(Serializable):
    """C10 optional validation plan.

    Omitting the plan means validation is ``NOT_RUN`` — never ``PASSED``.
    """

    split_definition: str
    parameter_grid: tuple[str, ...]
    search_budget: int
    seed: int
    warmup_policy: str
    embargo_policy: str
    cost_stress_policy_id: str

    def __post_init__(self) -> None:
        _require_text(self.split_definition, "split_definition")
        _require_text(self.warmup_policy, "warmup_policy")
        _require_text(self.embargo_policy, "embargo_policy")
        _require_text(self.cost_stress_policy_id, "cost_stress_policy_id")
        _require_positive_int(self.search_budget, "search_budget")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ContractValidationError(f"seed must be an int, got {self.seed!r}")


#: Client-supplied fields a RunSpec may never carry. The browser cannot
#: submit a fabricated manifest hash or a promotion verdict (C10).
FORBIDDEN_CLIENT_FIELDS: frozenset[str] = frozenset({
    "promotion",
    "promotion_flag",
    "promotion_verdict",
    "promote",
    "promoted",
    "qualification",
    "qualified",
    "manifest_hash",
    "validation_verdict",
    "verdict",
})


@dataclass(frozen=True, slots=True)
class RunSpec(Serializable):
    """C10 the exact research run request shape.

    Every field is required unless the blueprint marks it optional. The
    request is a *request*: it never carries a qualification verdict, a
    manifest hash or a promotion flag — those are computed by the worker
    from resolved evidence.
    """

    schema_version: int
    mode: RunMode
    input_snapshot_id: str
    session_start: date
    session_end: date
    timezone: str
    universe_id: str
    membership_version: str
    calendar_version: str
    action_evidence_version: str
    coverage_policy: CoveragePolicy
    screen_specs: tuple[ScreenSpec, ...]
    selection_policy: SelectionPolicy
    strategy_bindings: tuple[StrategyBindingSpec, ...]
    initial_capital: Money
    risk_policy: RiskPolicy
    decision_schedule: tuple[str, ...]
    square_off_at: str
    risk_reward_ratio: Decimal
    availability_policy_id: str
    execution_policy_id: str
    fee_schedule_ids: tuple[str, ...]
    validation_plan: ValidationPlan | None = None
    benchmark_snapshot_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != CONTRACT_SCHEMA_VERSION:
            raise ContractValidationError(
                f"unsupported RunSpec schema_version {self.schema_version!r}"
            )
        _require_enum(self.mode, RunMode, "mode")
        _require_enum(self.coverage_policy, CoveragePolicy, "coverage_policy")
        _require_text(self.input_snapshot_id, "input_snapshot_id")
        _require_text(self.universe_id, "universe_id")
        _require_text(self.membership_version, "membership_version")
        _require_text(self.calendar_version, "calendar_version")
        _require_text(self.action_evidence_version, "action_evidence_version")
        _require_text(self.timezone, "timezone")
        _require_text(self.availability_policy_id, "availability_policy_id")
        _require_text(self.execution_policy_id, "execution_policy_id")
        _require_date(self.session_start, "session_start")
        _require_date(self.session_end, "session_end")
        if self.session_end < self.session_start:
            raise ContractValidationError(
                f"session_end must not precede session_start "
                f"({self.session_end!r} < {self.session_start!r})"
            )
        if not self.screen_specs:
            raise ContractValidationError("screen_specs must not be empty")
        for spec in self.screen_specs:
            _require_positive_int(spec.top_n, "screen_specs[].top_n")
        _require_positive_int(self.selection_policy.top_n, "selection_policy.top_n")
        if not self.strategy_bindings:
            raise ContractValidationError("strategy_bindings must not be empty")
        if not self.decision_schedule:
            raise ContractValidationError("decision_schedule must not be empty")
        for moment in self.decision_schedule:
            _require_local_time(moment, "decision_schedule entry")
        _require_local_time(self.square_off_at, "square_off_at")
        ratio = _require_decimal(self.risk_reward_ratio, "risk_reward_ratio")
        if ratio <= 0:
            raise ContractValidationError(
                f"risk_reward_ratio must be positive, got {ratio!r}"
            )
        if not self.fee_schedule_ids:
            raise ContractValidationError("fee_schedule_ids must not be empty")
        for fee_schedule_id in self.fee_schedule_ids:
            _require_text(fee_schedule_id, "fee_schedule_ids entry")
        _require_money(self.initial_capital, "initial_capital")
        if self.initial_capital.currency != REFERENCE_CURRENCY:
            raise ContractValidationError(
                "initial_capital.currency must be explicit and unambiguous "
                f"({REFERENCE_CURRENCY}), got {self.initial_capital.currency!r}"
            )
        if self.initial_capital.amount <= 0:
            raise ContractValidationError(
                f"initial_capital.amount must be positive, got "
                f"{self.initial_capital.amount!r}"
            )

    # -- strict decoding -------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict[str, object]) -> RunSpec:
        """Decode a RunSpec, refusing unknown and missing fields.

        The generic decoder silently skips absent keys, which would turn a
        malformed request into a partially-populated spec. A research run
        must fail loudly instead, so this override checks the field set
        first: unknown keys (including a client-supplied promotion flag)
        and missing required keys are both refused.
        """
        payload = {key: value for key, value in data.items() if not key.startswith("__")}
        forbidden = sorted(set(payload) & FORBIDDEN_CLIENT_FIELDS)
        if forbidden:
            raise ContractValidationError(
                "a RunSpec must not carry client-supplied verdict fields: "
                f"{forbidden}"
            )
        known = {spec.name for spec in fields(cls)}
        unknown = sorted(set(payload) - known)
        if unknown:
            raise ContractValidationError(f"unknown RunSpec field(s): {unknown}")
        required = {
            spec.name for spec in fields(cls) if spec.default is MISSING
        }
        missing = sorted(required - set(payload))
        if missing:
            raise ContractValidationError(f"missing required RunSpec field(s): {missing}")
        return cast("RunSpec", from_dict(cls, payload))


@dataclass(frozen=True, slots=True)
class RunError(Serializable):
    """C10 error record of a failed run.

    Carries code, stage, message and the affected input references — never
    credentials and never a raw traceback.
    """

    code: str
    stage: str
    message: str
    affected_inputs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.code, "code")
        _require_text(self.stage, "stage")
        _require_text(self.message, "message")
        lowered = self.message.lower()
        if "traceback (most recent call last)" in lowered:
            raise ContractValidationError(
                "an error record must not carry a raw traceback"
            )
        for fragment in ("password", "api_key", "apikey", "secret", "token"):
            if fragment in lowered:
                raise ContractValidationError(
                    f"an error record must not carry credentials ({fragment!r})"
                )


@dataclass(frozen=True, slots=True)
class RunStatus(Serializable):
    """C10 status of a research run.

    Completion, positive returns and report availability do **not** imply
    qualification: ``qualification`` is a separate field.
    """

    run_id: str
    state: RunState
    manifest_hash: str
    submitted_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    elapsed_seconds: float | None = None
    progress_stage: str = ""
    result_ref: str | None = None
    validation_refs: tuple[str, ...] = ()
    qualification: QualificationLevel = QualificationLevel.UNQUALIFIED
    reason_codes: tuple[str, ...] = ()
    error: RunError | None = None

    def __post_init__(self) -> None:
        _require_text(self.run_id, "run_id")
        _require_text(self.manifest_hash, "manifest_hash")
        _require_enum(self.state, RunState, "state")
        _require_enum(self.qualification, QualificationLevel, "qualification")
        _require_aware(self.submitted_at, "submitted_at")
        if self.started_at is not None:
            _require_aware(self.started_at, "started_at")
        if self.ended_at is not None:
            _require_aware(self.ended_at, "ended_at")
        if self.elapsed_seconds is not None:
            if self.elapsed_seconds < 0:
                raise ContractValidationError(
                    f"elapsed_seconds must not be negative, got {self.elapsed_seconds!r}"
                )
        if self.state is RunState.COMPLETED and self.result_ref is None:
            raise ContractValidationError(
                "a COMPLETED run must reference its durable result"
            )
        if self.state is RunState.FAILED and self.error is None:
            raise ContractValidationError("a FAILED run must carry its error record")


@dataclass(frozen=True, slots=True)
class ArtifactBytes:
    """C10 one allowlisted run artifact.

    ``bytes`` is the raw artifact payload; ``sha256`` is the digest of the
    canonical result bytes and is verified at construction. The name is
    an allowlisted artifact name, never a filesystem path.
    """

    name: str
    media_type: str
    sha256: str
    bytes: bytes

    def __post_init__(self) -> None:
        _require_text(self.name, "name")
        _require_text(self.media_type, "media_type")
        if "/" in self.name or "\\" in self.name or self.name in {".", ".."}:
            raise ContractValidationError(
                f"artifact name must be an allowlisted name, not a path: {self.name!r}"
            )
        if not isinstance(self.bytes, (bytes, bytearray)):
            raise ContractValidationError(
                f"artifact payload must be bytes, got {type(self.bytes).__name__}"
            )
        digest = hashlib.sha256(bytes(self.bytes)).hexdigest()
        if self.sha256.lower() != digest:
            raise ContractValidationError(
                f"artifact sha256 mismatch: {self.sha256!r} != {digest!r}"
            )

    def to_dict(self) -> dict[str, object]:
        """Serialize with a base64 payload (raw bytes are not JSON-safe)."""
        return {
            "name": self.name,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "bytes": base64.b64encode(bytes(self.bytes)).decode("ascii"),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ArtifactBytes:
        raw = data.get("bytes")
        if isinstance(raw, str):
            payload = base64.b64decode(raw.encode("ascii"))
        elif isinstance(raw, (bytes, bytearray)):
            payload = bytes(raw)
        else:
            raise ContractValidationError("artifact payload must be base64 text")
        return cls(
            name=cast(str, data.get("name", "")),
            media_type=cast(str, data.get("media_type", "")),
            sha256=cast(str, data.get("sha256", "")),
            bytes=payload,
        )


__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "FORBIDDEN_CLIENT_FIELDS",
    "REFERENCE_CURRENCY",
    "REFERENCE_LEVERAGE",
    "REFERENCE_TIMEZONE",
    "REQUIRED_STRICT_HASHES",
    "ActionEvidence",
    "ArtifactBytes",
    "AttributedLot",
    "Binding",
    "BindingLifecycle",
    "ChargedFill",
    "ContractValidationError",
    "CoveragePolicy",
    "CoverageReport",
    "DecisionContext",
    "EconomicCorrection",
    "EquityPoint",
    "ExecutionReport",
    "FeeComponent",
    "FeatureDefinition",
    "FillAllocation",
    "InputFile",
    "IntentEnvelope",
    "MarketObservation",
    "MetricValue",
    "ObservationCompletion",
    "OrderStatus",
    "PositionChange",
    "PredicateOperator",
    "ProvenanceQuality",
    "QualificationLevel",
    "RankDirection",
    "RankTerm",
    "ReplayEnvelope",
    "Reservation",
    "ReservationState",
    "ResearchRiskDecision",
    "RiskPolicy",
    "RunError",
    "RunMode",
    "RunSpec",
    "RunState",
    "RunStatus",
    "ScreenExpression",
    "ScreenResult",
    "ScreenRow",
    "ScreenSpec",
    "Selection",
    "SelectionCombine",
    "SelectionPolicy",
    "SidePolicy",
    "StrategyBindingSpec",
    "StrategyBudget",
    "TradeRecord",
    "UniverseMember",
    "UniverseSnapshot",
    "ValidationPlan",
    "ValidationVerdict",
    "WarmupRequirement",
    "is_available_for_decision",
    "require_strict_input_hashes",
    "select_available_observations",
    "verify_screen_row_score",
]
