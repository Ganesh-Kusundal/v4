"""Contract tests for the shared research schemas (blueprint C01-C10, task T01).

These are *contract* fixtures: hand-written values that exercise the
schema rules (serialization shape, units, enums, validation). They are not
market data — there is no OHLCV bar, no parquet and no recorded session in
this file, by design.

The rules under test:

* Decimal monetary values serialize as strings with an explicit currency.
* Instants are timezone-aware and serialize as timezone-aware ISO 8601.
* No NaN or infinity is a valid metric value.
* A RunSpec refuses missing fields, a client-supplied promotion flag, an
  ambiguous currency, a non-positive ``top_n``, leverage other than 1 and a
  side policy other than ``LONG_ONLY``.
* A reservation state is one of the five declared states.
* A closed 09:49 bar may enter a 09:50 decision; the completed 09:50 bar
  may not.
* Strict experiment inputs without their hashes are refused.
"""

from __future__ import annotations

import ast
import inspect
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from tradex_domain.enums import (
    OrderSide,
    OrderStatus,
    OrderType,
    ProductType,
    Timeframe,
    TimeInForce,
)
from tradex_domain.errors import SDKError
from tradex_domain.events import (
    CapitalReserved,
    EconomicCorrectionRecorded,
    ReservationDispatched,
    ReservationReleased,
    ReservationUncertain,
    ReservationWorking,
)
from tradex_domain.execution import Fill, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Quote
from tradex_domain.protocols import ResearchJobPort
from tradex_domain.research import (
    ActionEvidence,
    ArtifactBytes,
    AttributedLot,
    Binding,
    BindingLifecycle,
    ChargedFill,
    ContractValidationError,
    CoveragePolicy,
    CoverageReport,
    DecisionContext,
    EconomicCorrection,
    EquityPoint,
    ExecutionReport,
    FeatureDefinition,
    FeeComponent,
    FillAllocation,
    InputFile,
    IntentEnvelope,
    MarketObservation,
    MetricValue,
    ObservationCompletion,
    PositionChange,
    PredicateOperator,
    ProvenanceQuality,
    QualificationLevel,
    RankDirection,
    RankTerm,
    ReplayEnvelope,
    Reservation,
    ReservationState,
    ResearchRiskDecision,
    RiskPolicy,
    RunError,
    RunMode,
    RunSpec,
    RunState,
    RunStatus,
    ScreenExpression,
    ScreenResult,
    ScreenRow,
    ScreenSpec,
    Selection,
    SelectionCombine,
    SelectionPolicy,
    SidePolicy,
    StrategyBindingSpec,
    StrategyBudget,
    TradeRecord,
    UniverseMember,
    UniverseSnapshot,
    ValidationPlan,
    ValidationVerdict,
    WarmupRequirement,
    is_available_for_decision,
    require_strict_input_hashes,
    select_available_observations,
    verify_screen_row_score,
)
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Money, OrderId, Price, Quantity
from tradex_strategy.artifacts import ExperimentManifest

IST = ZoneInfo("Asia/Kolkata")
UTC = UTC

# A fixed, hand-written instant used across the tests. Nothing here is
# market data; it is a wall-clock coordinate for contract assertions.
SESSION = date(2026, 7, 31)
DECISION_AT = datetime(2026, 7, 31, 9, 50, tzinfo=IST)
SESSION_START = datetime(2026, 7, 31, 9, 15, tzinfo=IST)


def _equity(symbol: str = "ACME") -> Equity:
    return Equity.of("NSE", symbol)


def _money(amount: str, currency: str = "INR") -> Money:
    return Money(amount=Decimal(amount), currency=currency)


def _order_request() -> OrderRequest:
    return OrderRequest(
        instrument=_equity(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100.25")),
        time_in_force=TimeInForce.DAY,
        product_type=ProductType.INTRADAY,
        strategy_id="sma-crossover",
        reference_timestamp=SESSION_START,
    )


def _fill(fill_id: str = "fill-1") -> Fill:
    return Fill(
        order_id=OrderId("ord-1"),
        instrument=_equity(),
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100.25")),
        timestamp=SESSION_START,
        fill_id=fill_id,
        product_type=ProductType.INTRADAY,
        strategy_id="sma-crossover",
    )


def _candle() -> Candle:
    return Candle(
        instrument=_equity(),
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal("100")),
            high=Price(value=Decimal("101")),
            low=Price(value=Decimal("99.5")),
            close=Price(value=Decimal("100.5")),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=SESSION_START,
    )


def _feature() -> FeatureDefinition:
    return FeatureDefinition(
        feature_id="ema_fast",
        calculation_id="ema",
        version="1.2.0",
        input_field="close",
        timeframe="1m",
        lookback=20,
        unit="price",
        parameters={"length": 9},
    )


def _screen_spec(top_n: int = 3) -> ScreenSpec:
    return ScreenSpec(
        id="screen-momentum",
        version="1.0.0",
        expression=ScreenExpression(
            kind="all",
            children=(
                ScreenExpression(
                    kind="leaf",
                    operator=PredicateOperator.GT,
                    feature_id="ema_fast",
                    bounds=(Decimal("100"),),
                ),
            ),
        ),
        feature_definitions=(_feature(),),
        rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
        top_n=top_n,
        decision_schedule=("09:50", "15:15"),
        warmup_requirements=(
            WarmupRequirement(feature_id="ema_fast", timeframe="1m", bars=20),
        ),
    )


def _risk_policy() -> RiskPolicy:
    return RiskPolicy(
        risk_fraction=Decimal("0.005"),
        max_open_risk_fraction=Decimal("0.015"),
        max_position_slots=3,
        max_instrument_notional_fraction=Decimal("0.3333333333"),
        max_session_loss_fraction=Decimal("0.02"),
        max_equity_drawdown_fraction=Decimal("0.05"),
        leverage=Decimal("1"),
        side_policy=SidePolicy.LONG_ONLY,
        strategy_budgets=(
            StrategyBudget(
                budget_id="budget-1",
                capital_fraction=Decimal("1"),
                open_risk_fraction=Decimal("0.015"),
            ),
        ),
    )


def _run_spec(**overrides: object) -> RunSpec:
    base: dict[str, object] = {
        "schema_version": 1,
        "mode": RunMode.BACKTEST,
        "input_snapshot_id": "snapshot-2026-07-31",
        "session_start": SESSION,
        "session_end": SESSION,
        "timezone": "Asia/Kolkata",
        "universe_id": "nifty500",
        "membership_version": "membership-v3",
        "calendar_version": "calendar-v7",
        "action_evidence_version": "actions-v2",
        "coverage_policy": CoveragePolicy.STRICT,
        "screen_specs": (_screen_spec(),),
        "selection_policy": SelectionPolicy(
            combine=SelectionCombine.UNION,
            rank_terms=(
                RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),
            ),
            top_n=3,
        ),
        "strategy_bindings": (
            StrategyBindingSpec(
                strategy_artifact_id="artifact-sma-1",
                parameter_hash="param-hash-1",
                screen_ids=("screen-momentum",),
                budget_id="budget-1",
            ),
        ),
        "initial_capital": _money("5000000"),
        "risk_policy": _risk_policy(),
        "decision_schedule": ("09:50", "15:15"),
        "square_off_at": "15:15",
        "risk_reward_ratio": Decimal("2"),
        "availability_policy_id": "availability-v1",
        "execution_policy_id": "execution-v1",
        "fee_schedule_ids": ("fee-nse-intraday-v1",),
        "validation_plan": None,
        "benchmark_snapshot_id": None,
    }
    base.update(overrides)
    return RunSpec(**base)  # type: ignore[arg-type]


