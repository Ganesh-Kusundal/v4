"""The one gated-strategy composition, shared by the brain backtest and live.

An inner strategy per instrument behind one strategy id, behind one
``RuleGate`` (state per instrument), behind one ``SquareOff``. Backtest and
live build it here so they cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, time
from typing import Any

from tradex_domain.constants import DEFAULT_SQUARE_OFF
from tradex_domain.rule_set import RuleSet
from tradex_strategy.core.rule_gate import RuleGate
from tradex_strategy.core.square_off import SquareOff, parse_square_off

from tradex_application.backtest_runs import STRATEGY_DEFAULTS, default_strategy_factory


def full_params(strategy_id: str, params: Mapping[str, Any] = {}) -> dict[str, Any]:  # noqa: B006 - read only
    """The strategy's default parameters with ``params`` on top."""
    return {**STRATEGY_DEFAULTS[strategy_id], **params}


class PerInstrument:
    """One inner strategy per instrument, behind one strategy id.

    Deliberately exposes no ``signals``: the pipeline's recording bridge turns a
    strategy's ``signals`` list into orders, and that list would include the
    entries the gate dropped.
    """

    def __init__(self, strategy_id: str, by_instrument: dict[Any, Any]) -> None:
        self.strategy_id = strategy_id
        self._by_instrument = by_instrument
        #: Read by the strategy engine's router, so only these symbols' bars arrive.
        self.instruments = tuple(by_instrument)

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


@dataclass(frozen=True)
class GatedStrategy:
    strategy: SquareOff | RuleGate
    gate: RuleGate


def build_gated_strategy(
    rule_set: RuleSet,
    instruments: Mapping[str, Any],
    *,
    interval_seconds: int,
    square_off: str | None = DEFAULT_SQUARE_OFF,
    strategy_id: str | None = None,
    watchlist: Callable[[date], frozenset[str] | None] | None = None,
    scan_time: time | None = None,
) -> GatedStrategy:
    """``instruments`` maps instrument id to instrument; ``strategy_id`` is the id
    the outer strategy reports (default ``rule_set.strategy_id``).

    Pass ``square_off=None`` for swing/daily runs that hold across sessions.
    """
    params = full_params(rule_set.strategy_id, rule_set.params)
    inner = PerInstrument(
        strategy_id or rule_set.strategy_id,
        {
            key: default_strategy_factory(rule_set.strategy_id, instrument, dict(params))
            for key, instrument in instruments.items()
        },
    )
    gate = RuleGate(inner, rule_set, watchlist=watchlist, scan_time=scan_time)
    if square_off is None:
        return GatedStrategy(gate, gate)
    return GatedStrategy(SquareOff(gate, parse_square_off(square_off), interval_seconds), gate)
