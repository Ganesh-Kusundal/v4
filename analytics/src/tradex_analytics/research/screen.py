"""Set-wise screen over a lake window — the pipeline stage, in one pass (W3E).

The pipeline's screen stage asks ``ScannerEngine.screen`` for a ranked Top N by
streaming every bar of every symbol through a rolling buffer. That is the right
shape for a live session and the wrong shape for a research pass over history:
it recomputes the whole tail per (symbol, feature) as bars arrive, and it needs
the pipeline built first.

This module answers the same question from the lake instead, and is held equal
to the stage by ``test_setwise_screen_equals_pipeline_stage``:

* the **same** ``ScreenSpec`` (domain ``research.py``) supplies the expression,
  the feature definitions and the rank terms;
* the **same** ``AnalyticsEngine.indicator_values`` computes each feature, so a
  feature cannot mean one thing here and another in the stage;
* the **same** ordering: lexicographic rank terms with unknown last, then the
  immutable instrument id as the tie-break, then Top ``spec.top_n``.

What it does not do is compute fills, fees or PnL. A screen selects candidates;
pricing them is the backtest's job, and doing it here would put a second
economics implementation beside the one pipeline (Q4).

The lake arrives through :class:`BarHistoryPort`, not an import of ``market_data``:
``analytics`` may not import ``market_data`` (the import contract), and a port
is also what lets a test hand in bars without a lake on disk.

Labelling (W3E T3, §0.4): every outcome carries the universe snapshot date and
``survivorship_biased=True``. The universe CSVs are today's membership, so a
screen over last year's bars is measured on symbols that *survived* to today —
a bias, not a detail, and it stays labelled until W6B (point-in-time universe)
is un-deferred.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable

from tradex_domain.research import (
    PredicateOperator,
    RankDirection,
    ScreenExpression,
    ScreenSpec,
)

from tradex_analytics.engine import AnalyticsEngine


@runtime_checkable
class BarHistoryPort(Protocol):
    """The lake surface a research pass needs: bars, and nothing else."""

    def bars(
        self, instrument: Any, start: datetime, end: datetime
    ) -> Any:  # HistoricalSeries
        """Bars for *instrument* in ``[start, end]``, oldest first."""


@dataclass(frozen=True, slots=True)
class ScreenCandidate:
    """One symbol that passed the screen, with the values that decided it."""

    instrument: Any
    rank: int
    score: float
    #: ``(feature_id, value)`` pairs, sorted by feature id. A tuple, not a dict,
    #: because the outcome is frozen and an order makes two outcomes comparable.
    values: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class ScreenOutcome:
    """A ranked candidate set, labelled with where it came from."""

    candidates: tuple[ScreenCandidate, ...]
    spec_id: str
    spec_version: str
    #: ``screened`` for ``evaluate_screen``, ``scanned`` for ``evaluate_scan``.
    mode: str = "screened"
    #: The date the universe was taken from, when the caller knows it.
    universe_snapshot_date: date | None = None
    #: True until a point-in-time universe exists (W6B). Every result over a
    #: historical window carries it, because today's membership is not the
    #: membership of that window.
    survivorship_biased: bool = True
    #: Feature ids the spec declares, in declaration order — the columns of
    #: :attr:`ScreenCandidate.values`.
    feature_ids: tuple[str, ...] = field(default_factory=tuple)

    @property
    def instruments(self) -> tuple[Any, ...]:
        """The selected instruments, in rank order."""
        return tuple(candidate.instrument for candidate in self.candidates)

    def labels(self) -> dict[str, Any]:
        """The labelling a report must show beside the numbers."""
        return {
            "mode": self.mode,
            "spec_id": self.spec_id,
            "spec_version": self.spec_version,
            "universe_snapshot_date": (
                None
                if self.universe_snapshot_date is None
                else self.universe_snapshot_date.isoformat()
            ),
            "survivorship_biased": self.survivorship_biased,
        }


def _passes(node: ScreenExpression, values: Mapping[str, float | None]) -> bool:
    """Evaluate one ``ScreenExpression`` against a row's feature values.

    Unknown (``None``) is never a match. This mirrors ``_screen_passes`` in
    ``tradex_strategy.core.scanner`` line for line — ``analytics`` may not
    import ``strategy`` — and the equality test is what keeps the two honest:
    a divergence fails there rather than in a report nobody re-checks.
    """
    if node.kind == "all":
        return all(_passes(child, values) for child in node.children)
    if node.kind == "any":
        return any(_passes(child, values) for child in node.children)
    value = values.get(node.feature_id or "")
    if value is None:
        return False
    bound = float(node.bounds[0])
    op = node.operator
    if op is None:  # a leaf without an operator failed ``ScreenExpression``'s own check
        return False
    if op is PredicateOperator.BETWEEN:
        return bound <= value <= float(node.bounds[1])
    return {
        PredicateOperator.GT: value > bound,
        PredicateOperator.GTE: value >= bound,
        PredicateOperator.LT: value < bound,
        PredicateOperator.LTE: value <= bound,
        PredicateOperator.EQ: value == bound,
    }[op]


def _tail(values: Sequence[float | None]) -> float | None:
    """The last known value, or ``None`` when the feature never warmed up."""
    return next((value for value in reversed(values) if value is not None), None)


def _feature_values(
    spec: ScreenSpec, series: Any, engine: AnalyticsEngine
) -> dict[str, float | None]:
    """One row's feature values, computed by the pipeline's own engine."""
    if series is None or not getattr(series, "candles", None):
        return {definition.feature_id: None for definition in spec.feature_definitions}
    out: dict[str, float | None] = {}
    for definition in spec.feature_definitions:
        # ``close`` is not an indicator: the stage reads the tail bar's close
        # directly, and asking the registry for it raises. Mirror that here so
        # the two implementations agree on the most common feature of all.
        if definition.calculation_id.lower() == "close":
            out[definition.feature_id] = float(series.candles[-1].ohlc.close.value)
            continue
        params = dict(definition.parameters)
        values = engine.indicator_values(series, definition.calculation_id, **params)
        out[definition.feature_id] = _tail(values)
    return out


def _rank_key(spec: ScreenSpec, row: tuple[Any, dict[str, float | None]]) -> tuple[Any, ...]:
    """The stage's ordering, exactly: rank terms, unknown last, then the id."""
    instrument, values = row
    parts: list[Any] = []
    for term in spec.rank_terms:
        value = values.get(term.feature_id)
        sign = -1.0 if term.direction is RankDirection.DESCENDING else 1.0
        parts.append((value is None, 0.0 if value is None else sign * value))
    parts.append(str(instrument.instrument_id))
    return tuple(parts)


