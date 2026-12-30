"""The canonical backtest run service: requested window only, warmup primed.

A run over ``[start, end]`` may load earlier warmup bars so indicators and
strategy rolling state are primed before the first requested bar. Those
warmup bars feed the strategy engine (analytics ingest + ``on_bar``) but are
not trades, marks, benchmarks or day counts: the pipeline steps them in its
warmup mode and drops transient position state at the boundary.

The service owns no market-data or replay dependency: the caller injects the
bar loader and the engine factory (interfaces owns market resolution; replay
owns the concrete engine). Research runs first normalise their wire request
into one immutable :class:`EffectiveRunSpec`; the hash and the execution both
read that object, never a second parse of the HTTP body.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from types import MappingProxyType
from typing import Any

from tradex_domain.constants import DEFAULT_INITIAL_CAPITAL
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.risk_budget import REQUIRED_RISK_LIMITS, UNBOUNDED, RiskLimits
from tradex_domain.timeframe import interval_seconds
from tradex_domain.timeframe import normalize as normalize_timeframe
from tradex_domain.timezones import IST_ZONE


@dataclass(frozen=True)
class StrategyEntry:
    """A backtestable strategy: its class name and its editable defaults."""

    class_name: str
    defaults: dict[str, Any]


#: Backtestable strategies, keyed by id, which is also the module name under
#: ``tradex_strategy.extensions.strategies``. To add one, write a class there
#: that follows the ``Strategy`` protocol, takes ``(strategy_id, instrument,
#: **defaults)`` and returns at most one ``Signal`` from ``on_bar``; declare
#: ``stop`` and optional ``target`` on entries and set ``reduce_only`` on exits;
#: then add one entry here. A parameter's type is its default's type, so write
#: float defaults as floats.
#: A registry test also requires a ``StrategyDefinition`` per chart-offered id,
#: imported and listed in ``__all__`` in that package's ``__init__.py``.
STRATEGIES: dict[str, StrategyEntry] = {
    "sma_cross": StrategyEntry("SmaCrossStrategy", {"fast": 5, "slow": 20}),
    "mean_reversion": StrategyEntry("MeanReversionStrategy", {"period": 14}),
    "bracket_breakout": StrategyEntry(
        "BracketBreakoutStrategy",
        {"lookback": 20, "atr_period": 14, "stop_atr": 1.5, "reward": 2.0},
    ),
    "ema_cross_long": StrategyEntry(
        "EmaCrossLongStrategy",
        {"fast": 20, "slow": 50, "atr_period": 14, "stop_atr": 2.5},
    ),
    # Numbers only, which is all the chart's form edits. ``entry_start``,
    # ``max_trades`` and ``flip`` keep their constructor defaults there.
    "halftrend_momentum": StrategyEntry(
        "HalfTrendMomentumStrategy",
        {"capital_per_stock": 100_000.0, "size_pct": 0.95, "max_daily_loss_pct": 0.05},
    ),
}

#: Views of ``STRATEGIES`` for the chart and research routes.
STRATEGY_DEFAULTS: dict[str, dict[str, Any]] = {
    name: entry.defaults for name, entry in STRATEGIES.items()
}
#: Dotted ``module.Class`` form for the routes that import by name.
STRATEGY_FACTORIES: dict[str, str] = {
    name: f"{name}.{entry.class_name}" for name, entry in STRATEGIES.items()
}
STRATEGY_PARAM_TYPES: dict[str, str] = {
    param: type(default).__name__
    for entry in STRATEGIES.values()
    for param, default in entry.defaults.items()
}

_RISK_DECIMAL_FIELDS = {
    "max_order_value",
    "max_position_value",
    "max_daily_loss_amt",
    "max_drawdown_pct",
    "max_gross_exposure",
    "max_net_exposure",
}


_SIZING_KEYS = ("max_order_value", "risk_fraction")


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


def _canonical_decimal(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _canonical_value(value: Any) -> Any:
    """Turn a value into JSON-safe plain data (sorting mapping keys)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return _canonical_value(value.value)
    if isinstance(value, Decimal):
        return _canonical_decimal(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, (str, int, float)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_value(value[key])
            for key in sorted(value, key=lambda item: str(item))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical_value(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    if is_dataclass(value) and not isinstance(value, type):
        out = {
            f.name: _canonical_value(getattr(value, f.name)) for f in fields(value)
        }
        out["__type__"] = f"{type(value).__module__}.{type(value).__qualname__}"
        return out
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return _canonical_value(to_dict())
    return value


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _freeze(value[key]) for key in sorted(value, key=lambda k: str(k))}
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(item) for item in value)
    return value