def _observation(
    *,
    event_id: str = "obs-1",
    event_time: datetime,
    available_at: datetime,
    interval_start: datetime | None = None,
    interval_end: datetime | None = None,
    completion: ObservationCompletion = ObservationCompletion.CLOSED,
    payload: object | None = None,
) -> MarketObservation:
    return MarketObservation(
        schema_version=1,
        event_id=event_id,
        source_id="source-1",
        instrument_id="NSE:ACME",
        event_time=event_time,
        available_at=available_at,
        completion=completion,
        provenance_ref="capture://session-2026-07-31",
        payload=payload if payload is not None else {"kind": "quote"},
        interval_start=interval_start,
        interval_end=interval_end,
    )


# ---------------------------------------------------------------------------
# C01 — availability
# ---------------------------------------------------------------------------

def test_closed_0949_bar_may_enter_the_0950_decision() -> None:
    bar_0949 = _observation(
        event_time=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
    )
    assert is_available_for_decision(bar_0949, DECISION_AT) is True


def test_completed_0950_bar_may_not_enter_the_0950_decision() -> None:
    bar_0950 = _observation(
        event_id="obs-2",
        event_time=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 51, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 51, tzinfo=IST),
    )
    assert is_available_for_decision(bar_0950, DECISION_AT) is False


def test_forming_bar_is_display_only() -> None:
    forming = _observation(
        event_id="obs-3",
        event_time=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        completion=ObservationCompletion.FORMING,
    )
    assert is_available_for_decision(forming, DECISION_AT) is False
    assert is_available_for_decision(forming, DECISION_AT, closed_only=False) is True


def test_availability_rule_that_does_not_permit_the_bar_blocks_it() -> None:
    """A bar that only becomes available after the decision is not usable."""
    late = _observation(
        event_id="obs-4",
        event_time=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, 0, 500000, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
    )
    assert is_available_for_decision(late, DECISION_AT) is False


def test_a_bar_whose_bucket_ends_after_the_decision_is_not_available() -> None:
    """The third condition is the one that keeps the 09:50 bar out of a 09:50 decision.

    The bar is closed and it was available at the decision instant, so only
    its bucket end can keep it out: the bucket runs to 09:51, and the
    decision is at 09:50. The docstring of ``is_available_for_decision``
    claims this condition is what excludes the completed 09:50 bar, and this
    test is what makes that claim hold: with the condition removed, the bar
    is admitted and this test fails.
    """
    bar = _observation(
        event_id="obs-5",
        event_time=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 51, tzinfo=IST),
    )
    assert is_available_for_decision(bar, DECISION_AT) is False
    # The same bar in the previous bucket is admissible, so the exclusion
    # comes from where the bucket ends and not from the bar's own fields.
    earlier = _observation(
        event_id="obs-6",
        event_time=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
    )
    assert is_available_for_decision(earlier, DECISION_AT) is True


def test_select_available_observations_clips_before_use() -> None:
    first = _observation(
        event_id="obs-1",
        event_time=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
    )
    second = _observation(
        event_id="obs-2",
        event_time=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 51, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 51, tzinfo=IST),
    )
    assert select_available_observations((first, second), DECISION_AT) == (first,)


def test_market_observation_requires_aware_instants() -> None:
    naive = datetime(2026, 7, 31, 9, 49)
    with pytest.raises(ContractValidationError):
        _observation(event_time=naive, available_at=naive)


def test_market_observation_round_trip_keeps_offsets() -> None:
    observation = _observation(
        event_time=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        available_at=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
        interval_start=datetime(2026, 7, 31, 9, 49, tzinfo=IST),
        interval_end=datetime(2026, 7, 31, 9, 50, tzinfo=IST),
    )
    payload = observation.to_dict()
    assert payload["event_time"] == "2026-07-31T09:49:00+05:30"
    assert payload["interval_end"] == "2026-07-31T09:50:00+05:30"
    assert MarketObservation.from_dict(payload) == observation


def test_market_observation_envelopes_an_existing_candle() -> None:
    candle = _candle()
    observation = _observation(
        event_time=candle.timestamp,
        available_at=candle.timestamp + timedelta(minutes=1),
        interval_start=candle.timestamp,
        interval_end=candle.timestamp + timedelta(minutes=1),
        payload=candle,
    )
    restored = MarketObservation.from_dict(observation.to_dict())
    assert restored.payload == candle


# ---------------------------------------------------------------------------
# C02 — universe, coverage, actions
# ---------------------------------------------------------------------------

def _universe_snapshot() -> UniverseSnapshot:
    member = UniverseMember(
        instrument_id="NSE:ACME",
        symbol="ACME",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        known_at=datetime(2026, 1, 1, tzinfo=IST),
        source_ref="membership://nifty500/v3",
        isin="INE000000001",
    )
    return UniverseSnapshot(
        universe_id="nifty500",
        decision_at=DECISION_AT,
        effective_session=SESSION,
        source_version="v3",
        membership_hash="a" * 64,
        members=(member,),
    )


def test_universe_snapshot_round_trip() -> None:
    snapshot = _universe_snapshot()
    restored = UniverseSnapshot.from_dict(snapshot.to_dict())
    assert restored == snapshot
    assert restored.members[0].isin == "INE000000001"


def test_a_member_that_became_known_after_the_decision_is_refused() -> None:
    """C02: membership knowledge must be valid as of the decision.

    A member that only became knowable after the decision instant is point in
    time leakage, and a snapshot carrying one is not a point in time
    snapshot.
    """
    late = UniverseMember(
        instrument_id="NSE:LATE",
        symbol="LATE",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        known_at=DECISION_AT + timedelta(minutes=1),
        source_ref="membership://nifty500/v3",
    )
    with pytest.raises(ContractValidationError):
        UniverseSnapshot(
            universe_id="nifty500",
            decision_at=DECISION_AT,
            effective_session=SESSION,
            source_version="v3",
            membership_hash="a" * 64,
            members=(late,),
        )


def test_a_member_known_at_the_decision_is_accepted() -> None:
    """The boundary is inclusive: known exactly at the decision is allowed.

    The boundary is pinned from both sides, so the test cannot pass with the
    rule removed: the same member one minute later is refused.
    """
    member = UniverseMember(
        instrument_id="NSE:EDGE",
        symbol="EDGE",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        known_at=DECISION_AT,
        source_ref="membership://nifty500/v3",
    )
    snapshot = UniverseSnapshot(
        universe_id="nifty500",
        decision_at=DECISION_AT,
        effective_session=SESSION,
        source_version="v3",
        membership_hash="a" * 64,
        members=(member,),
    )
    assert snapshot.members[0].known_at == DECISION_AT

    later = UniverseMember(
        instrument_id="NSE:EDGE",
        symbol="EDGE",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        known_at=DECISION_AT + timedelta(minutes=1),
        source_ref="membership://nifty500/v3",
    )
    with pytest.raises(ContractValidationError):
        UniverseSnapshot(
            universe_id="nifty500",
            decision_at=DECISION_AT,
            effective_session=SESSION,
            source_version="v3",
            membership_hash="a" * 64,
            members=(later,),
        )


