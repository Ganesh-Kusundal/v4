"""Validate a strategy's declared requirements before it activates."""

from __future__ import annotations

from typing import Any

from tradex_analytics.indicators import get_indicator_spec
from tradex_domain import ScannerDefinition, Timeframe
from tradex_domain.execution import Fill
from tradex_domain.market import Candle, Depth, Quote
from tradex_domain.strategy import Condition, StrategySpec
from tradex_domain.timeframe import TIMEFRAMES

#: Event types a strategy may subscribe to, by class name.
_KNOWN_SUBSCRIPTIONS = frozenset(cls.__name__ for cls in (Candle, Quote, Depth, Fill))
#: Comparison operators supported by scanner condition evaluation.
_KNOWN_CONDITION_OPERATORS = frozenset({">", ">=", "<", "<=", "==", "!="})


def validate_strategy_spec(
    spec: StrategySpec,
    registry: Any | None = None,
) -> list[str]:
    """Return a list of problems (empty = the spec can be satisfied).

    Checks each required indicator against the analytics registry, each
    required feature against the known feature set, every declared timeframe
    against the supported set, warmup sufficiency for the declared indicators,
    and every subscription against the known event types. A strategy declaring
    a requirement the platform cannot meet is a startup error, not a
    first-candle runtime failure.

    *registry* defaults to the analytics module-level ``REGISTRY`` so callers
    that may not import ``tradex_analytics`` (e.g. the runtime composition
    root) can validate a spec without holding a registry themselves.

    Warmup limitation: ``IndicatorSpec`` has no ``warmup_bars`` field yet, so
    the check is pragmatic — a strategy that declares indicators must declare a
    positive warmup. It cannot yet prove that ``warmup_bars`` covers the
    longest declared indicator; that needs ``IndicatorSpec.warmup_bars`` (a
    later phase).
    """
    problems: list[str] = []

    for name in spec.required_indicators:
        if get_indicator_spec(name.lower(), registry) is None:
            problems.append(
                f"strategy {spec.id!r} requires indicator {name!r} "
                "which is not implemented"
            )

    # Features: no FeatureRegistry yet — treat any non-empty requirement
    # as unmet until one exists. This is the seam Phase 2's FeatureStore
    # plugs into; for now it fails closed on unknown features.
    for name in spec.required_features:
        problems.append(
            f"strategy {spec.id!r} requires feature {name!r} "
            "which is not implemented"
        )

    for timeframe in spec.timeframes:
        value = getattr(timeframe, "value", timeframe)
        # Every timeframe the platform can serve is a TIMEFRAMES key; an
        # empty declaration is valid (the strategy may be quote-driven and
        # never request a bar series).
        if value not in TIMEFRAMES:
            problems.append(
                f"strategy {spec.id!r} declares unsupported timeframe {value!r}"
            )

    # Coarse warmup check: ``IndicatorSpec`` has no ``warmup_bars`` field
    # yet, so this can only require a positive declaration — it cannot
    # prove the declared warmup covers the longest declared indicator.
    # Full per-indicator warmup needs ``IndicatorSpec.warmup_bars``.
    if spec.required_indicators and spec.warmup_bars <= 0:
        problems.append(
            f"strategy {spec.id!r} declares indicators "
            f"{spec.required_indicators!r} but warmup_bars is not positive "
            "(insufficient warmup)"
        )

    for name in spec.subscriptions:
        if name not in _KNOWN_SUBSCRIPTIONS:
            problems.append(
                f"strategy {spec.id!r} declares unknown subscription {name!r} "
                f"(known: {sorted(_KNOWN_SUBSCRIPTIONS)})"
            )

    return problems


