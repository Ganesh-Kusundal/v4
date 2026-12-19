"""Rule-set contract for the strategy brain.

A rule set is one existing strategy, its parameters and a fixed menu of
switches the code knows how to apply. A model proposes a :class:`RuleDiff`
(values to change, never new factors); :func:`apply_diff` validates it against
:data:`MENU` and returns the next :class:`RuleSet`. Hard rails (capital, the
stop, fees, slippage, square-off) are not in the menu and cannot be proposed.

The module imports nothing outside the standard library (domain purity).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any, Literal

from tradex_domain.selector import SELECTOR_RANK_CHOICES, SelectorError, SelectorSpec

#: Tunable parameter grids per strategy. A ``params.*`` change must pick a value
#: from the grid. Defaults live in ``tradex_application.backtest_runs``.
STRATEGY_PARAM_GRIDS: Mapping[str, Mapping[str, tuple[Any, ...]]] = {
    "sma_cross": {"fast": (3, 5, 8, 13), "slow": (20, 30, 50)},
    "mean_reversion": {"period": (7, 14, 21)},
    "bracket_breakout": {
        "lookback": (10, 20, 40),
        "stop_atr": (1.0, 1.5, 2.0),
        "reward": (1.5, 2.0, 3.0),
    },
    "ema_cross_long": {
        "fast": (10, 15, 20),
        "slow": (40, 50, 100),
        "stop_atr": (2.0, 2.5, 3.0),
    },
}

#: Params a strategy accepts but a diff may never change.
_FIXED_PARAMS: Mapping[str, Mapping[str, int]] = {
    "bracket_breakout": {"atr_period": 14},
    "ema_cross_long": {"atr_period": 14},
}

_INT_FIELDS = frozenset({"loss_cooldown_bars", "time_exit_bars", "selector.top_k"})
_REGIME_DEFAULTS: Mapping[str, Any] = {
    "vix_max": None,
    "index_trend_filter": "off",
    "min_breadth_pct": None,
}
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WINDOW_LOW, _WINDOW_HIGH = 9 * 60 + 15, 15 * 60  # 09:15 .. 15:00


class RuleSetError(ValueError):
    """A rule set or diff that the menu does not allow."""


@dataclass(frozen=True)
class FieldSpec:
    kind: Literal["choice", "number", "time_window", "params"]
    choices: tuple[str, ...] = ()
    low: Decimal | None = None
    high: Decimal | None = None
    off_allowed: bool = False


MENU: Mapping[str, FieldSpec] = {
    "strategy_id": FieldSpec("choice", choices=tuple(STRATEGY_PARAM_GRIDS)),
    "params": FieldSpec("params"),
    "side": FieldSpec("choice", choices=("both", "long", "short")),
    "regime_filter": FieldSpec("choice", choices=("off", "supertrend")),
    "vwap_side": FieldSpec("choice", choices=("off", "with")),
    "entry_window": FieldSpec("time_window"),
    "gap_max_pct": FieldSpec("number", low=Decimal("0.5"), high=Decimal("5.0"), off_allowed=True),
    "min_rel_volume": FieldSpec(
        "number", low=Decimal("0.5"), high=Decimal("3.0"), off_allowed=True
    ),
    "loss_cooldown_bars": FieldSpec("number", low=Decimal(0), high=Decimal(30)),
    "time_exit_bars": FieldSpec("number", low=Decimal(0), high=Decimal(75)),
    "risk_fraction": FieldSpec("number", low=Decimal("0.0025"), high=Decimal("0.02")),
    "vix_max": FieldSpec("number", low=Decimal("10"), high=Decimal("40"), off_allowed=True),
    "index_trend_filter": FieldSpec("choice", choices=("off", "with")),
    "min_breadth_pct": FieldSpec("number", low=Decimal("10"), high=Decimal("90"), off_allowed=True),
}

SELECTOR_MENU: Mapping[str, FieldSpec] = {
    "selector.scan_time": FieldSpec(
        "choice",
        choices=("09:20", "09:30", "09:45", "10:00", "10:15", "10:30", "11:00", "11:30"),
    ),
    "selector.rank_by": FieldSpec("choice", choices=SELECTOR_RANK_CHOICES),
    "selector.top_k": FieldSpec("number", low=Decimal(1), high=Decimal(15)),
    "selector.rel_vol_min": FieldSpec(
        "number", low=Decimal("0"), high=Decimal("10"), off_allowed=True
    ),
    "selector.gap_max_pct": FieldSpec(
        "number", low=Decimal("0.5"), high=Decimal("10.0"), off_allowed=True
    ),
    "selector.close_pos_min": FieldSpec(
        "number", low=Decimal("0"), high=Decimal("1"), off_allowed=True
    ),
}


def _decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise RuleSetError(f"{name}: expected a number, got {value!r}")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise RuleSetError(f"{name}: not a number: {value!r}") from None
    if not number.is_finite():
        raise RuleSetError(f"{name}: not finite: {value!r}")
    return number


def _minutes(name: str, value: Any) -> int:
    # fullmatch, not match: "$" also matches before a trailing newline ("09:30\n").
    match = _TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise RuleSetError(f"{name}: expected HH:MM, got {value!r}")
    return int(match[1]) * 60 + int(match[2])


def _coerce(name: str, value: Any, strategy_id: str, spec: FieldSpec | None = None) -> Any:
    """Canonical form of one menu field's value, or RuleSetError naming it."""
    spec = MENU[name] if spec is None else spec
    if spec.kind == "choice":
        if value not in spec.choices:
            raise RuleSetError(f"{name}: {value!r} is not one of {list(spec.choices)}")
        return value
    if spec.kind == "time_window":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise RuleSetError(f"{name}: expected [start, end], got {value!r}")
        start, end = (_minutes(name, v) for v in value)
        if not _WINDOW_LOW <= start < end <= _WINDOW_HIGH:
            raise RuleSetError(f"{name}: need 09:15 <= start < end <= 15:00, got {list(value)}")
        return (value[0], value[1])
    if spec.kind == "params":
        return _coerce_params(value, strategy_id)
    if value is None:
        if spec.off_allowed:
            return None
        raise RuleSetError(f"{name}: cannot be off")
    number = _decimal(name, value)
    if name in _INT_FIELDS:
        if number != number.to_integral_value():
            raise RuleSetError(f"{name}: must be a whole number, got {value!r}")
        number = number.to_integral_value()
    assert spec.low is not None and spec.high is not None
    if not spec.low <= number <= spec.high:
        raise RuleSetError(f"{name}: {value!r} outside {spec.low}..{spec.high}")
    return int(number) if name in _INT_FIELDS else Decimal(format(number.normalize(), "f"))


