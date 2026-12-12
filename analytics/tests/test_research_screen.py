"""W3E — the set-wise screen equals the pipeline's screen stage.

The risk this file exists for: a research screen is a second implementation of
the same predicates and the same indicators, and a second implementation that
nobody holds to the first is how a study reports names the live pipeline would
never have selected. Every parity test here runs both sides on the same bars.

The other two tests are the wave-6 gate's other half: a result must carry the
universe snapshot date and the survivorship label (§0.4, W3E T3), and a screen
must not price anything — no fills, no fees, no PnL (Q4).
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_analytics.engine import AnalyticsEngine
from tradex_analytics.research import evaluate_scan, evaluate_screen
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, HistoricalSeries
from tradex_domain.research import (
    FeatureDefinition,
    PredicateOperator,
    RankDirection,
    RankTerm,
    ScreenExpression,
    ScreenSpec,
)
from tradex_domain.value_objects import Price, Quantity
from tradex_strategy.core.scanner import ScannerEngine

_DECISION = datetime(2026, 6, 25, 15, 30)
_BARS = 30


def _series(symbol: str, closes: list[float]) -> list[Candle]:
    out = []
    for index, close in enumerate(closes):
        price = Price(Decimal(str(close)))
        out.append(
            Candle(
                instrument=Equity.of("NSE", symbol),
                timeframe=Timeframe.D1,
                ohlc=OHLC(open=price, high=price, low=price, close=price),
                volume=Quantity(Decimal("1000")),
                timestamp=_DECISION - timedelta(days=len(closes) - index),
            )
        )
    return out


def _history(closes: dict[str, list[float]]) -> dict[str, list[Candle]]:
    return {symbol: _series(symbol, series) for symbol, series in closes.items()}


class _Lake:
    """The lake port the screen needs: bars, and nothing else."""

    def __init__(self, bars: dict[str, list[Candle]]) -> None:
        self._bars = bars

    def bars(self, instrument, start, end):
        candles = self._bars[str(instrument.symbol)]
        return HistoricalSeries(
            instrument=instrument,
            timeframe=Timeframe.D1,
            candles=list(candles),
            start=candles[0].timestamp,
            end=candles[-1].timestamp,
        )


def _ramp(base: float, step: float) -> list[float]:
    return [base + step * i for i in range(_BARS)]


def _spec(
    *, top_n: int = 3, feature_id: str = "px",
    calculation_id: str = "close", lookback: int = 1,
    parameters: dict | None = None, operator=PredicateOperator.GT,
    bound: str = "10", direction=RankDirection.DESCENDING,
) -> ScreenSpec:
    return ScreenSpec(
        id="s",
        version="1",
        expression=ScreenExpression(
            kind="leaf", operator=operator, feature_id=feature_id,
            bounds=(Decimal(bound),),
        ),
        feature_definitions=(
            FeatureDefinition(
                feature_id=feature_id, calculation_id=calculation_id,
                version="1", input_field="close", timeframe="1d",
                lookback=lookback, unit="inr", parameters=parameters or {},
            ),
        ),
        rank_terms=(RankTerm(feature_id=feature_id, direction=direction),),
        top_n=top_n,
        decision_schedule=("15:30",),
    )


def _stage(bars: dict[str, list[Candle]], engine: AnalyticsEngine | None = None):
    scanner = ScannerEngine(
        object(), analytics=engine, min_call_interval=0.0, as_of=_DECISION
    )
    for candles in bars.values():
        for candle in candles:
            scanner.consume(candle)
    return scanner


def _rows(results) -> list[tuple[str, int, float]]:
    return [
        (result.instrument.symbol, result.rank, round(result.score, 6))
        for result in results
    ]


def _wise_rows(outcome) -> list[tuple[str, int, float]]:
    return [
        (candidate.instrument.symbol, candidate.rank, round(candidate.score, 6))
        for candidate in outcome.candidates
    ]


# -- T1/T2: the two implementations agree ----------------------------------


def test_setwise_screen_equals_pipeline_stage() -> None:
    closes = {
        "AAA": _ramp(50, 1), "BBB": _ramp(90, -0.5), "CCC": _ramp(70, 0.2),
        "DDD": [5.0] * _BARS, "EEE": _ramp(90, -0.5),
    }
    bars = _history(closes)
    universe = [Equity.of("NSE", symbol) for symbol in closes]
    spec = _spec(top_n=3)

    stage = _stage(bars).screen(spec, universe)
    wise = evaluate_screen(
        spec, lake=_Lake(bars), universe=universe,
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    assert _wise_rows(wise) == _rows(stage)
    # Scores: AAA 79.0, CCC 75.8, BBB/EEE 75.5 (tie broken by instrument id),
    # DDD 5.0 filtered out by the > 10 predicate.
    assert [row[0] for row in _wise_rows(wise)] == ["AAA", "CCC", "BBB"]


def test_setwise_screen_equals_the_stage_for_an_indicator_feature() -> None:
    """Same engine, same indicator: a moving average, not the raw close."""
    closes = {
        "AAA": _ramp(100, 2), "BBB": _ramp(100, -1), "CCC": _ramp(100, 0.5),
    }
    bars = _history(closes)
    universe = [Equity.of("NSE", symbol) for symbol in closes]
    spec = _spec(
        top_n=2, feature_id="sma", calculation_id="sma", lookback=5,
        parameters={"length": 5}, bound="50",
    )

    stage = _stage(bars, AnalyticsEngine()).screen(spec, universe)
    wise = evaluate_screen(
        spec, lake=_Lake(bars), universe=universe,
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
        engine=AnalyticsEngine(),
    )

    assert _wise_rows(wise) == _rows(stage)


def test_a_screen_with_no_match_returns_an_empty_set() -> None:
    bars = _history({"AAA": _ramp(1, 1)})
    outcome = evaluate_screen(
        _spec(bound="10000"), lake=_Lake(bars),
        universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    assert outcome.candidates == ()


def test_an_unwarmed_feature_is_unknown_and_fails_the_predicate() -> None:
    """Two bars cannot warm a 20-bar average: unknown is not a pass."""
    bars = _history({"AAA": [100.0, 100.0]})
    spec = _spec(
        feature_id="sma", calculation_id="sma", lookback=20,
        parameters={"length": 20}, bound="0",
    )
    outcome = evaluate_screen(
        spec, lake=_Lake(bars), universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
        engine=AnalyticsEngine(),
    )

    assert outcome.candidates == ()


def test_scan_is_the_ranking_without_the_top_n_cut() -> None:
    closes = {"AAA": _ramp(50, 1), "BBB": _ramp(80, 0), "CCC": _ramp(60, 0)}
    bars = _history(closes)
    universe = [Equity.of("NSE", symbol) for symbol in closes]

    scanned = evaluate_scan(
        _spec(top_n=1), lake=_Lake(bars), universe=universe,
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )
    screened = evaluate_screen(
        _spec(top_n=1), lake=_Lake(bars), universe=universe,
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    assert scanned.mode == "scanned"
    assert screened.mode == "screened"
    assert len(scanned.candidates) == 3
    assert len(screened.candidates) == 1
    assert scanned.candidates[0] == screened.candidates[0]


# -- T3: the result is labelled with what the universe is ------------------


def test_a_result_carries_the_universe_snapshot_and_the_bias_label() -> None:
    from datetime import date

    bars = _history({"AAA": _ramp(50, 1)})
    outcome = evaluate_screen(
        _spec(), lake=_Lake(bars), universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
        universe_snapshot_date=date(2026, 6, 25),
    )

    labels = outcome.labels()
    assert labels["universe_snapshot_date"] == "2026-06-25"
    assert labels["survivorship_biased"] is True
    assert labels["mode"] == "screened"
    assert labels["spec_id"] == "s"
    assert labels["spec_version"] == "1"


def test_a_result_without_a_snapshot_says_so_rather_than_guessing() -> None:
    bars = _history({"AAA": _ramp(50, 1)})
    outcome = evaluate_screen(
        _spec(), lake=_Lake(bars), universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    assert outcome.labels()["universe_snapshot_date"] is None
    assert outcome.survivorship_biased is True


# -- Q4: a screen selects, it does not price -------------------------------


def test_a_screen_outcome_carries_no_fill_fee_or_pnl() -> None:
    bars = _history({"AAA": _ramp(50, 1)})
    outcome = evaluate_screen(
        _spec(), lake=_Lake(bars), universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    fields = {field.name for field in dataclasses.fields(outcome.candidates[0])}
    fields |= {field.name for field in dataclasses.fields(outcome)}
    for banned in ("fill", "fills", "fees", "pnl", "price"):
        assert not any(banned in name for name in fields), banned


def test_a_candidate_records_the_values_that_decided_it() -> None:
    bars = _history({"AAA": _ramp(50, 1)})
    outcome = evaluate_screen(
        _spec(), lake=_Lake(bars), universe=[Equity.of("NSE", "AAA")],
        start=_DECISION - timedelta(days=_BARS), end=_DECISION,
    )

    candidate = outcome.candidates[0]
    assert candidate.values == (("px", 79.0),)
    assert candidate.score == pytest.approx(79.0)
    assert outcome.feature_ids == ("px",)