def _unfreeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _unfreeze(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_unfreeze(item) for item in value]
    if isinstance(value, frozenset):
        return sorted((_unfreeze(item) for item in value), key=str)
    return value


def _parse_equity(raw: Any) -> Equity:
    if isinstance(raw, Equity):
        return raw
    text = str(raw).strip()
    if ":" in text:
        exchange, symbol = text.split(":", 1)
        return Equity.of(exchange.strip().upper() or "NSE", symbol.strip().upper())
    return Equity.of("NSE", text.upper())


def _as_naive_ist(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError(f"expected a datetime, got {value!r}")
    if value.tzinfo is not None:
        value = value.astimezone(IST_ZONE).replace(tzinfo=None)
    return value


def _wire_number(value: Any) -> Decimal:
    """*value* as a Decimal; anything that is not a number is NaN."""
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal("NaN")


def risk_limits_from_mapping(raw: Any) -> RiskLimits:
    """Build domain ``RiskLimits`` from its wire dict (or the default opt-out).

    Absent risk is the explicit ``UNBOUNDED`` default the research route has
    always used. Wire decimals are accepted as strings, numbers or Decimal.
    """
    if raw is None or (isinstance(raw, Mapping) and not raw):
        return RiskLimits(
            max_order_value=UNBOUNDED,
            max_position_value=UNBOUNDED,
            max_orders_per_minute=-1,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
        )
    if isinstance(raw, RiskLimits):
        return raw
    if not isinstance(raw, Mapping):
        raise ValueError("risk must be an object")
    known = {f.name for f in fields(RiskLimits)}
    data = {str(key): value for key, value in raw.items()}  # "__type__" is our own tag
    # A misspelled limit silently dropped would run unbounded.
    if unknown := sorted(k for k in set(data) - known if not k.startswith("__")):
        raise ValueError(f"risk has unknown limit(s): {', '.join(unknown)}")
    missing = [name for name in REQUIRED_RISK_LIMITS if name not in data]
    if missing:
        raise ValueError(f"risk missing required limit(s): {', '.join(missing)}")
    kwargs: dict[str, Any] = {}
    for f in fields(RiskLimits):
        if f.name not in data:
            continue
        value = data[f.name]
        if value is None:
            if f.name in REQUIRED_RISK_LIMITS:
                raise ValueError(f"risk limit {f.name!r} cannot be null")
            kwargs[f.name] = None
            continue
        if f.name == "require_fresh_marks":
            kwargs[f.name] = bool(value)
            continue
        number = _wire_number(value)
        opted_out = number == UNBOUNDED and f.name != "max_mark_age_seconds"
        if not (number.is_finite() and (number >= 0 or opted_out)):
            raise ValueError(
                f"risk {f.name} must be a number of 0 or more"
                f"{'' if f.name == 'max_mark_age_seconds' else ' (-1 is unlimited)'}"
                f", got {value!r}"
            )
        if f.name in _RISK_DECIMAL_FIELDS:
            kwargs[f.name] = number
        elif f.name == "max_orders_per_minute":
            kwargs[f.name] = int(number)
        elif f.name == "max_mark_age_seconds":
            kwargs[f.name] = float(number)
    return RiskLimits(**kwargs)


_SESSION_SECONDS = 375 * 60  # 09:15-15:30
# Any numeric param is read as a lookback, so a size ({"quantity": 100000}) must not become one.
_MAX_WARMUP_BARS = 500


def warmup_for(strategy_id: str, params: Mapping[str, Any], timeframe: Any) -> timedelta:
    """Calendar span of warm-up bars that covers the longest lookback in *params*.

    Doubled and padded so weekends and holidays cannot leave it short; extra
    warm-up bars only prime indicators, they never trade.
    """
    merged = {**STRATEGY_DEFAULTS.get(strategy_id, {}), **params}
    numbers = (v for v in merged.values() if isinstance(v, (int, float)) and v is not True)
    bars = min(max((int(v) for v in numbers), default=1), _MAX_WARMUP_BARS)
    per_session = max(1, _SESSION_SECONDS // interval_seconds(timeframe))
    sessions = -(-max(bars, 1) // per_session)
    return timedelta(days=sessions * 2 + 5)


def _canonical_risk(raw: Any) -> Mapping[str, Any]:
    limits = risk_limits_from_mapping(raw)
    return _freeze(_canonical_value(limits))


def _checked_sizing(raw: Mapping[str, Any] | None) -> Any:
    """The sizing mapping, refusing anything the engine would silently not apply."""
    values = dict(raw or {})
    if unknown := sorted(set(values) - set(_SIZING_KEYS)):
        raise ValueError(f"sizing has unknown key(s): {', '.join(unknown)}")
    for key, value in values.items():
        if value is None:
            continue
        number = _wire_number(value)
        if not (number.is_finite() and number > 0):
            raise ValueError(f"sizing {key} must be a positive number, got {value!r}")
        if key == "risk_fraction" and number > 1:
            raise ValueError(f"sizing risk_fraction must be at most 1, got {value!r}")
    return _freeze(_canonical_value(values))


def _normalise_params(strategy_id: str, raw: Mapping[str, Any] | None) -> Any:
    values = dict(raw or {})
    raw_square_off = values.pop("square_off_time", None)
    square_off: str | None = None
    if raw_square_off is not None:
        from tradex_strategy.core.square_off import parse_square_off

        square_off = parse_square_off(str(raw_square_off)).strftime("%H:%M")

    defaults = STRATEGY_DEFAULTS.get(strategy_id)
    if defaults is None:
        params = {str(key): _canonical_value(value) for key, value in values.items()}
    else:
        params = dict(defaults)
        allowed = set(defaults)
        for key, value in values.items():
            if key in allowed:
                kind = STRATEGY_PARAM_TYPES.get(key)
                if kind == "int":
                    params[key] = int(value)
                elif kind == "float":
                    params[key] = float(value)
                else:
                    params[key] = _canonical_value(value)
            elif key in STRATEGY_PARAM_TYPES:
                # The chart builder filters params not declared by this
                # strategy, so they do not change the run it executes.
                continue
            else:
                # Left in place: the builder rejects unknown params, and the
                # effective spec must still describe exactly what was asked.
                params[str(key)] = _canonical_value(value)
    if square_off is not None:
        params["square_off_time"] = square_off
    return _canonical_value(params)


@dataclass(frozen=True, slots=True, eq=True)
class EffectiveRunSpec:
    """The canonical, JSON-round-trippable spec a research run executes."""

    mode: str = "backtested"
    universe: tuple[str, ...] = ()
    strategy_id: str = "sma_cross"
    params: Mapping[str, Any] = field(default_factory=dict)
    interval: str = "1d"
    start: datetime | None = None
    end: datetime | None = None
    window_days: int | None = None
    as_of: datetime | None = None
    initial_capital: int = int(DEFAULT_INITIAL_CAPITAL)
    sizing: Mapping[str, Any] = field(default_factory=dict)
    risk: Mapping[str, Any] = field(default_factory=dict)
    fill_model: str = "simulated"
    screen: Mapping[str, Any] | None = None
    scan: Mapping[str, Any] | None = None
    warmup_days: int | None = None
    source: str = "datalake"

    def __post_init__(self) -> None:
        mode = str(self.mode)
        if mode not in {"backtested", "screened"}:
            raise ValueError(f"unknown research mode {mode!r}")
        object.__setattr__(self, "mode", mode)

        ids = dict.fromkeys(str(_parse_equity(item).instrument_id) for item in self.universe)
        # A backtest runs universe[0], so the caller's order is part of the spec.
        universe = tuple(ids) if mode == "backtested" else tuple(sorted(ids))
        object.__setattr__(self, "universe", universe)

        object.__setattr__(self, "strategy_id", str(self.strategy_id))
        object.__setattr__(
            self,
            "params",
            _freeze(_normalise_params(str(self.strategy_id), self.params)),
        )

        interval = normalize_timeframe(self.interval)[1].value
        object.__setattr__(self, "interval", interval)

        object.__setattr__(self, "start", _as_naive_ist(self.start))
        object.__setattr__(self, "end", _as_naive_ist(self.end))
        object.__setattr__(self, "as_of", _as_naive_ist(self.as_of))
        if self.window_days is not None:
            object.__setattr__(self, "window_days", int(self.window_days))

        capital = self.initial_capital
        if not capital:
            capital_value: int | float = int(DEFAULT_INITIAL_CAPITAL)
        else:
            numeric = float(capital)
            capital_value = int(numeric) if numeric.is_integer() else numeric
        object.__setattr__(self, "initial_capital", capital_value)
        object.__setattr__(self, "sizing", _checked_sizing(self.sizing))
        object.__setattr__(self, "risk", _canonical_risk(self.risk))
        if self.fill_model not in ("simulated", "stress"):
            raise ValueError(f"unknown fill_model {self.fill_model!r}; 'simulated' or 'stress'")
        object.__setattr__(
            self,
            "screen",
            None if self.screen is None else _freeze(_canonical_value(self.screen)),
        )
        object.__setattr__(
            self,
            "scan",
            None if self.scan is None else _freeze(_canonical_value(self.scan)),
        )
        warmup_days = (
            warmup_for(self.strategy_id, _unfreeze(self.params), Timeframe(interval)).days
            if self.warmup_days is None
            else int(self.warmup_days)
        )
        object.__setattr__(self, "warmup_days", warmup_days)
        object.__setattr__(self, "source", str(self.source))

    def to_dict(self) -> dict[str, Any]:
        """Plain canonical mapping (JSON-safe, order-independent by value)."""
        return {
            "mode": self.mode,
            "universe": list(self.universe),
            "strategy_id": self.strategy_id,
            "params": _unfreeze(self.params),
            "interval": self.interval,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "window_days": self.window_days,
            "as_of": self.as_of.isoformat() if self.as_of else None,
            "initial_capital": self.initial_capital,
            "sizing": _unfreeze(self.sizing),
            "risk": _unfreeze(self.risk),
            "fill_model": self.fill_model,
            "screen": _unfreeze(self.screen),
            "scan": _unfreeze(self.scan),
            "warmup_days": self.warmup_days,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EffectiveRunSpec:
        names = {f.name for f in fields(cls)}
        return cls(**{str(k): v for k, v in data.items() if str(k) in names})

    def spec_hash(self) -> str:
        return effective_spec_hash(self)

    def __hash__(self) -> int:
        return hash(self.spec_hash())

    def to_plan(self) -> Any:
        """Rebuild the domain ``PlanSpec`` for the screened driver."""
        from tradex_domain.plan import PlanSpec
        from tradex_domain.research import ScreenSpec
        from tradex_domain.strategy import ScannerDefinition, StrategySpec

        screen = (
            ScreenSpec.from_dict(_unfreeze(self.screen))
            if self.screen is not None
            else None
        )
        scan = (
            ScannerDefinition.from_dict(_unfreeze(self.scan))
            if self.scan is not None
            else None
        )
        return PlanSpec(
            universe=self.universe,
            screen=screen,
            scan=scan,
            strategy=StrategySpec(id=self.strategy_id),
            risk=risk_limits_from_mapping(_unfreeze(self.risk)),
            sizing=_unfreeze(self.sizing),
            fill_model=self.fill_model,
        )


def effective_spec_hash(spec: EffectiveRunSpec | Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of the effective run spec."""
    if isinstance(spec, Mapping):
        spec = EffectiveRunSpec.from_dict(spec)
    if not isinstance(spec, EffectiveRunSpec):
        raise TypeError(f"expected EffectiveRunSpec, got {type(spec).__name__}")
    canonical = json.dumps(
        spec.to_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def build_effective_run_spec(**values: Any) -> EffectiveRunSpec:
    """Build the one effective spec that is both hashed and executed."""
    return EffectiveRunSpec(**values)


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
    #: Engine limits a run asked for; empty means the engine's own defaults.
    #: Keys: risk_limits (RiskLimits), max_order_value, risk_fraction, execution_policy.
    engine_limits: dict[str, Any] = field(default_factory=dict)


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
    #: First bar time (IST wall clock) at which square-off is due, else None.
    square_off_trigger: Any | None = None


def default_strategy_factory(
    strategy_id: str, instrument: Any, params: dict[str, Any],
) -> Any:
    entry = STRATEGIES.get(strategy_id)
    if entry is None:
        raise ValueError(
            f"unknown strategy {strategy_id!r}; one of {sorted(STRATEGIES)}"
        )
    cls = getattr(
        importlib.import_module(f"tradex_strategy.extensions.strategies.{strategy_id}"),
        entry.class_name,
    )
    return cls(strategy_id=f"{strategy_id}_chart", instrument=instrument, **params)


def _engine_limits(spec: EffectiveRunSpec) -> dict[str, Any]:
    """What the spec asks the engine to enforce, beyond its defaults."""
    out: dict[str, Any] = {}
    limits = risk_limits_from_mapping(_unfreeze(spec.risk))
    if limits != risk_limits_from_mapping(None):
        out["risk_limits"] = limits
    if spec.fill_model == "stress":
        out["execution_policy"] = "stress"
    for key in _SIZING_KEYS:
        if spec.sizing.get(key) is not None:
            out[key] = Decimal(str(spec.sizing[key]))
    return out


def _as_backtest_spec(spec: BacktestRunSpec | EffectiveRunSpec) -> BacktestRunSpec:
    if isinstance(spec, BacktestRunSpec):
        return spec
    if not isinstance(spec, EffectiveRunSpec):
        raise TypeError(f"expected BacktestRunSpec or EffectiveRunSpec, got {type(spec).__name__}")
    if spec.mode != "backtested":
        raise ValueError(f"cannot run a {spec.mode!r} spec through the backtest engine")
    if not spec.universe:
        raise ValueError("universe is empty: a backtest needs an instrument")
    if spec.start is None or spec.end is None:
        raise ValueError("a backtest needs a requested start and end")
    return BacktestRunSpec(
        instrument=_parse_equity(spec.universe[0]),
        timeframe=Timeframe(spec.interval),
        start=spec.start,
        end=spec.end,
        strategy_id=spec.strategy_id,
        params=_unfreeze(spec.params),
        initial_capital=spec.initial_capital,
        warmup=timedelta(days=spec.warmup_days),
        source=spec.source,
        engine_limits=_engine_limits(spec),
    )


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
        self._strategy_factory = strategy_factory or default_strategy_factory

    def run(self, spec: BacktestRunSpec | EffectiveRunSpec) -> BacktestRunOutput:
        spec = _as_backtest_spec(spec)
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
            elif ts <= spec.end:  # the chart sends its last bar's time as `to`
                window.append(event)
        if not window:
            raise BacktestNoBarsError(
                f"no bars for {spec.instrument.instrument_id} in the requested window"
            )

        params = dict(spec.params or {})
        raw_square_off = params.pop("square_off_time", None)
        strategy = self._strategy_factory(spec.strategy_id, spec.instrument, params)
        square_off_applied = raw_square_off is not None
        square_off_trigger: Any | None = None
        wrapper: Any | None = None
        if square_off_applied:
            from tradex_strategy.core.square_off import SquareOff, parse_square_off

            wrapper = SquareOff(
                strategy,
                parse_square_off(str(raw_square_off)),
                interval_seconds(spec.timeframe),
            )
            strategy = wrapper
            square_off_trigger = wrapper.trigger_time

        engine = self._engine_factory(spec.initial_capital, **spec.engine_limits)
        tape = BacktestTape(
            warmup + window,
            warmup_count=len(warmup),
            window_start=spec.start,
        )
        result = engine.run(strategy, tape)
        if wrapper is not None:
            wrapper.finalize()
        return BacktestRunOutput(
            result=result,
            bars_used=len(window),
            warmup_bars=len(warmup),
            window_start=spec.start,
            window_candles=window,
            source=spec.source,
            square_off_applied=square_off_applied,
            square_off_trigger=square_off_trigger,
        )


__all__ = [
    "BacktestNoBarsError",
    "BacktestRunOutput",
    "BacktestRunService",
    "BacktestRunSpec",
    "BacktestTape",
    "EffectiveRunSpec",
    "STRATEGIES",
    "STRATEGY_DEFAULTS",
    "STRATEGY_FACTORIES",
    "STRATEGY_PARAM_TYPES",
    "StrategyEntry",
    "build_effective_run_spec",
    "warmup_for",
    "effective_spec_hash",
    "risk_limits_from_mapping",
]