def _coerce_param(strategy_id: str, key: str, value: Any) -> Any:
    """The grid member equal to ``value`` (so 8 and "8" both give the int 8)."""
    grid = STRATEGY_PARAM_GRIDS[strategy_id].get(key)
    if grid is None:
        raise RuleSetError(f"params.{key}: not a tunable parameter of {strategy_id}")
    number = _decimal(f"params.{key}", value)
    for member in grid:
        if Decimal(str(member)) == number:
            return member
    raise RuleSetError(f"params.{key}: {value!r} is not in the grid {list(grid)}")


def _coerce_params(value: Any, strategy_id: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RuleSetError(f"params: expected a mapping, got {value!r}")
    fixed = _FIXED_PARAMS.get(strategy_id, {})
    out: dict[str, Any] = {}
    for key, raw in value.items():
        if key in fixed:
            if _decimal(f"params.{key}", raw) != fixed[key]:
                raise RuleSetError(f"params.{key}: fixed at {fixed[key]}, got {raw!r}")
            out[key] = fixed[key]
        else:
            out[key] = _coerce_param(strategy_id, key, raw)
    return MappingProxyType(out)


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Mapping):
        return {k: _json_value(v) for k, v in value.items()}
    return value


@dataclass(frozen=True)
class RuleSet:
    """One strategy plus the menu's switches; every field is validated on construction.

    ``params`` may be a subset of the strategy's parameters; the strategy
    wrapper fills the rest from its defaults.
    """

    strategy_id: str
    params: Mapping[str, Any]
    side: str = "both"
    regime_filter: str = "off"
    vwap_side: str = "off"
    entry_window: tuple[str, str] = ("09:20", "14:45")
    gap_max_pct: Decimal | None = None
    min_rel_volume: Decimal | None = None
    loss_cooldown_bars: int = 0
    time_exit_bars: int = 0
    risk_fraction: Decimal = Decimal("0.01")
    vix_max: Decimal | None = None
    index_trend_filter: str = "off"
    min_breadth_pct: Decimal | None = None
    version: int = 1
    selector: SelectorSpec | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise RuleSetError(f"version: expected an int >= 1, got {self.version!r}")
        strategy_id = _coerce("strategy_id", self.strategy_id, "")
        for name in MENU:
            object.__setattr__(self, name, _coerce(name, getattr(self, name), strategy_id))
        if isinstance(self.selector, Mapping):
            try:
                object.__setattr__(self, "selector", SelectorSpec.from_dict(self.selector))
            except SelectorError as exc:
                raise RuleSetError(f"selector: {exc}") from exc
        elif self.selector is not None and not isinstance(self.selector, SelectorSpec):
            raise RuleSetError(f"selector: expected SelectorSpec or None, got {self.selector!r}")

    @property
    def rule_hash(self) -> str:
        body = {
            k: v
            for k, v in self.to_dict().items()
            if k != "version"
            and not (k in _REGIME_DEFAULTS and getattr(self, k) == _REGIME_DEFAULTS[k])
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        out = {
            f.name: _json_value(getattr(self, f.name))
            for f in fields(self)
            if f.name != "selector"
        }
        if self.selector is not None:
            out["selector"] = self.selector.to_dict()
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RuleSet:
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise RuleSetError(f"unknown field(s): {sorted(unknown)}")
        if "strategy_id" not in data or "params" not in data:
            raise RuleSetError("strategy_id and params are required")
        return cls(**data)


@dataclass(frozen=True)
class RuleDiff:
    """Changes keyed by menu field; a parameter is the dotted key ``params.fast``."""

    changes: Mapping[str, Any]


def apply_diff(base: RuleSet, diff: RuleDiff, *, max_fields: int = 2) -> RuleSet:
    """Return ``base`` with the diff applied and ``version + 1``, or raise RuleSetError."""
    changes = diff.changes
    if not changes:
        raise RuleSetError("diff: empty")
    if len(changes) > max_fields:
        raise RuleSetError(f"diff: {len(changes)} fields exceeds the limit of {max_fields}")
    updates: dict[str, Any] = {}
    selector_updates: dict[str, Any] = {}
    params = dict(base.params)
    for key, raw in changes.items():
        if key.startswith("params."):
            name = key[len("params.") :]
            params[name] = _coerce_param(base.strategy_id, name, raw)
            continue
        if key.startswith("selector."):
            if base.selector is None:
                raise RuleSetError(f"{key}: selector is not enabled on this rule set")
            if key not in SELECTOR_MENU:
                raise RuleSetError(f"{key}: not a field of the selector menu")
            attr = key[len("selector.") :]
            selector_updates[attr] = _coerce(key, raw, base.strategy_id, SELECTOR_MENU[key])
            continue
        if key == "strategy_id":
            raise RuleSetError("strategy_id: fixed per run")
        if key not in MENU or key == "params":
            raise RuleSetError(f"{key}: not a field of the menu")
        updates[key] = _coerce(key, raw, base.strategy_id)
    if params != dict(base.params):
        updates["params"] = params
    if selector_updates:
        assert base.selector is not None
        try:
            next_selector = SelectorSpec(
                **{
                    **{f.name: getattr(base.selector, f.name) for f in fields(base.selector)},
                    **selector_updates,
                }
            )
        except SelectorError as exc:
            raise RuleSetError(f"selector: {exc}") from exc
        if next_selector != base.selector:
            updates["selector"] = next_selector
    if not updates or all(getattr(base, k) == v for k, v in updates.items()):
        raise RuleSetError("diff: changes nothing")
    return RuleSet(
        **{
            **{f.name: getattr(base, f.name) for f in fields(base)},
            **updates,
            "version": base.version + 1,
        }
    )


def diff_between(a: RuleSet, b: RuleSet) -> RuleDiff:
    """The diff that turns ``a`` into ``b`` (same strategy), apart from the version."""
    if a.strategy_id != b.strategy_id:
        raise RuleSetError("strategy_id: fixed per run")
    changes: dict[str, Any] = {}
    for name in MENU:
        if name == "strategy_id":
            continue
        if name == "params":
            for key in a.params.keys() | b.params.keys():
                if a.params.get(key) != b.params.get(key):
                    changes[f"params.{key}"] = b.params.get(key)
        elif getattr(a, name) != getattr(b, name):
            changes[name] = getattr(b, name)
    if (a.selector is None) != (b.selector is None):
        raise RuleSetError("selector: cannot diff between enabled and disabled selector")
    if a.selector is not None and b.selector is not None:
        for key in SELECTOR_MENU:
            attr = key[len("selector.") :]
            if getattr(a.selector, attr) != getattr(b.selector, attr):
                changes[key] = getattr(b.selector, attr)
    return RuleDiff(changes)