def test_a_member_whose_membership_ended_before_the_decision_is_refused() -> None:
    """C02: membership must be *valid* as of the decision, not only knowable.

    A member that had already left the universe when the decision was taken
    is not a member of the universe at that instant, however well known the
    fact was.
    """
    departed = UniverseMember(
        instrument_id="NSE:GONE",
        symbol="GONE",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        valid_to=DECISION_AT - timedelta(days=1),
        known_at=datetime(2026, 1, 1, tzinfo=IST),
        source_ref="membership://nifty500/v3",
    )
    with pytest.raises(ContractValidationError):
        UniverseSnapshot(
            universe_id="nifty500",
            decision_at=DECISION_AT,
            effective_session=SESSION,
            source_version="v3",
            membership_hash="a" * 64,
            members=(departed,),
        )


def test_a_member_whose_membership_ends_at_the_decision_is_accepted() -> None:
    """The validity boundary is inclusive, like the knowledge boundary."""
    member = UniverseMember(
        instrument_id="NSE:EDGE",
        symbol="EDGE",
        exchange="NSE",
        series="EQ",
        valid_from=datetime(2026, 1, 1, tzinfo=IST),
        valid_to=DECISION_AT,
        known_at=datetime(2026, 1, 1, tzinfo=IST),
        source_ref="membership://nifty500/v3",
    )
    snapshot = UniverseSnapshot(
        universe_id="nifty500",
        decision_at=DECISION_AT,
        effective_session=SESSION,
        source_version="v3",
        membership_hash="a" * 64,
        members=(member,),
    )
    assert snapshot.members[0].valid_to == DECISION_AT


def test_coverage_report_round_trip() -> None:
    report = CoverageReport(
        universe_snapshot_id="nifty500",
        required_window=(SESSION_START, SESSION_START + timedelta(hours=6)),
        calendar_version="calendar-v7",
        expected_members=500,
        evaluated_members=499,
        per_member_status={"NSE:ACME": "COMPLETE"},
        missing_intervals=(
            (SESSION_START + timedelta(hours=2), SESSION_START + timedelta(hours=3)),
        ),
        excluded_members_with_reason={"NSE:SUSP": "SUSPENDED"},
        qualification=QualificationLevel.RESEARCH_QUALIFIED,
    )
    restored = CoverageReport.from_dict(report.to_dict())
    assert restored == report


def test_action_evidence_round_trip_and_hash_shape() -> None:
    evidence = ActionEvidence(
        action_id="action-1",
        instrument_id="NSE:ACME",
        action_type="SPLIT",
        ex_date=SESSION,
        known_at=datetime(2026, 6, 1, tzinfo=IST),
        source_ref="actions://nse/v2",
        source_hash="b" * 64,
        original_values={"ratio": "1:2"},
        adjustment_policy="split-adjusted",
    )
    restored = ActionEvidence.from_dict(evidence.to_dict())
    assert restored == evidence
    assert restored.ex_date == SESSION


def test_action_evidence_rejects_a_non_hash_source_hash() -> None:
    with pytest.raises(ContractValidationError):
        ActionEvidence(
            action_id="action-1",
            instrument_id="NSE:ACME",
            action_type="SPLIT",
            ex_date=SESSION,
            known_at=datetime(2026, 6, 1, tzinfo=IST),
            source_ref="actions://nse/v2",
            source_hash="not-a-hash",
            original_values={},
            adjustment_policy="split-adjusted",
        )


# ---------------------------------------------------------------------------
# C03 — screening, ranking, selection
# ---------------------------------------------------------------------------

def test_screen_spec_round_trip() -> None:
    spec = _screen_spec()
    restored = ScreenSpec.from_dict(spec.to_dict())
    assert restored == spec


def test_screen_spec_rejects_undeclared_feature_in_expression() -> None:
    with pytest.raises(ContractValidationError):
        ScreenSpec(
            id="screen-momentum",
            version="1.0.0",
            expression=ScreenExpression(
                kind="leaf",
                operator=PredicateOperator.GT,
                feature_id="undeclared",
                bounds=(Decimal("1"),),
            ),
            feature_definitions=(_feature(),),
            rank_terms=(
                RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),
            ),
            top_n=3,
            decision_schedule=("09:50",),
        )


def test_screen_spec_rejects_non_positive_top_n() -> None:
    with pytest.raises(ContractValidationError):
        _screen_spec(top_n=0)


def _volume_feature() -> FeatureDefinition:
    return FeatureDefinition(
        feature_id="volume_ratio",
        calculation_id="volume_ratio",
        version="1.0.0",
        input_field="volume",
        timeframe="1m",
        lookback=20,
        unit="ratio",
        parameters={"length": 20},
    )


def _scored_screen_spec() -> ScreenSpec:
    """A screen that declares the weights of its optional score."""
    return ScreenSpec(
        id="screen-momentum",
        version="1.0.0",
        expression=ScreenExpression(
            kind="all",
            children=(
                ScreenExpression(
                    kind="leaf",
                    operator=PredicateOperator.GT,
                    feature_id="ema_fast",
                    bounds=(Decimal("100"),),
                ),
            ),
        ),
        feature_definitions=(_feature(), _volume_feature()),
        rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
        top_n=3,
        decision_schedule=("09:50",),
        score_weights=(
            ("ema_fast", Decimal("0.6")),
            ("volume_ratio", Decimal("0.4")),
        ),
    )


def test_a_score_weight_must_name_a_declared_feature() -> None:
    """C03: the score is a weighted sum of *declared* features."""
    with pytest.raises(ContractValidationError):
        ScreenSpec(
            id="screen-momentum",
            version="1.0.0",
            expression=ScreenExpression(
                kind="leaf",
                operator=PredicateOperator.GT,
                feature_id="ema_fast",
                bounds=(Decimal("100"),),
            ),
            feature_definitions=(_feature(),),
            rank_terms=(
                RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),
            ),
            top_n=3,
            decision_schedule=("09:50",),
            score_weights=(("undeclared", Decimal("1")),),
        )


def test_a_duplicate_score_weight_is_refused() -> None:
    with pytest.raises(ContractValidationError):
        ScreenSpec(
            id="screen-momentum",
            version="1.0.0",
            expression=ScreenExpression(
                kind="leaf",
                operator=PredicateOperator.GT,
                feature_id="ema_fast",
                bounds=(Decimal("100"),),
            ),
            feature_definitions=(_feature(),),
            rank_terms=(
                RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),
            ),
            top_n=3,
            decision_schedule=("09:50",),
            score_weights=(
                ("ema_fast", Decimal("0.6")),
                ("ema_fast", Decimal("0.4")),
            ),
        )


def test_the_screen_score_is_the_declared_weighted_sum() -> None:
    """The score is computed from the declared weights, not asserted."""
    spec = _scored_screen_spec()
    values = {"ema_fast": Decimal("100.5"), "volume_ratio": Decimal("2.25")}
    assert spec.expected_score(values) == Decimal("61.2")


