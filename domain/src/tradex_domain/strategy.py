"""Strategy and scanner objects (FDS 05 §6.6/§6.8, decision D-12)."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.execution import Position
from tradex_domain.instruments import Instrument
from tradex_domain.serialization import Serializable
from tradex_domain.value_objects import Money, Price, Quantity


@dataclass(frozen=True, slots=True)
class Bracket(Serializable):
    """Protective levels a strategy declares on a signal.

    ``stop`` and ``target`` are a **pair**: both are required, so a lone leg
    cannot be expressed (the venue's composite endpoint is the only carrier, and
    a lone leg used to be dropped silently). ``trail`` is an optional trailing
    distance in price units.
    """

    stop: Price
    target: Price
    trail: Price | None = None


@dataclass(frozen=True, slots=True)
class Signal(Serializable):
    instrument: Instrument
    direction: OrderSide
    #: Signal *quality* — how convincing the setup is, for logging, ranking and
    #: selection. **It is not a size and must never be read as one.** It used to
    #: be the order quantity (``abs(signal.strength)`` in the strategy engine
    #: and the backtest bridge), which made every strategy in the repository
    #: trade one share, because every strategy emits ``strength=1.0``. Size is
    #: the sizer's decision; a strategy states intent with ``quantity`` and lets
    #: ``PositionSizer`` turn that into a clamped order size.
    strength: float
    reason: str
    #: Explicit order size in units, or ``None`` to ask the sizer for the
    #: risk-derived size. Nullable because ``None`` is a meaningful instruction
    #: ("size this"), not an error — but a signal must either set it or knowingly
    #: leave it null; nothing downstream may fall back to a default quantity.
    #: Whatever a strategy does set is still clamped by the sizer to whole lots
    #: and to the configured per-order notional.
    quantity: Quantity | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    #: UTC timestamp of the event that produced this signal. ``None`` keeps
    #: hand-built signals backward-compatible; time-aware engines (backtest,
    #: replay) use it to align fills to the correct bar instead of matching
    #: signals to candles sequentially.
    timestamp: datetime | None = None
    #: Protective stop/target pair, the one declaration path. Replaces the
    #: ``metadata['stop_loss_price'|'target_price']`` keys, which are still read
    #: for one wave through :meth:`effective_bracket` (deprecated).
    bracket: Bracket | None = None
    #: The strategy that emitted the signal. Orders also carry a strategy id
    #: (``OrderRequest.strategy_id``); the engine copies this onto the order, so
    #: this is the origin, not a second competing carrier.
    strategy_id: str | None = None
    #: Timestamp of the candle that produced the signal. ``timestamp`` above has
    #: the same role and is the **deprecated spelling**: each is mirrored into
    #: the other at construction, so readers may migrate to ``candle_ts`` one
    #: caller at a time and the two can never disagree.
    candle_ts: datetime | None = None

    def __post_init__(self) -> None:
        if self.candle_ts is None and self.timestamp is not None:
            object.__setattr__(self, "candle_ts", self.timestamp)
        elif self.timestamp is None and self.candle_ts is not None:
            object.__setattr__(self, "timestamp", self.candle_ts)
        elif self.timestamp != self.candle_ts:
            raise ValueError("Signal.timestamp and Signal.candle_ts must agree")

    def effective_bracket(self) -> Bracket | None:
        """``bracket``, else the pair read from the deprecated metadata keys.

        Both legacy keys must be present; a lone key yields ``None`` (a lone leg
        stays invalid). Remove with the wave that migrates the strategies.
        """
        if self.bracket is not None:
            return self.bracket
        stop = self.metadata.get("stop_loss_price")
        target = self.metadata.get("target_price")
        if stop is None or target is None:
            return None
        warnings.warn(
            "Signal.metadata['stop_loss_price'/'target_price'] is deprecated; "
            "declare Signal.bracket instead",
            DeprecationWarning,
            stacklevel=2,
        )
        as_price = lambda v: v if isinstance(v, Price) else Price(value=v)  # noqa: E731
        return Bracket(stop=as_price(stop), target=as_price(target))


@dataclass(frozen=True, slots=True)
class StrategyContext(Serializable):
    """Context passed to strategy callbacks.

    Strategies read through the views below (``market``, ``position``,
    ``portfolio``, ``analytics``), populated by the engine from its own
    state. The engine owns the state and hands the strategy something it can
    read but not write — no live service handle crosses this boundary.

    **Deprecated, and unpopulated:** the ``positions``/``balance`` fields
    predate the ``portfolio`` view and are not filled by ``_make_context``.
    ``portfolio`` is canonical — one balance + positions read from the same
    providers — and is what strategies must read. The two legacy fields are
    kept only so existing keyword constructions keep working; nothing reads
    them, so they are dead weight and slated for removal.
    """

    instruments: tuple[Instrument, ...] = ()
    #: Deprecated: superseded by ``portfolio.positions``; never populated.
    positions: tuple[Position, ...] = ()
    position: Position | None = None
    #: Deprecated: superseded by ``portfolio.balance``; never populated.
    balance: Money | None = None
    timestamp: datetime | None = None
    bar_count: int = 0
    #: Read-only analytics view for the current (instrument, timeframe),
    #: or None when no AnalyticsRuntime is wired. Strategies read indicator
    #: values from this view instead of computing them locally.
    analytics: Any = None
    #: Read-only market view: the latest quote per instrument as tracked by
    #: the engine, or None when no quote has been seen.
    market: Any = None
    #: Read-only portfolio view: a balance + positions snapshot taken when
    #: the context is built, or None when no positions/balance provider is
    #: wired.
    portfolio: Any = None


@dataclass(frozen=True, slots=True)
class Condition(Serializable):
    """Scanner condition shape (D-12): no ``Any`` in public contracts."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)
    operator: str = ">"
    threshold: float | int | None = None


@dataclass(frozen=True, slots=True)
class ScannerDefinition(Serializable):
    universe: list[Instrument] = field(default_factory=list)
    conditions: list[Condition] = field(default_factory=list)
    rank_by: str = "score"
    limit: int = 20
    #: Bar timeframe the scanner evaluates on. D1 preserves the
    #: engine's historical daily-scan behaviour; an intraday value
    #: (M5/M15) makes ScannerEngine fetch and evaluate that timeframe.
    timeframe: Timeframe = Timeframe.D1
    #: Pipeline mode label carried through scan outputs for traceability
    #: (e.g. "scan", "screener", "backtest"). Stable, non-empty string.
    mode: str = "scan"


@dataclass(frozen=True, slots=True)
class ScannerResult(Serializable):
    instrument: Instrument
    score: float
    matched_conditions: list[str]
    indicator_values: dict[str, float]
    rank: int
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """What a strategy declares it needs, validated at startup.

    Read via ``getattr(strategy, "spec", None)`` — a strategy with no spec
    is valid (nothing to validate). This is metadata + validation only; it
    does not drive routing or computation.
    """

    id: str
    version: str = "1.0.0"
    scope: str = "INSTRUMENT"
    timeframes: tuple[Timeframe, ...] = ()
    warmup_bars: int = 0
    required_indicators: tuple[str, ...] = ()
    required_features: tuple[str, ...] = ()
    #: Event-type names the strategy subscribes to (``Candle``/``Quote``/
    #: ``Depth``/``Fill``). Empty is valid: a strategy may be quote-driven or
    #: consume no event stream at all. Validated at startup.
    subscriptions: tuple[str, ...] = ()


__all__ = [
    "Bracket",
    "Condition",
    "ScannerDefinition",
    "ScannerResult",
    "Signal",
    "StrategyContext",
    "StrategySpec",
]