def _evaluate(
    spec: ScreenSpec,
    *,
    lake: BarHistoryPort,
    universe: Iterable[Any],
    start: datetime,
    end: datetime,
    mode: str,
    top_n: int | None,
    engine: AnalyticsEngine | None = None,
    universe_snapshot_date: date | None = None,
) -> ScreenOutcome:
    analytics = engine or AnalyticsEngine()
    rows: list[tuple[Any, dict[str, float | None]]] = []
    for instrument in universe:
        series = lake.bars(instrument, start, end)
        values = _feature_values(spec, series, analytics)
        if _passes(spec.expression, values):
            rows.append((instrument, values))
    rows.sort(key=lambda row: _rank_key(spec, row))

    first = spec.rank_terms[0].feature_id
    limit = len(rows) if top_n is None else top_n
    built: list[ScreenCandidate] = []
    for index, (instrument, values) in enumerate(rows[:limit]):
        first_value = values.get(first)
        built.append(
            ScreenCandidate(
                instrument=instrument,
                rank=index + 1,
                score=0.0 if first_value is None else float(first_value),
                values=tuple(
                    (feature_id, float(value))
                    for feature_id, value in sorted(values.items())
                    if value is not None
                ),
            )
        )
    candidates = tuple(built)
    return ScreenOutcome(
        candidates=candidates,
        spec_id=spec.id,
        spec_version=spec.version,
        mode=mode,
        universe_snapshot_date=universe_snapshot_date,
        survivorship_biased=True,
        feature_ids=tuple(d.feature_id for d in spec.feature_definitions),
    )


def evaluate_screen(
    spec: ScreenSpec,
    *,
    lake: BarHistoryPort,
    universe: Iterable[Any],
    start: datetime,
    end: datetime,
    engine: AnalyticsEngine | None = None,
    universe_snapshot_date: date | None = None,
) -> ScreenOutcome:
    """Rank ``universe`` with *spec* over ``[start, end]``, Top ``spec.top_n``.

    *start* must leave room for the spec's warmup (``max(lookback)`` bars
    before the decision moment): a feature that has not warmed up is unknown,
    and unknown fails every predicate that reads it — the same rule the stage
    applies, not a silent zero.
    """
    return _evaluate(
        spec,
        lake=lake,
        universe=universe,
        start=start,
        end=end,
        mode="screened",
        top_n=spec.top_n,
        engine=engine,
        universe_snapshot_date=universe_snapshot_date,
    )


def evaluate_scan(
    spec: ScreenSpec,
    *,
    lake: BarHistoryPort,
    universe: Iterable[Any],
    start: datetime,
    end: datetime,
    engine: AnalyticsEngine | None = None,
    universe_snapshot_date: date | None = None,
) -> ScreenOutcome:
    """The same ranking without the Top-N cut, labelled ``scanned``.

    The scan stage consumes the whole ranked set (the strategy bindings decide
    what to do with it), so this is :func:`evaluate_screen` with
    ``top_n = len(universe)`` and a different label — same expression, same
    features, same order.
    """
    return _evaluate(
        spec,
        lake=lake,
        universe=universe,
        start=start,
        end=end,
        mode="scanned",
        top_n=None,
        engine=engine,
        universe_snapshot_date=universe_snapshot_date,
    )


__all__ = [
    "BarHistoryPort",
    "ScreenCandidate",
    "ScreenOutcome",
    "evaluate_scan",
    "evaluate_screen",
]