def validate_scanner_definition(definition: ScannerDefinition) -> list[str]:
    """Return problems with a scanner definition (empty = valid).

    Enforces the stable scanner pipeline contract: universe/window inputs are
    represented by the definition, conditions must have known operators and
    numeric thresholds, and output shaping fields (rank_by, limit, mode,
    timeframe) must be valid. This is validation, not execution.
    """
    problems: list[str] = []

    universe = getattr(definition, "universe", None)
    if not isinstance(universe, list):
        problems.append("scanner definition universe must be a list")
    # An *empty* list is deliberately not a problem here, and this is the load
    # bearing decision in this function, not an oversight.  A definition with
    # nothing to scan is a definition no instrument can be reported against,
    # which for a caller asking a question about the market is an answer it
    # must not accept — but the validator runs before the engine knows who is
    # asking.  Rejection here would be unconditional, and the unanchored
    # replay/backtest path is specified to degrade to an empty result rather
    # than refuse (``trading/tests/strategy/test_strategy_scanner.py::
    # TestScannerEngine::test_scanner_empty_universe`` pins exactly that for
    # ``universe=[]``).  So the refusal lives where the strictness lives:
    # ``ScannerEngine._scan`` raises ``ScannerUniverseUnavailableError`` for a
    # strict scan over an empty universe, and leaves the replay path alone.

    conditions = getattr(definition, "conditions", None)
    if not isinstance(conditions, list):
        problems.append("scanner definition conditions must be a list")
        conditions = []

    for idx, cond in enumerate(conditions):
        if not isinstance(cond, Condition):
            problems.append(f"scanner condition[{idx}] must be a Condition")
            continue
        name = getattr(cond, "name", "")
        if not isinstance(name, str) or not name.strip():
            problems.append(f"scanner condition[{idx}] has invalid name {name!r}")
        op = getattr(cond, "operator", None)
        if op not in _KNOWN_CONDITION_OPERATORS:
            problems.append(
                f"scanner condition[{idx}] {name!r} has unknown operator {op!r} "
                f"(known: {sorted(_KNOWN_CONDITION_OPERATORS)})"
            )
        threshold = getattr(cond, "threshold", None)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            problems.append(
                f"scanner condition[{idx}] {name!r} has non-numeric threshold {threshold!r}"
            )

    # Exact-duplicate conditions (same normalized name + params + operator +
    # threshold) are one test written twice.  Admitting them inflated the
    # matched-conditions score (Report 2 X8) and made "2 of 2 matched" mean
    # one thing checked twice, so they are rejected here.  Same name with
    # *different* params (SMA(20) vs SMA(50)) is a legitimate scan: the
    # engine disambiguates those by normalized parameters (Finding 9), so
    # they pass.  Same name+params with different operator/threshold is
    # likewise two real tests of one value and passes.
    seen_conditions: dict[tuple[Any, ...], int] = {}
    for idx, cond in enumerate(conditions):
        if not isinstance(cond, Condition):
            continue
        params = getattr(cond, "params", None) or {}
        if not isinstance(params, dict):
            continue
        identity = (
            getattr(cond, "name", ""),
            tuple(sorted(params.items())),
            getattr(cond, "operator", None),
            getattr(cond, "threshold", None),
        )
        try:
            hash(identity)
        except TypeError:
            continue
        if identity in seen_conditions:
            problems.append(
                f"scanner condition[{idx}] duplicates "
                f"condition[{seen_conditions[identity]}] "
                f"({identity[0]!r} {dict(identity[1])!r} "
                f"{identity[2]!r} {identity[3]!r})"
            )
        else:
            seen_conditions[identity] = idx

    rank_by = getattr(definition, "rank_by", None)
    if not isinstance(rank_by, str) or not rank_by.strip():
        problems.append(f"scanner definition has invalid rank_by {rank_by!r}")

    limit = getattr(definition, "limit", None)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        problems.append(f"scanner definition has invalid limit {limit!r}")

    mode = getattr(definition, "mode", "scan")
    if not isinstance(mode, str) or not mode.strip():
        problems.append(f"scanner definition has invalid mode {mode!r}")

    timeframe = getattr(definition, "timeframe", None)
    tf_value: Any
    if isinstance(timeframe, Timeframe):
        tf_value = timeframe.value
    else:
        tf_value = getattr(timeframe, "value", timeframe)
    if tf_value not in TIMEFRAMES:
        problems.append(f"scanner definition has invalid timeframe {timeframe!r}")

    return problems
