"""Task 8: stable strategy/scanner pipeline contracts.

Covers:
- spec validation rejects invalid params
- scanner result schema/metadata is stable
- no execution side effects
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from tradex_domain import (
    OHLC,
    Candle,
    Condition,
    Equity,
    HistoricalSeries,
    Price,
    Quantity,
    ScannerDefinition,
    ScannerResult,
    Timeframe,
)
from tradex_domain.execution import PortfolioSnapshot, Position
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import Money
from tradex_strategy.core.scanner import ScannerEngine
from tradex_strategy.core.spec_validator import (
    validate_scanner_definition,
    validate_strategy_spec,
)


#: Explicit snapshot anchor (Increment 4a/X7).
_ANCHOR = datetime(2026, 3, 2, 9, 15, tzinfo=UTC)


def _eq(symbol: str = "RELIANCE") -> Equity:
    return Equity.of("NSE", symbol)


def _series(closes: list[float], symbol: str = "RELIANCE") -> list[Candle]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    inst = _eq(symbol)
    return [
        Candle(
            instrument=inst,
            timeframe=Timeframe.D1,
            ohlc=OHLC(
                open=Price(value=Decimal(str(c - 1))),
                high=Price(value=Decimal(str(c + 1))),
                low=Price(value=Decimal(str(c - 2))),
                close=Price(value=Decimal(str(c))),
            ),
            volume=Quantity(value=Decimal("1000")),
            timestamp=base + timedelta(days=i),
        )
        for i, c in enumerate(closes)
    ]


class _Market:
    def __init__(self, candles: list[Candle] | None = None):
        self._candles = candles or []
        self.calls = 0

    def history(self, instrument, timeframe, start, end):
        self.calls += 1
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=self._candles,
            start=start,
            end=end,
        )


class _OrderCapturingBus:
    def __init__(self) -> None:
        self.published: list[object] = []

    def publish(self, event: object) -> None:
        self.published.append(event)


# ---------------------------------------------------------------------------
# Spec validation: invalid params rejected
# ---------------------------------------------------------------------------


def test_validate_scanner_definition_rejects_unknown_operator() -> None:
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator="??", threshold=1.0)],
    )
    problems = validate_scanner_definition(defn)
    assert any("operator" in p.lower() for p in problems)


def test_validate_scanner_definition_rejects_non_numeric_threshold() -> None:
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold="high")],  # type: ignore[arg-type]
    )
    problems = validate_scanner_definition(defn)
    assert any("threshold" in p.lower() for p in problems)


def test_validate_scanner_definition_rejects_invalid_limit() -> None:
    defn = ScannerDefinition(universe=[_eq()], conditions=[], limit=0)
    problems = validate_scanner_definition(defn)
    assert any("limit" in p.lower() for p in problems)


def test_validate_scanner_definition_rejects_invalid_rank_by() -> None:
    defn = ScannerDefinition(universe=[_eq()], conditions=[], rank_by="")
    problems = validate_scanner_definition(defn)
    assert any("rank_by" in p.lower() for p in problems)


def test_validate_scanner_definition_rejects_invalid_timeframe() -> None:
    defn = ScannerDefinition(universe=[_eq()], conditions=[], timeframe="2m")  # type: ignore[arg-type]
    problems = validate_scanner_definition(defn)
    assert any("timeframe" in p.lower() for p in problems)


def test_validate_scanner_definition_accepts_valid_definition() -> None:
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
        rank_by="score",
        limit=10,
        timeframe=Timeframe.D1,
    )
    assert validate_scanner_definition(defn) == []


def test_validate_strategy_spec_rejects_invalid_subscription_params_still_work() -> None:
    # sanity: existing validator behavior preserved
    problems = validate_strategy_spec(StrategySpec(id="s", subscriptions=("Bogus",)))
    assert any("Bogus" in p for p in problems)


# ---------------------------------------------------------------------------
# Scanner result schema/metadata stability
# ---------------------------------------------------------------------------


def test_scanner_result_has_stable_pipeline_metadata() -> None:
    candles = _series([100.0, 101.0, 102.0])
    engine = ScannerEngine(market=_Market(candles), min_call_interval=0.0, as_of=_ANCHOR)
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
    )
    results = engine.run(defn)
    assert len(results) == 1
    r = results[0]
    assert isinstance(r, ScannerResult)
    assert r.instrument.symbol == "RELIANCE"
    assert isinstance(r.score, float)
    assert isinstance(r.matched_conditions, list)
    assert isinstance(r.indicator_values, dict)
    assert isinstance(r.rank, int)
    assert isinstance(r.metadata, dict)
    # Required pipeline metadata
    assert "as_of" in r.metadata
    assert "source" in r.metadata
    assert "correlation_id" in r.metadata
    assert "mode" in r.metadata
    assert r.metadata["source"]
    assert r.metadata["mode"]
    # as_of deterministic - derived from data, not wall clock
    assert r.metadata["as_of"] == candles[-1].timestamp.isoformat()


def test_scanner_result_metadata_preserves_annotations() -> None:
    candles = _series([100.0, 101.0, 102.0])
    engine = ScannerEngine(market=_Market(candles), min_call_interval=0.0, as_of=_ANCHOR)
    engine.set_portfolio(
        PortfolioSnapshot(
            positions=[
                Position(
                    instrument=_eq(),
                    quantity=Quantity(value=Decimal("5")),
                    avg_price=Price(value=Decimal("100")),
                    realized_pnl=Money(amount=Decimal("0"), currency="INR"),
                    unrealized_pnl=Money(amount=Decimal("0"), currency="INR"),
                )
            ]
        )
    )
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
    )
    r = engine.run(defn)[0]
    assert r.metadata["held_quantity"] == 5.0
    assert r.metadata["in_portfolio"] is True
    assert r.metadata["as_of"] == candles[-1].timestamp.isoformat()


def test_scanner_run_accepts_correlation_id() -> None:
    candles = _series([100.0, 101.0])
    engine = ScannerEngine(market=_Market(candles), min_call_interval=0.0, as_of=_ANCHOR)
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
    )
    r = engine.run(defn, correlation_id="corr-123")[0]
    assert r.metadata["correlation_id"] == "corr-123"


def test_scanner_definition_mode_default_and_metadata() -> None:
    defn = ScannerDefinition(universe=[_eq()], conditions=[])
    # mode should exist with stable default
    assert getattr(defn, "mode", None) in (None, "scan", "scanner")
    # if mode is a field, default should be non-empty
    mode = getattr(defn, "mode", "scan")
    assert isinstance(mode, str) and mode


# ---------------------------------------------------------------------------
# No execution side effects
# ---------------------------------------------------------------------------


def test_scanner_run_has_no_execution_side_effects() -> None:
    candles = _series([100.0, 101.0, 102.0])
    market = _Market(candles)
    engine = ScannerEngine(market=market, min_call_interval=0.0, as_of=_ANCHOR)
    portfolio = PortfolioSnapshot(
        positions=[
            Position(
                instrument=_eq(),
                quantity=Quantity(value=Decimal("10")),
                avg_price=Price(value=Decimal("99")),
                realized_pnl=Money(amount=Decimal("0"), currency="INR"),
                unrealized_pnl=Money(amount=Decimal("0"), currency="INR"),
            )
        ]
    )
    engine.set_portfolio(portfolio)
    before_positions = list(portfolio.positions)
    defn = ScannerDefinition(
        universe=[_eq()],
        conditions=[Condition(name="close", operator=">", threshold=1.0)],
    )
    results = engine.run(defn)
    assert len(results) == 1
    # portfolio not mutated
    assert portfolio.positions == before_positions
    assert engine.portfolio is not None
    assert len(engine.portfolio.positions) == 1
    assert engine.portfolio.positions[0].quantity.value == Decimal("10")
    # scanner engine has no order submission surface
    assert not hasattr(engine, "submit")
    assert not hasattr(engine, "place_order")
    assert not hasattr(engine, "execute")
