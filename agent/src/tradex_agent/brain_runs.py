"""Strategy brain run functions: a ``RuleSet`` plus bars in, a ``BacktestResult`` out.

The composition root of the brain's runs. Every run is one engine run with one
shared account: one strategy per instrument behind one ``RuleGate`` (which
keeps its state per instrument) and one ``SquareOff``, sized at the rule set's
``risk_fraction``. Hard rails (capital, costs, the square-off) are arguments of
:func:`make_run_fn`, never fields of the rule set.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from tradex_application.backtest_runs import (
    STRATEGY_DEFAULTS,
    BacktestTape,
    _default_strategy_factory,
)
from tradex_domain import Candle, Money, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.timeframe import interval_seconds
from tradex_execution.fee_processor import FeeProcessor
from tradex_execution.fees import FeeCalculator
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_replay.backtest import BacktestResult
from tradex_strategy.core.rule_gate import RuleGate, SkippedSetup
from tradex_strategy.core.square_off import SquareOff, parse_square_off

from tradex_agent.tools import build_backtest_engine


@dataclass(frozen=True)
class BrainResult(BacktestResult):
    """A ``BacktestResult`` that also carries the setups the rule gate dropped.

    A subclass because ``BacktestResult`` is frozen with slots, so it takes no
    extra attribute.
    """

    skipped: list[SkippedSetup] = field(default_factory=list)


class RunFn(Protocol):
    """``warmup`` bars prime indicators and the gate and never trade."""

    def __call__(
        self, rule_set: RuleSet, bars: Sequence[Candle], warmup: Sequence[Candle] = ()
    ) -> BrainResult: ...


def full_params(strategy_id: str, params: Mapping[str, Any] = {}) -> dict[str, Any]:  # noqa: B006 - read only
    """The strategy's default parameters with ``params`` on top."""
    return {**STRATEGY_DEFAULTS[strategy_id], **params}


def load_bars(
    symbols: Sequence[str], timeframe: str, start: datetime, end: datetime
) -> list[Candle]:
    """Lake bars (no broker) for every NSE symbol, in timestamp order."""
    loader, tf = MarketWindowLoader(), Timeframe(timeframe)
    bars = [
        bar
        for symbol in symbols
        for bar in loader.load(Equity.of("NSE", symbol), tf, start, end).candles
    ]
    return sorted(bars, key=lambda bar: bar.timestamp)  # stable: symbol order within a stamp


class _PerInstrument:
    """One inner strategy per instrument, behind one strategy id.

    Deliberately exposes no ``signals``: the pipeline's recording bridge turns a
    strategy's ``signals`` list into orders, and that list would include the
    entries the gate dropped.
    """

    def __init__(self, strategy_id: str, by_instrument: dict[Any, Any]) -> None:
        self.strategy_id = strategy_id
        self._by_instrument = by_instrument

    def on_bar(self, context: Any, candle: Any) -> Any:
        return self._by_instrument[candle.instrument.instrument_id].on_bar(context, candle)

    def on_fill(self, context: Any, fill: Any) -> None:
        inner = self._by_instrument.get(fill.instrument.instrument_id)
        if inner is not None:
            inner.on_fill(context, fill)

    def on_signal_dropped(self, signal: Any) -> None:
        inner = self._by_instrument.get(signal.instrument.instrument_id)
        hook = getattr(inner, "on_signal_dropped", None)
        if callable(hook):
            hook(signal)

    def reset_after_warmup(self) -> None:
        for inner in self._by_instrument.values():
            reset = getattr(inner, "reset_after_warmup", None)
            if callable(reset):
                reset()


def _with_fees(fills: Sequence[Any], engine: Any) -> list[Any]:
    """The fills with the fee each was charged: the engine books fees in its cash
    ledger and leaves ``Fill.fees`` empty, which made every scorecard gross of fees.

    Re-quoted in fill order through the engine's own (possibly scaled) calculator
    and a fresh per-order brokerage accrual, as the engine charged them.
    """
    # The engine's calculator, defaulted as BacktestEngine defaults it.
    processor = FeeProcessor(engine._fee_calculator or FeeCalculator())  # noqa: SLF001
    return [replace(f, fees=Money(amount=processor.compute_fee(f))) for f in fills]


def make_run_fn(
    *,
    capital: Decimal = Decimal("1000000"),
    cost_multiplier: float = 1.0,
    square_off: str = "15:00",
) -> RunFn:
    """A run function with the hard rails fixed: capital, costs and the square-off."""
    square_off_time = parse_square_off(square_off)

    def run(
        rule_set: RuleSet, bars: Sequence[Candle], warmup: Sequence[Candle] = ()
    ) -> BrainResult:
        events = [*warmup, *bars]
        params = full_params(rule_set.strategy_id, rule_set.params)
        instruments = {bar.instrument.instrument_id: bar.instrument for bar in events}
        inner = _PerInstrument(
            rule_set.strategy_id,
            {
                key: _default_strategy_factory(rule_set.strategy_id, instrument, dict(params))
                for key, instrument in instruments.items()
            },
        )
        gate = RuleGate(inner, rule_set)
        seconds = interval_seconds(events[0].timeframe) if events else 60
        strategy = SquareOff(gate, square_off_time, seconds)
        engine = build_backtest_engine(
            {"initial_capital": capital},
            risk_fraction=rule_set.risk_fraction,
            cost_multiplier=cost_multiplier,
        )
        tape = BacktestTape(
            events,
            warmup_count=len(warmup),
            window_start=bars[0].timestamp if bars else None,
        )
        result = engine.run(strategy, tape)
        return BrainResult(
            **{f.name: getattr(result, f.name) for f in fields(result)}
            | {"fill_records": _with_fees(result.fill_records, engine)},
            skipped=list(gate.skipped),
        )

    return run