def test_the_score_rounds_a_tie_to_even() -> None:
    """C03 fixes half-even rounding, and a tie has to show it.

    The weight and the value are both eight decimal places, so their product
    lands exactly halfway on the ninth.  Rounding that half away from zero
    would give ``0.00000001`` and rounding it to even gives ``0.00000000``,
    so the test fails if the rule is read as half-up.
    """
    spec = ScreenSpec(
        id="screen-momentum",
        version="1.0.0",
        expression=ScreenExpression(
            kind="leaf",
            operator=PredicateOperator.GT,
            feature_id="ema_fast",
            bounds=(Decimal("0"),),
        ),
        feature_definitions=(_feature(),),
        rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
        top_n=3,
        decision_schedule=("09:50",),
        score_weights=(("ema_fast", Decimal("0.00000001")),),
    )
    assert spec.expected_score({"ema_fast": Decimal("0.5")}) == Decimal(
        "0.00000000"
    )


def test_the_weighted_sum_is_exact_for_a_large_magnitude() -> None:
    """The sum is exact, not rounded into the ambient decimal precision.

    A sum that carried twenty nine significant digits through the ambient
    context lost its last digit, and the contract then rejected a score that
    was in fact correct.
    """
    spec = ScreenSpec(
        id="screen-momentum",
        version="1.0.0",
        expression=ScreenExpression(
            kind="leaf",
            operator=PredicateOperator.GT,
            feature_id="ema_fast",
            bounds=(Decimal("0"),),
        ),
        feature_definitions=(_feature(),),
        rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
        top_n=3,
        decision_schedule=("09:50",),
        score_weights=(("ema_fast", Decimal("1")),),
    )
    value = Decimal("100000000000000000000.00000001")
    assert spec.expected_score({"ema_fast": value}) == value


def test_the_weighted_sum_keeps_a_small_term_next_to_a_large_one() -> None:
    """``1E+100 + 1`` is not ``1E+100``."""
    spec = ScreenSpec(
        id="screen-momentum",
        version="1.0.0",
        expression=ScreenExpression(
            kind="leaf",
            operator=PredicateOperator.GT,
            feature_id="ema_fast",
            bounds=(Decimal("0"),),
        ),
        feature_definitions=(_feature(), _volume_feature()),
        rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
        top_n=3,
        decision_schedule=("09:50",),
        score_weights=(
            ("ema_fast", Decimal("1E+100")),
            ("volume_ratio", Decimal("1")),
        ),
    )
    with localcontext() as ctx:
        ctx.prec = 200
        expected = Decimal("1E+100") + Decimal("1")
    assert spec.expected_score(
        {"ema_fast": Decimal("1"), "volume_ratio": Decimal("1")}
    ) == expected

def test_a_malformed_score_weight_is_refused_as_a_contract_error() -> None:
    """A weight that is not a pair is a contract error, not a raw unpack error."""
    with pytest.raises(ContractValidationError):
        ScreenSpec(
            id="screen-momentum",
            version="1.0.0",
            expression=ScreenExpression(
                kind="leaf",
                operator=PredicateOperator.GT,
                feature_id="ema_fast",
                bounds=(Decimal("0"),),
            ),
            feature_definitions=(_feature(),),
            rank_terms=(RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),),
            top_n=3,
            decision_schedule=("09:50",),
            score_weights=(("ema_fast", Decimal("0.6"), "extra"),),
        )


def test_a_score_is_unknown_when_a_weighted_feature_is_missing() -> None:
    """A missing feature is UNKNOWN, not a zero that lowers the score."""
    spec = _scored_screen_spec()
    assert spec.expected_score({"ema_fast": Decimal("100.5")}) is None


def test_a_non_finite_feature_value_is_refused_as_a_contract_error() -> None:
    """A value that is not a real number is refused, not crashed on.

    The score of a row whose feature value is a NaN or an infinity cannot be
    computed, and the caller has to see the repository's contract error.  A
    NaN carries the string ``'n'`` in place of an exponent, so the precision
    bound that sized the sum used to add it to an integer and raise a raw
    ``TypeError`` before the value ever reached the quantizer that refuses it.
    """
    spec = _scored_screen_spec()
    for bad in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")):
        with pytest.raises(ContractValidationError):
            spec.expected_score(
                {"ema_fast": bad, "volume_ratio": Decimal("2.25")}
            )


def test_a_row_score_that_is_not_the_weighted_sum_is_refused() -> None:
    """A score that is not the screen's own sum is a contract error."""
    spec = _scored_screen_spec()
    values = {"ema_fast": Decimal("100.5"), "volume_ratio": Decimal("2.25")}
    good = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values=values,
        score=spec.expected_score(values),
        predicate_results={"ema_fast": True},
    )
    verify_screen_row_score(spec, good)

    wrong = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values=values,
        score=Decimal("61.25"),
        predicate_results={"ema_fast": True},
    )
    with pytest.raises(ContractValidationError):
        verify_screen_row_score(spec, wrong)


def test_a_row_score_without_declared_weights_is_refused() -> None:
    """A screen that declares no weights defines no score."""
    spec = _screen_spec()
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("101.25")},
        score=Decimal("101.25"),
        predicate_results={"ema_fast": True},
    )
    with pytest.raises(ContractValidationError):
        verify_screen_row_score(spec, row)


def test_a_row_without_a_score_while_the_screen_declares_weights_is_refused() -> None:
    spec = _scored_screen_spec()
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("100.5"), "volume_ratio": Decimal("2.25")},
        score=None,
        predicate_results={"ema_fast": True},
    )
    with pytest.raises(ContractValidationError):
        verify_screen_row_score(spec, row)


def test_a_score_cannot_be_verified_when_a_weighted_feature_is_missing() -> None:
    """A row that carries a score nothing can check is refused.

    The screen declares two weighted features and the row carries one of
    them, so the weighted sum is unknown. A row that still carries a score
    is carrying a number that cannot be checked against the screen, and the
    refusal says which feature is missing.
    """
    spec = _scored_screen_spec()
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("100.5")},
        score=Decimal("60.3"),
        predicate_results={"ema_fast": True},
    )
    with pytest.raises(ContractValidationError) as caught:
        verify_screen_row_score(spec, row)
    assert "volume_ratio" in str(caught.value)


def test_a_row_with_an_unknown_score_passes_when_a_weighted_feature_is_missing() -> None:
    """The same missing feature with no score is accepted: unknown is not zero.

    The rule is one rule: a score may only be carried when it can be
    checked. A row whose score is unknown carries none.
    """
    spec = _scored_screen_spec()
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("100.5")},
        score=None,
        predicate_results={"ema_fast": True},
    )
    verify_screen_row_score(spec, row)


def test_a_value_with_more_than_eight_decimals_is_refused() -> None:
    """C03 quantizes ranking operands to eight decimal places, half-even."""
    with pytest.raises(ContractValidationError):
        ScreenRow(
            instrument_id="NSE:ACME",
            eligible=True,
            values={"ema_fast": Decimal("101.123456789")},
            predicate_results={"ema_fast": True},
        )


def test_a_score_with_more_than_eight_decimals_is_refused() -> None:
    with pytest.raises(ContractValidationError):
        ScreenRow(
            instrument_id="NSE:ACME",
            eligible=True,
            values={"ema_fast": Decimal("101.25")},
            score=Decimal("61.123456789"),
            predicate_results={"ema_fast": True},
        )


