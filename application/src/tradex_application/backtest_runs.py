"""The canonical backtest run service: requested window only, warmup primed.

A run over ``[start, end)`` may load earlier warmup bars so indicators and
strategy rolling state are primed before the first requested bar. Those
warmup bars feed the strategy engine (analytics ingest + ``on_bar``) but are
not trades, marks, benchmarks or day counts: the pipeline steps them in its
warmup mode and drops transient position state at the boundary.

The service owns no market-data or replay dependency: the caller injects the
bar loader and the engine factory (interfaces owns market resolution; replay
owns the concrete engine).
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from tradex_domain.timeframe import interval_seconds

_STRATEGIES: dict[str, tuple[str, str]] = {
    "sma_cross": ("sma_cross", "SmaCrossStrategy"),
    "mean_reversion": ("mean_reversion", "MeanReversionStrategy"),
    "bracket_breakout": ("bracket_breakout", "BracketBreakoutStrategy"),
}


class BacktestNoBarsError(ValueError):
    """The requested window holds no bars (warmup bars do not count)."""


class BacktestTape(list):
    """Event list carrying the warmup/window boundary to the engine.

    A ``list`` subclass keeps ``engine.run(strategy, candles)``'s two-argument
    call shape intact (tests substitute the engine with a two-arg stub) while
    letting the real driver know how many leading events are warmup.
    """

    def __init__(
        self,
        events: Iterable[Any] = (),
        *,
        warmup_count: int = 0,
        window_start: datetime | None = None,
    ) -> None:
        super().__init__(events)
        self.warmup_count = int(warmup_count)
        self.window_start = window_start


@dataclass(frozen=True)
class BacktestRunSpec:
    """One backtest request, already resolved to domain values."""

    instrument: Any
    timeframe: Any
    start: datetime
    end: datetime
    strategy_id: str
    params: dict[str, Any] = field(default_factory=dict)
    initial_capital: Any = 100_000
    warmup: timedelta = timedelta(days=1)
    source: str = "datalake"


@dataclass(frozen=True)
class BacktestRunOutput:
    """The in-window result plus the metadata report builders need."""

    result: Any
    bars_used: int
    warmup_bars: int
    window_start: datetime
    window_candles: list[Any]
    source: str
    square_off_applied: bool


def _default_strategy_factory(
    strategy_id: str, instrument: Any, params: dict[str, Any],
) -> Any:
    path = _STRATEGIES.get(strategy_id)
    if path is None:
        raise ValueError(
            f"unknown strategy {strategy_id!r}; one of {sorted(_STRATEGIES)}"
        )
    module_name, class_name = path
    cls = getattr(
        importlib.import_module(f"tradex_strategy.extensions.strategies.{module_name}"),
        class_name,
    )
    return cls(strategy_id=f"{strategy_id}_chart", instrument=instrument, **params)


class BacktestRunService:
    """Run exactly the requested window through the shared pipeline driver."""

    def __init__(
        self,
        *,
        loader: Callable[[Any, Any, datetime, datetime], Sequence[Any]],
        engine_factory: Callable[[Any], Any],
        strategy_factory: Callable[[str, Any, dict[str, Any]], Any] | None = None,
    ) -> None:
        self._loader = loader
        self._engine_factory = engine_factory
        self._strategy_factory = strategy_factory or _default_strategy_factory

    def run(self, spec: BacktestRunSpec) -> BacktestRunOutput:
        load_start = spec.start - spec.warmup
        events = list(self._loader(spec.instrument, spec.timeframe, load_start, spec.end))
        warmup: list[Any] = []
        window: list[Any] = []
        for event in events:
            ts = getattr(event, "timestamp", None)
            if ts is None:
                continue
            if ts < spec.start:
                warmup.append(event)
            elif ts < spec.end:
                window.append(event)
        if not window:
            raise BacktestNoBarsError(
                f"no bars for {spec.instrument.instrument_id} in the requested window"
            )

        params = dict(spec.params or {})
        raw_square_off = params.pop("square_off_time", None)
        strategy = self._strategy_factory(spec.strategy_id, spec.instrument, params)
        square_off_applied = raw_square_off is not None
        if square_off_applied:
            from tradex_strategy.core.square_off import SquareOff, parse_square_off

            strategy = SquareOff(
                strategy,
                parse_square_off(str(raw_square_off)),
                interval_seconds(spec.timeframe),
            )

        engine = self._engine_factory(spec.initial_capital)
        tape = BacktestTape(
            warmup + window,
            warmup_count=len(warmup),
            window_start=spec.start,
        )
        result = engine.run(strategy, tape)
        return BacktestRunOutput(
            result=result,
            bars_used=len(window),
            warmup_bars=len(warmup),
            window_start=spec.start,
            window_candles=window,
            source=spec.source,
            square_off_applied=square_off_applied,
        )


__all__ = [
    "BacktestNoBarsError",
    "BacktestRunOutput",
    "BacktestRunService",
    "BacktestRunSpec",
    "BacktestTape",
]
