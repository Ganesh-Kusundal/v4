"""What a screen declares versus what the scanner does (T08 slice 1).

Three statements, each pinned red before the change, plus the disclosure the
bounded reply then needs:

1. ``ScannerDefinition.rank_by`` is read by nothing in the evaluator. A screen
   that declared a ranking this evaluator does not implement silently got the
   score ranking instead, which is a substitution rather than an answer. This
   evaluator implements one ranking, so anything else is refused.
2. ``ScannerDefinition.limit`` was applied only by ``top()``, while the served
   path calls ``run()``, which returned the whole matched universe. The screen
   shows the operator its configured limit (``chart.py:988``) while the reply
   ignored it.
3. Final ties fell to ``instrument.symbol``, a display field. C03 requires the
   immutable instrument id, with symbol as display only.
4. Once ``run`` bounds the reply, the row count stops being the match count:
   coverage has to say how many the scan matched or a client reads a truncated
   answer as the whole one.

No bar in this file is invented. Every asserted price comes from the recorded
datalake at ``data/ohlcv/symbol=X/year=Y/month=M/data.parquet``, and the module
skips when that lake is absent rather than seeding a substitute.

Measured on this lake at the decision instant below (60-day D1 window): the
recorded closes are RELIANCE 1186.0 and TCS 2055.7, and of the five names in
``_RECORDED`` only ICICIBANK, RELIANCE and TCS clear ``close > 1000``. Those
real values are what put candidates on the same score, not an arrangement.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from tradex_domain import Condition, Equity, ScannerDefinition
from tradex_strategy.core.scanner import ScannerEngine

_DECISION = datetime(2026, 9, 30, 15, 30)
_WINDOW = (_DECISION - timedelta(days=60), _DECISION)
#: Recorded symbols chosen so that several clear a floor and tie on score.
_RECORDED = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK"]
#: Below every recorded close in that group, so all three admit on 1 of 1.
_FLOOR = 1000.0


@pytest.fixture(autouse=True)
def recorded_lake_or_skip() -> None:
    """Measured 2026-12-10 (ledger §37): every case in this file reaches the lake
    through ``_engine()``, so unlike ``test_scanner_timeframe.py`` this guard
    skips nothing that could otherwise run.
    """
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root

    if not ParquetStorage(datalake_root()).symbols():
        pytest.skip("no recorded datalake")


def _engine() -> ScannerEngine:
    from tradex_market_data.market_provider import BulkPrefetchMarketProvider

    return ScannerEngine(
        BulkPrefetchMarketProvider(_RECORDED, *_WINDOW),
        min_call_interval=0.0,
        as_of=_DECISION,
    )


def _definition(**kw) -> ScannerDefinition:
    return ScannerDefinition(
        universe=[Equity.of("NSE", s) for s in _RECORDED],
        conditions=[
            Condition(name="close", params={}, operator=">", threshold=_FLOOR)
        ],
        **kw,
    )


def test_a_rank_by_the_evaluator_does_not_implement_is_refused() -> None:
    """An unread field is a silent substitution, so it must raise.

    ``not_a_rank_basis`` is a basis neither evaluator implements. The real
    ``rel_vol`` is not used here because the SQL route does implement it
    (``lake_query.py``): a basis that lands in the Python evaluator one day would
    turn this refusal into a regression someone has to delete rather than a
    contract the engine keeps.
    """
    from tradex_strategy.core.scanner import ScannerRankUnavailableError

    engine = _engine()
    definition = _definition(rank_by="not_a_rank_basis")
    with pytest.raises(ScannerRankUnavailableError):
        engine.run(definition)
    with pytest.raises(ScannerRankUnavailableError):
        engine.top(definition, limit=2)


def test_top_serves_more_rows_than_the_definition_limit_bounds_run_to() -> None:
    """``top`` takes the caller's number; ``definition.limit`` bounds ``run``.

    Fold ``top`` back onto ``run`` and this is the test that goes red: the same
    ranked scan has to serve 2 rows to a caller that asks for 2 even though the
    screen declares 1.
    """
    definition = _definition(limit=1)
    engine = _engine()

    served = engine.run(definition)
    assert len(served) == 1, "definition.limit must bound run()"

    rows = engine.top(definition, limit=2)
    assert len(rows) == 2, "the caller's limit overrides definition.limit"
    assert [r.rank for r in rows] == [1, 2], "served rows stay in ranked order"


def test_coverage_discloses_more_matches_than_the_reply_serves() -> None:
    """Truncation is a fact the reply has to carry, not one it may hide.

    Three of the five recorded names clear ``close > 1000`` and the screen
    declares ``limit=1``, so the scan matched 3 and served 1. Coverage that only
    counted what was read let a client read the served row count as the match
    count.
    """
    engine = _engine()
    served = engine.run(_definition(limit=1))

    assert len(served) == 1
    coverage = engine.scan_coverage
    assert coverage["matched"] == 3, "matched is the whole scan, not the slice"
    assert coverage["matched"] > len(served)
    assert coverage["instruments"] == 5


def test_the_declared_limit_bounds_run_not_only_top() -> None:
    results = _engine().run(_definition(limit=2))
    assert len(results) == 2
    assert [r.rank for r in results] == [1, 2]


def test_equal_scores_order_on_the_instrument_id_not_the_display_symbol() -> None:
    """Two records carry the display symbol ``TCS``, so only the id can rank them.

    ``Equity.of("NSE", "TCS-EQ")`` is the provider spelling of the same recorded
    name: ``Instrument.__post_init__`` normalizes the *display* field to ``TCS``
    (``normalize_symbol`` drops the ``-EQ`` suffix) while ``InstrumentId`` keeps
    the raw underlying, so both candidates report symbol ``TCS`` and the same
    recorded close of 2055.7, under the ids ``NSE:TCS-EQ`` and ``NSE:TCS``.
    Ordering on the display field leaves them tied, and the reply then depends
    on the order the caller listed them in; ordering on the immutable id decides
    them.

    RELIANCE (recorded close 1186.0) clears the ``close > 1000`` floor but not
    ``close > 1500``, so it scores 0.5 against both TCS records' 1.0: the score
    stays the primary key and the id only breaks the genuine tie.

    What this pins stops at ordering. Everything that has to *find* an
    instrument rather than rank it still keys on the display symbol
    (``_instrument_key`` in ``scanner.py``, used by the warm buffer, the result
    cache and ``coverage``), so ``NSE:TCS`` and ``NSE:TCS-EQ`` share one buffer,
    one cache entry and one name in ``symbols_without_data``. And C03's rule
    that duplicates are deduplicated *before* Top N (blueprint :313) is not
    implemented here: both rows above are served, so a real duplicate pair can
    occupy two of the 20 slots a screen shows a trader. Dedup is deliberately
    left out of this round -- it decides which names reach a screen and belongs
    with D1 and the universe work, not beside a sort fix.
    """
    definition = ScannerDefinition(
        universe=[
            Equity.of("NSE", "TCS-EQ"),
            Equity.of("NSE", "TCS"),
            Equity.of("NSE", "RELIANCE"),
        ],
        conditions=[
            Condition(name="close", params={}, operator=">", threshold=_FLOOR),
            Condition(name="close", params={}, operator=">", threshold=1500.0),
        ],
        rank_by="score",
        limit=99,
    )
    results = _engine().run(definition)

    assert [(r.instrument.symbol, r.score) for r in results] == [
        ("TCS", 1.0),
        ("TCS", 1.0),
        ("RELIANCE", 0.5),
    ], "the recorded score groups the tie-break has to decide inside"
    assert [str(r.instrument.instrument_id) for r in results] == [
        "NSE:TCS",
        "NSE:TCS-EQ",
        "NSE:RELIANCE",
    ], "tied candidates are not ordered by the immutable instrument id"
    assert [r.rank for r in results] == [1, 2, 3]


# --- W2C T4: ScannerEngine evaluates a ScreenSpec ----------------------------

def _screen_engine(closes: dict[str, float]) -> ScannerEngine:
    """Engine warmed through ``consume`` -- no provider, no lake."""
    from decimal import Decimal

    from tradex_domain import OHLC, Candle, Price, Quantity, Timeframe

    engine = ScannerEngine(object(), min_call_interval=0.0, as_of=_DECISION)
    for sym, close in closes.items():
        p = Price(value=Decimal(str(close)))
        engine.consume(Candle(
            instrument=Equity.of("NSE", sym), timeframe=Timeframe.D1,
            ohlc=OHLC(open=p, high=p, low=p, close=p),
            volume=Quantity(value=Decimal("1")), timestamp=_DECISION - timedelta(hours=1),
        ))
    return engine


def _spec(top_n: int):
    from decimal import Decimal

    from tradex_domain.research import (
        FeatureDefinition,
        PredicateOperator,
        RankDirection,
        RankTerm,
        ScreenExpression,
        ScreenSpec,
    )

    return ScreenSpec(
        id="s", version="1",
        expression=ScreenExpression(
            kind="leaf", operator=PredicateOperator.GT, feature_id="px", bounds=(Decimal("10"),)
        ),
        feature_definitions=(FeatureDefinition(
            feature_id="px", calculation_id="close", version="1", input_field="close",
            timeframe="1d", lookback=1, unit="inr"),),
        rank_terms=(RankTerm(feature_id="px", direction=RankDirection.DESCENDING),),
        top_n=top_n, decision_schedule=("15:30",),
    )


def test_top_n_is_by_score_not_name() -> None:
    # Alphabetical order is the reverse of score order; LOW fails the filter.
    closes = {"AAA": 50.0, "BBB": 90.0, "CCC": 70.0, "DDD": 5.0, "EEE": 90.0}
    engine = _screen_engine(closes)
    universe = [Equity.of("NSE", s) for s in closes]

    got = engine.screen(_spec(top_n=3), universe)

    assert [r.instrument.symbol for r in got] == ["BBB", "EEE", "CCC"]  # tie BBB/EEE -> id
    assert [r.rank for r in got] == [1, 2, 3]
    assert [r.score for r in got] == [90.0, 90.0, 70.0]