def test_eight_decimal_values_are_accepted() -> None:
    """Trailing zeros beyond the eighth place are the same number.

    The rule is pinned from both sides, so the test cannot pass with the
    rule removed: the same value with one more decimal is refused.
    """
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("101.12345678"), "other": Decimal("2.500000000")},
        score=Decimal("61.20000000"),
        predicate_results={"ema_fast": True},
    )
    assert row.values["ema_fast"] == Decimal("101.12345678")
    assert row.score == Decimal("61.2")

    with pytest.raises(ContractValidationError):
        ScreenRow(
            instrument_id="NSE:ACME",
            eligible=True,
            values={"ema_fast": Decimal("101.123456789")},
            predicate_results={"ema_fast": True},
        )


def test_a_large_magnitude_value_is_quantized_and_not_rejected() -> None:
    """A value with many integer digits is still exactly eight decimals.

    ``1E+30`` carries one significant digit and still needs thirty nine of
    them once it is written to eight decimal places, so a quantization that
    sized its precision from the significant digits alone would fail here.
    """
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=True,
        values={"ema_fast": Decimal("1E+30")},
        predicate_results={"ema_fast": True},
    )
    assert row.values["ema_fast"] == Decimal("1E+30")


def test_screen_result_round_trip_and_unknown_row_is_not_eligible() -> None:
    row = ScreenRow(
        instrument_id="NSE:ACME",
        eligible=False,
        values={"ema_fast": Decimal("101.25")},
        score=None,
        predicate_results={},
        unavailable_reason="FEATURE_UNAVAILABLE",
    )
    result = ScreenResult(
        screen_id="screen-momentum",
        decision_at=DECISION_AT,
        universe_snapshot_id="nifty500",
        coverage_id="coverage-1",
        feature_snapshot_hash="c" * 64,
        rows=(row,),
        qualification=QualificationLevel.UNQUALIFIED,
    )
    restored = ScreenResult.from_dict(result.to_dict())
    assert restored == result
    with pytest.raises(ContractValidationError):
        ScreenRow(
            instrument_id="NSE:BAD",
            eligible=True,
            unavailable_reason="FEATURE_UNAVAILABLE",
        )


def test_selection_round_trip_and_bounds() -> None:
    selection = Selection(
        selection_id="selection-1",
        decision_at=DECISION_AT,
        screen_result_ids=("screen-result-1",),
        policy_version="policy-v1",
        ranked_instrument_ids=("NSE:ACME", "NSE:BETA"),
        selected_instrument_ids=("NSE:ACME",),
        top_n=3,
        exclusions={"NSE:GAMMA": "BELOW_RANK"},
    )
    restored = Selection.from_dict(selection.to_dict())
    assert restored == selection
    with pytest.raises(ContractValidationError):
        Selection(
            selection_id="selection-2",
            decision_at=DECISION_AT,
            screen_result_ids=("screen-result-1",),
            policy_version="policy-v1",
            ranked_instrument_ids=("NSE:ACME",),
            selected_instrument_ids=("NSE:ACME", "NSE:BETA"),
            top_n=1,
        )


# ---------------------------------------------------------------------------
# C04 — binding, decision context, intent envelope
# ---------------------------------------------------------------------------

def test_binding_and_intent_envelope_round_trip() -> None:
    binding = Binding(
        binding_id="binding-1",
        strategy_artifact_id="artifact-sma-1",
        instrument_ids=("NSE:ACME",),
        selection_id="selection-1",
        account_id="acc-1",
        budget_id="budget-1",
        lifecycle=BindingLifecycle.ACTIVE,
        warmup_watermark=SESSION_START,
        parameter_hash="param-hash-1",
    )
    assert Binding.from_dict(binding.to_dict()) == binding

    envelope = IntentEnvelope(
        intent_id="intent-1",
        binding_id=binding.binding_id,
        selection_id=binding.selection_id,
        decision_sequence=7,
        decision_at=DECISION_AT,
        observation_watermark=DECISION_AT,
        request=_order_request(),
    )
    restored = IntentEnvelope.from_dict(envelope.to_dict())
    assert restored == envelope
    assert isinstance(restored.request, OrderRequest)
    assert restored.request.quantity.value == Decimal("10")


def test_decision_context_rejects_a_watermark_after_the_decision() -> None:
    with pytest.raises(ContractValidationError):
        DecisionContext(
            decision_at=DECISION_AT,
            observation_watermark=DECISION_AT + timedelta(seconds=1),
            selection_id="selection-1",
            account_equity_snapshot_id="equity-1",
        )


def test_intent_envelope_references_the_existing_order_request() -> None:
    envelope = IntentEnvelope(
        intent_id="intent-1",
        binding_id="binding-1",
        selection_id="selection-1",
        decision_sequence=0,
        decision_at=DECISION_AT,
        observation_watermark=DECISION_AT,
        request=_order_request(),
    )
    assert envelope.request.strategy_id == "sma-crossover"


# ---------------------------------------------------------------------------
# C05 — risk decision and reservations
# ---------------------------------------------------------------------------

def _reservation(state: ReservationState = ReservationState.RESERVED) -> Reservation:
    return Reservation(
        reservation_id="reservation-1",
        intent_id="intent-1",
        account_id="acc-1",
        binding_id="binding-1",
        cash=_money("100250"),
        margin=_money("0"),
        stop_risk=_money("25000"),
        remaining_quantity=Decimal("10"),
        slot_instrument_id="NSE:ACME",
        state=state,
        event_sequence=3,
        halt_epoch=0,
    )


def test_reservation_states_are_exactly_the_five_declared_ones() -> None:
    assert {state.value for state in ReservationState} == {
        "RESERVED",
        "DISPATCHING",
        "WORKING",
        "UNKNOWN",
        "RELEASED",
    }


def test_reservation_rejects_an_unknown_state() -> None:
    with pytest.raises(ValueError):
        Reservation(
            reservation_id="reservation-1",
            intent_id="intent-1",
            account_id="acc-1",
            binding_id="binding-1",
            cash=_money("100250"),
            margin=_money("0"),
            stop_risk=_money("25000"),
            remaining_quantity=Decimal("10"),
            slot_instrument_id="NSE:ACME",
            state="PENDING",  # type: ignore[arg-type]
            event_sequence=3,
            halt_epoch=0,
        )


def test_reservation_round_trip_and_money_is_a_string_with_currency() -> None:
    reservation = _reservation()
    payload = reservation.to_dict()
    assert payload["cash"]["amount"] == "100250"
    assert payload["cash"]["currency"] == "INR"
    assert Reservation.from_dict(payload) == reservation


def test_released_reservation_must_not_keep_quantity() -> None:
    with pytest.raises(ContractValidationError):
        _reservation(ReservationState.RELEASED)


