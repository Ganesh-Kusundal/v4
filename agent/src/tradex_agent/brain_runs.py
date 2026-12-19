"""Strategy brain run functions: a ``RuleSet`` plus bars in, a ``BacktestResult`` out.

The composition root of the brain's runs. Every run is one engine run with one
shared account: one strategy per instrument behind one ``RuleGate`` (which
keeps its state per instrument) and one ``SquareOff``, sized at the rule set's
``risk_fraction``. Hard rails (capital, costs, the square-off) are arguments of
:func:`make_run_fn`, never fields of the rule set.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from tradex_application.backtest_runs import BacktestTape
from tradex_application.rule_set_strategy import build_gated_strategy
from tradex_application.rule_set_strategy import full_params as full_params  # re-export
from tradex_domain import Candle, Money, Timeframe
from tradex_domain.constants import DEFAULT_SQUARE_OFF
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.selector import DailyWatchlist, SelectorSpec
from tradex_domain.timeframe import interval_seconds
from tradex_execution.fee_processor import FeeProcessor
from tradex_execution.fees import FeeCalculator
from tradex_market_data.intraday_selector import select_intraday_watchlists
from tradex_market_data.paths import datalake_root
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_replay.backtest import BacktestResult
from tradex_strategy.core.rule_gate import SkippedSetup
from tradex_strategy.core.square_off import parse_square_off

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
    square_off: str | None = DEFAULT_SQUARE_OFF,
    lake_root: Path | None = None,
    universe_symbols: Sequence[str] | None = None,
    watchlist_cache: dict[
        tuple[str, date, date, tuple[str, ...] | None], dict[date, DailyWatchlist]
    ] | None = None,
) -> RunFn:
    """A run function with the hard rails fixed: capital, costs and the square-off."""
    cache = watchlist_cache if watchlist_cache is not None else {}

    def watchlists_for(
        spec: SelectorSpec,
        start: date,
        end: date,
        pool: tuple[str, ...] | None,
    ) -> dict[date, DailyWatchlist]:
        key = (spec.selector_hash, start, end, pool)
        if key not in cache:
            root = lake_root if lake_root is not None else datalake_root()
            cache[key] = select_intraday_watchlists(
                root, spec, start, end, symbols=pool
            )
        return cache[key]

    def run(
        rule_set: RuleSet, bars: Sequence[Candle], warmup: Sequence[Candle] = ()
    ) -> BrainResult:
        events = [*warmup, *bars]
        watchlist_fn: Callable[[date], frozenset[str] | None] | None = None
        scan_time: time | None = None
        warmup_count = len(warmup)
        if rule_set.selector is not None and events:
            start = bars[0].timestamp.date() if bars else events[0].timestamp.date()
            end = bars[-1].timestamp.date() if bars else events[-1].timestamp.date()
            pool = (
                tuple(universe_symbols)
                if universe_symbols is not None
                else tuple(sorted({bar.instrument.symbol for bar in events}))
            )
            watchlists = watchlists_for(rule_set.selector, start, end, pool)
            union_symbols = frozenset(s for wl in watchlists.values() for s in wl.picks)
            events = [bar for bar in events if bar.instrument.symbol in union_symbols]
            warmup_count = sum(1 for bar in warmup if bar.instrument.symbol in union_symbols)
            watchlist_fn = lambda d: (  # noqa: E731
                frozenset(str(Equity.of("NSE", s).instrument_id) for s in watchlists[d].picks)
                if d in watchlists
                else frozenset()
            )
            scan_time = parse_square_off(rule_set.selector.scan_time)
        instruments = {bar.instrument.instrument_id: bar.instrument for bar in events}
        seconds = interval_seconds(events[0].timeframe) if events else 60
        gated = build_gated_strategy(
            rule_set,
            instruments,
            interval_seconds=seconds,
            square_off=square_off,
            watchlist=watchlist_fn,
            scan_time=scan_time,
        )
        gate, strategy = gated.gate, gated.strategy
        engine = build_backtest_engine(
            {"initial_capital": capital},
            risk_fraction=rule_set.risk_fraction,
            cost_multiplier=cost_multiplier,
            strict_brackets=True,
        )
        tape = BacktestTape(
            events,
            warmup_count=warmup_count,
            window_start=bars[0].timestamp if bars else None,
        )
        result = engine.run(strategy, tape)
        return BrainResult(
            **{f.name: getattr(result, f.name) for f in fields(result)}
            | {"fill_records": _with_fees(result.fill_records, engine)},
            skipped=list(gate.skipped),
        )

    return run