def test_risk_decision_round_trip_and_refusal_needs_a_reason() -> None:
    decision = ResearchRiskDecision(
        intent_id="intent-1",
        account_id="acc-1",
        binding_id="binding-1",
        snapshot_sequence=12,
        policy_version="risk-v1",
        allowed=True,
        reason_codes=(),
        permitted_quantity=Decimal("10"),
        required_cash=_money("100250"),
        fee_buffer=_money("50"),
        required_margin=_money("0"),
        stop_risk=_money("25000"),
        position_slots=1,
        halt_epoch=0,
    )
    assert ResearchRiskDecision.from_dict(decision.to_dict()) == decision
    with pytest.raises(ContractValidationError):
        ResearchRiskDecision(
            intent_id="intent-2",
            account_id="acc-1",
            binding_id="binding-1",
            snapshot_sequence=12,
            policy_version="risk-v1",
            allowed=False,
            reason_codes=(),
            permitted_quantity=Decimal("0"),
            required_cash=_money("0"),
            fee_buffer=_money("0"),
            required_margin=_money("0"),
            stop_risk=_money("0"),
            position_slots=0,
            halt_epoch=0,
        )


# ---------------------------------------------------------------------------
# C06 — execution reports and charged fills
# ---------------------------------------------------------------------------

def test_execution_report_round_trip() -> None:
    report = ExecutionReport(
        account_id="acc-1",
        intent_id="intent-1",
        logical_order_id="logical-1",
        venue_order_id="venue-1",
        report_id="report-1",
        report_sequence=5,
        observed_at=SESSION_START,
        status=OrderStatus.PARTIALLY_FILLED,
        cumulative_qty=Decimal("4"),
        leaves_qty=Decimal("6"),
        fill=_fill(),
        source_ref="venue://dhan/orders/1",
    )
    restored = ExecutionReport.from_dict(report.to_dict())
    assert restored == report
    assert isinstance(restored.fill, Fill)


def test_zero_fill_acknowledgement_leaves_the_order_working() -> None:
    report = ExecutionReport(
        account_id="acc-1",
        intent_id="intent-1",
        logical_order_id="logical-1",
        report_id="report-1",
        observed_at=SESSION_START,
        status=OrderStatus.ACK,
        cumulative_qty=Decimal("0"),
        leaves_qty=Decimal("10"),
        source_ref="venue://dhan/orders/1",
    )
    assert report.leaves_qty == Decimal("10")
    assert report.fill is None


def test_charged_fill_itemizes_the_charged_total() -> None:
    component = FeeComponent(
        code="BROKERAGE",
        amount=_money("19.50"),
        taxable_base=Decimal("100250"),
        rounding_rule="HALF_EVEN_2DP",
        evidence_ref="schedule://fee-nse-intraday-v1",
    )
    charged = ChargedFill(
        fill=_fill(),
        logical_order_id="logical-1",
        intent_id="intent-1",
        binding_id="binding-1",
        fee_amount=_money("19.50"),
        fee_components=(component,),
        fee_schedule_id="fee-nse-intraday-v1",
        booking_sequence=1,
    )
    restored = ChargedFill.from_dict(charged.to_dict())
    assert restored == charged
    assert restored.fee_amount.amount == Decimal("19.50")


def test_charged_fill_rejects_a_total_that_is_not_its_itemization() -> None:
    component = FeeComponent(
        code="BROKERAGE",
        amount=_money("19.50"),
        taxable_base=Decimal("100250"),
        rounding_rule="HALF_EVEN_2DP",
        evidence_ref="schedule://fee-nse-intraday-v1",
    )
    with pytest.raises(ContractValidationError):
        ChargedFill(
            fill=_fill(),
            logical_order_id="logical-1",
            intent_id="intent-1",
            binding_id="binding-1",
            fee_amount=_money("20.00"),
            fee_components=(component,),
            fee_schedule_id="fee-nse-intraday-v1",
            booking_sequence=1,
        )


# ---------------------------------------------------------------------------
# C07 — lots, equity, trades, metrics
# ---------------------------------------------------------------------------

def test_attributed_lot_round_trip() -> None:
    lot = AttributedLot(
        account_id="acc-1",
        binding_id="binding-1",
        instrument_id="NSE:ACME",
        opening_fill_id="fill-1",
        open_quantity=Decimal("10"),
        entry_price=Decimal("100.25"),
        remaining_entry_fee=_money("9.75"),
        realized_gross=_money("0"),
        allocated_fees=_money("9.75"),
    )
    assert AttributedLot.from_dict(lot.to_dict()) == lot


def test_equity_point_enforces_the_cash_identity() -> None:
    point = EquityPoint(
        account_id="acc-1",
        timestamp=SESSION_START,
        sequence=1,
        cash=_money("4900000"),
        positions_value=_money("100000"),
        net_equity=_money("5000000"),
        cumulative_fees=_money("19.50"),
        external_flows=_money("0"),
        mark_provenance="mark://session-close",
        stale_marks=(),
    )
    assert EquityPoint.from_dict(point.to_dict()) == point
    with pytest.raises(ContractValidationError):
        EquityPoint(
            account_id="acc-1",
            timestamp=SESSION_START,
            sequence=2,
            cash=_money("4900000"),
            positions_value=_money("100000"),
            net_equity=_money("5100000"),
            cumulative_fees=_money("19.50"),
            external_flows=_money("0"),
            mark_provenance="mark://session-close",
        )


def test_trade_record_round_trip() -> None:
    allocation = FillAllocation(
        fill_id="fill-1",
        quantity=Decimal("10"),
        price=Decimal("100.25"),
        fee=_money("9.75"),
    )
    trade = TradeRecord(
        trade_id="trade-1",
        account_id="acc-1",
        binding_id="binding-1",
        instrument_id="NSE:ACME",
        entry_fill_allocations=(allocation,),
        exit_fill_allocations=(allocation,),
        quantity=Decimal("10"),
        entry_time=SESSION_START,
        exit_time=SESSION_START + timedelta(hours=1),
        gross_pnl=_money("125.00"),
        entry_fees=_money("9.75"),
        exit_fees=_money("9.75"),
        costs=_money("0"),
        net_pnl=_money("105.50"),
    )
    assert TradeRecord.from_dict(trade.to_dict()) == trade


def test_metric_value_rejects_nan_and_infinity() -> None:
    for bad in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")):
        with pytest.raises(ContractValidationError):
            MetricValue(
                value=bad,
                unit="ratio",
                basis="session-close-equity",
                sample_start=SESSION_START,
                sample_end=SESSION_START + timedelta(days=1),
                sample_count=1,
            )


def test_metric_value_unavailable_is_null_with_a_reason() -> None:
    metric = MetricValue(
        value=None,
        unit="ratio",
        basis="session-close-equity",
        sample_start=SESSION_START,
        sample_end=SESSION_START + timedelta(days=1),
        sample_count=0,
        unavailable_reason="NO_LOSS_SAMPLE",
    )
    assert MetricValue.from_dict(metric.to_dict()) == metric
    with pytest.raises(ContractValidationError):
        MetricValue(
            value=None,
            unit="ratio",
            basis="session-close-equity",
            sample_start=SESSION_START,
            sample_end=SESSION_START + timedelta(days=1),
            sample_count=0,
        )


# ---------------------------------------------------------------------------
# C08 — replay envelopes and corrections
# ---------------------------------------------------------------------------

def test_replay_envelope_round_trip() -> None:
    envelope = ReplayEnvelope(
        schema_version=1,
        account_scope="acc-1",
        stream_id="orders",
        sequence=42,
        event_id="event-1",
        event_time=SESSION_START,
        available_at=SESSION_START,
        event_type="OrderFilled",
        payload={"order_id": "ord-1"},
        previous_hash="d" * 64,
        payload_hash="e" * 64,
        provenance_ref="capture://session-2026-07-31",
        causation_id="intent-1",
        correlation_id="corr-1",
    )
    assert ReplayEnvelope.from_dict(envelope.to_dict()) == envelope


def test_economic_correction_round_trip() -> None:
    correction = EconomicCorrection(
        correction_id="correction-1",
        account_scope="acc-1",
        snapshot_ref="snapshot-1",
        expected_projection_sequence=41,
        position_changes=(
            PositionChange(instrument_id="NSE:ACME", quantity_delta=Decimal("-2")),
        ),
        cash_change=_money("1500"),
        reason="BROKER_POSITION_DRIFT",
        approval_ref="approval://ops/1",
        created_at=SESSION_START,
    )
    assert EconomicCorrection.from_dict(correction.to_dict()) == correction


# ---------------------------------------------------------------------------
# C09 — experiment manifest extension
# ---------------------------------------------------------------------------

def _legacy_manifest() -> ExperimentManifest:
    return ExperimentManifest(
        experiment_id="exp-1",
        dataset_hash="d1",
        universe_hash="u1",
        feature_version="f1",
        label_definition="next-open",
        split_definition="walk-forward",
        parameters={"fast": 5},
        search_budget=10,
        random_seed=7,
        code_revision="abc123",
    )


def test_legacy_manifest_still_constructs() -> None:
    manifest = _legacy_manifest()
    assert manifest.experiment_id == "exp-1"
    assert manifest.provenance_quality is ProvenanceQuality.LEGACY
    assert manifest.search_budget == 10


def test_manifest_upgrade_records_the_c09_evidence() -> None:
    upgraded = ExperimentManifest.with_provenance(
        _legacy_manifest(),
        source_tree_hash="1" * 64,
        dependency_lock_hash="2" * 64,
        data_snapshot_id="snapshot-1",
        universe_membership_hash="3" * 64,
        calendar_version_hash="4" * 64,
        action_evidence_hash="5" * 64,
        screen_spec_hash="6" * 64,
        selection_policy_hash="7" * 64,
        availability_policy="availability-v1",
        execution_model_version="execution-v1",
        clock_ordering_policy="fifo-by-source-sequence",
        warmup_policy="warmup-v1",
        strategy_artifact_ids=("artifact-sma-1",),
        fee_schedule_hashes=("8" * 64,),
        input_files=(InputFile(path="inputs/ohlcv.parquet", sha256="9" * 64, bytes=1024),),
    )
    assert upgraded.provenance_quality is ProvenanceQuality.STRICT
    assert upgraded.source_tree_hash == "1" * 64
    assert upgraded.input_files[0].bytes == 1024
    assert len(upgraded.manifest_hash) == 64


def test_manifest_hash_ignores_the_creation_timestamp() -> None:
    first = _legacy_manifest()
    second = ExperimentManifest(
        experiment_id=first.experiment_id,
        dataset_hash=first.dataset_hash,
        universe_hash=first.universe_hash,
        feature_version=first.feature_version,
        label_definition=first.label_definition,
        split_definition=first.split_definition,
        parameters=first.parameters,
        search_budget=first.search_budget,
        random_seed=first.random_seed,
        code_revision=first.code_revision,
        created_at=first.created_at + timedelta(days=1),
    )
    assert first.manifest_hash == second.manifest_hash


def test_strict_manifest_without_input_hashes_is_refused() -> None:
    with pytest.raises(ContractValidationError):
        ExperimentManifest.with_provenance(
            _legacy_manifest(),
            source_tree_hash="1" * 64,
            dependency_lock_hash="2" * 64,
            data_snapshot_id="snapshot-1",
            universe_membership_hash="3" * 64,
            calendar_version_hash="4" * 64,
            action_evidence_hash="5" * 64,
            screen_spec_hash="6" * 64,
            selection_policy_hash="",
            availability_policy="availability-v1",
            execution_model_version="execution-v1",
            clock_ordering_policy="fifo-by-source-sequence",
            warmup_policy="warmup-v1",
        )


def test_require_strict_input_hashes_names_the_missing_hash() -> None:
    with pytest.raises(ContractValidationError) as excinfo:
        require_strict_input_hashes({"source_tree_hash": "1" * 64})
    assert "selection_policy_hash" in str(excinfo.value)


def test_input_file_rejects_a_credential_path() -> None:
    with pytest.raises(ContractValidationError):
        InputFile(path="secrets/token.txt", sha256="a" * 64, bytes=10)


# ---------------------------------------------------------------------------
# C10 — run spec, run status, artifacts, port
# ---------------------------------------------------------------------------

def test_run_spec_round_trip() -> None:
    spec = _run_spec()
    payload = spec.to_dict()
    assert payload["initial_capital"]["amount"] == "5000000"
    assert payload["initial_capital"]["currency"] == "INR"
    assert payload["risk_reward_ratio"] == "2"
    assert RunSpec.from_dict(payload) == spec


def test_run_spec_rejects_missing_required_fields() -> None:
    payload = _run_spec().to_dict()
    payload.pop("universe_id")
    with pytest.raises(ContractValidationError) as excinfo:
        RunSpec.from_dict(payload)
    assert "universe_id" in str(excinfo.value)


def test_run_spec_rejects_a_client_supplied_promotion_flag() -> None:
    payload = _run_spec().to_dict()
    payload["promotion"] = True
    with pytest.raises(ContractValidationError) as excinfo:
        RunSpec.from_dict(payload)
    assert "promotion" in str(excinfo.value)


def test_run_spec_rejects_an_ambiguous_currency() -> None:
    with pytest.raises(ContractValidationError):
        _run_spec(initial_capital=_money("5000000", ""))
    with pytest.raises(ContractValidationError):
        _run_spec(initial_capital=_money("5000000", "INR "))
    with pytest.raises(ContractValidationError):
        _run_spec(initial_capital=_money("5000000", "rupees"))


def test_run_spec_rejects_a_non_positive_top_n() -> None:
    with pytest.raises(ContractValidationError):
        _run_spec(
            selection_policy=SelectionPolicy(
                combine=SelectionCombine.UNION,
                rank_terms=(
                    RankTerm(feature_id="ema_fast", direction=RankDirection.DESCENDING),
                ),
                top_n=0,
            )
        )


def test_run_spec_rejects_leverage_other_than_one() -> None:
    policy = _risk_policy()
    with pytest.raises(ContractValidationError):
        RiskPolicy(
            risk_fraction=policy.risk_fraction,
            max_open_risk_fraction=policy.max_open_risk_fraction,
            max_position_slots=policy.max_position_slots,
            max_instrument_notional_fraction=policy.max_instrument_notional_fraction,
            max_session_loss_fraction=policy.max_session_loss_fraction,
            max_equity_drawdown_fraction=policy.max_equity_drawdown_fraction,
            leverage=Decimal("2"),
            side_policy=SidePolicy.LONG_ONLY,
        )


def test_run_spec_rejects_a_side_policy_other_than_long_only() -> None:
    policy = _risk_policy()
    with pytest.raises(ContractValidationError):
        RiskPolicy(
            risk_fraction=policy.risk_fraction,
            max_open_risk_fraction=policy.max_open_risk_fraction,
            max_position_slots=policy.max_position_slots,
            max_instrument_notional_fraction=policy.max_instrument_notional_fraction,
            max_session_loss_fraction=policy.max_session_loss_fraction,
            max_equity_drawdown_fraction=policy.max_equity_drawdown_fraction,
            leverage=Decimal("1"),
            side_policy="LONG_SHORT",  # type: ignore[arg-type]
        )


def test_validation_plan_requires_a_positive_search_budget() -> None:
    with pytest.raises(ContractValidationError):
        ValidationPlan(
            split_definition="walk-forward",
            parameter_grid=("fast=5",),
            search_budget=0,
            seed=7,
            warmup_policy="warmup-v1",
            embargo_policy="embargo-1d",
            cost_stress_policy_id="cost-stress-v1",
        )


def test_run_status_round_trip_and_states() -> None:
    assert {state.value for state in RunState} == {
        "QUEUED",
        "RUNNING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
        "INTERRUPTED",
    }
    assert {level.value for level in QualificationLevel} == {
        "UNQUALIFIED",
        "RESEARCH_QUALIFIED",
        "PAPER_QUALIFIED",
        "LIVE_QUALIFIED",
    }
    assert {verdict.value for verdict in ValidationVerdict} == {
        "NOT_RUN",
        "INSUFFICIENT_DATA",
        "FAILED",
        "PASSED",
    }
    status = RunStatus(
        run_id="run-1",
        state=RunState.COMPLETED,
        manifest_hash="a" * 64,
        submitted_at=SESSION_START,
        started_at=SESSION_START,
        ended_at=SESSION_START + timedelta(minutes=5),
        elapsed_seconds=300.0,
        progress_stage="report",
        result_ref="result://run-1",
        validation_refs=("validation://run-1",),
        qualification=QualificationLevel.UNQUALIFIED,
        reason_codes=(),
    )
    assert RunStatus.from_dict(status.to_dict()) == status


def test_run_error_refuses_a_traceback_and_credentials() -> None:
    with pytest.raises(ContractValidationError):
        RunError(
            code="RUN_FAILED",
            stage="screening",
            message="Traceback (most recent call last): boom",
        )
    with pytest.raises(ContractValidationError):
        RunError(
            code="RUN_FAILED",
            stage="screening",
            message="broker token rejected",
        )


def test_artifact_bytes_round_trip_and_digest_is_verified() -> None:
    payload = b'{"run_id":"run-1"}'
    import hashlib

    artifact = ArtifactBytes(
        name="result.json",
        media_type="application/json",
        sha256=hashlib.sha256(payload).hexdigest(),
        bytes=payload,
    )
    restored = ArtifactBytes.from_dict(artifact.to_dict())
    assert restored == artifact
    assert restored.bytes == payload
    with pytest.raises(ContractValidationError):
        ArtifactBytes(
            name="result.json",
            media_type="application/json",
            sha256="0" * 64,
            bytes=payload,
        )


def test_artifact_name_may_not_be_a_path() -> None:
    import hashlib

    payload = b"x"
    with pytest.raises(ContractValidationError):
        ArtifactBytes(
            name="../../etc/passwd",
            media_type="application/octet-stream",
            sha256=hashlib.sha256(payload).hexdigest(),
            bytes=payload,
        )


def test_research_job_port_has_exactly_the_four_callables() -> None:
    names = {
        name
        for name, _ in inspect.getmembers(ResearchJobPort, inspect.isfunction)
        if not name.startswith("_")
    }
    assert names == {"submit", "get", "cancel", "read_artifact"}
    signature = inspect.signature(ResearchJobPort.submit)
    assert list(signature.parameters) == [
        "self",
        "owner_scope",
        "spec",
        "idempotency_key",
    ]
    read = inspect.signature(ResearchJobPort.read_artifact)
    assert list(read.parameters) == ["self", "owner_scope", "run_id", "name"]


def test_research_job_port_is_structurally_satisfied() -> None:
    class _Port:
        def submit(self, owner_scope: str, spec: RunSpec, idempotency_key: str) -> RunStatus:
            return RunStatus(
                run_id="run-1",
                state=RunState.QUEUED,
                manifest_hash="a" * 64,
                submitted_at=SESSION_START,
            )

        def get(self, owner_scope: str, run_id: str) -> RunStatus:
            return self.submit(owner_scope, _run_spec(), "key-1")

        def cancel(self, owner_scope: str, run_id: str) -> RunStatus:
            return self.get(owner_scope, run_id)

        def read_artifact(
            self, owner_scope: str, run_id: str, name: str
        ) -> ArtifactBytes:
            import hashlib

            payload = b"{}"
            return ArtifactBytes(
                name=name,
                media_type="application/json",
                sha256=hashlib.sha256(payload).hexdigest(),
                bytes=payload,
            )

    assert isinstance(_Port(), ResearchJobPort)


# ---------------------------------------------------------------------------
# Domain boundary and cross-model integrity
# ---------------------------------------------------------------------------

def test_research_module_imports_nothing_outside_the_domain_package() -> None:
    source = Path(
        inspect.getfile(__import__("tradex_domain.research", fromlist=["x"]))
    )
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    internal = {name for name in imported if name.startswith("tradex_")}
    assert internal <= {"tradex_domain"}, internal


def test_decimal_and_timezone_boundaries() -> None:
    """Decimals keep their exact value and instants keep their offset."""
    tiny = _money("0.01")
    assert tiny.to_dict()["amount"] == "0.01"
    assert Money.from_dict(tiny.to_dict()) == tiny
    assert math.isfinite(float(tiny.amount))

    boundary = datetime(2026, 7, 31, 9, 50, tzinfo=IST)
    assert boundary.utcoffset() == timedelta(hours=5, minutes=30)
    assert boundary.isoformat() == "2026-07-31T09:50:00+05:30"
    same_instant_utc = boundary.astimezone(UTC)
    assert same_instant_utc == boundary
    assert same_instant_utc.isoformat() == "2026-07-31T04:20:00+00:00"


def test_existing_models_are_referenced_not_redefined() -> None:
    """The contracts reference the existing domain models."""
    assert OrderRequest.__module__ == "tradex_domain.execution"
    assert Fill.__module__ == "tradex_domain.execution"
    assert Signal.__module__ == "tradex_domain.strategy"
    assert Money.__module__ == "tradex_domain.value_objects"
    assert Quote.__module__ == "tradex_domain.market"


def test_reservation_events_carry_the_reservation_contract() -> None:
    reservation = _reservation()
    for event_cls in (
        CapitalReserved,
        ReservationDispatched,
        ReservationWorking,
        ReservationUncertain,
        ReservationReleased,
    ):
        event = event_cls(reservation=reservation)
        assert event.reservation == reservation
        assert event.stream == "orders"

    correction = EconomicCorrection(
        correction_id="correction-1",
        account_scope="acc-1",
        snapshot_ref="snapshot-1",
        expected_projection_sequence=1,
        position_changes=(),
        cash_change=_money("0"),
        reason="REPLAY_REPAIR",
        approval_ref="approval://ops/1",
        created_at=SESSION_START,
    )
    event = EconomicCorrectionRecorded(correction=correction)
    assert event.correction == correction
    assert event.stream == "system"


def test_contract_validation_error_is_a_domain_sdk_error() -> None:
    assert issubclass(ContractValidationError, SDKError)
    assert issubclass(ContractValidationError, ValueError)
