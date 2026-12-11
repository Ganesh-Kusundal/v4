"""IndicatorRegistry — first-class, thread-safe registry of indicator specs.

The registry is the single dispatch seam for every indicator computation:
``AnalyticsEngine.indicator_values`` resolves a name through it instead of a
hardcoded ``if/elif`` selector. Indicator modules opt in by decorating their
compute function (or spec) with :func:`register_indicator`, so adding a new
indicator is a single import-time action.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    """One registered indicator: metadata + callable + plot shape."""

    id: str
    name: str
    category: str
    placement: str  # 'overlay' | 'pane'
    params: tuple[tuple[str, str, Any], ...]  # (name, type, default)
    plots: tuple[tuple[str, str, str], ...]  # (plot key, kind, title)
    levels: tuple[dict[str, Any], ...] = ()  # fixed reference lines
    fn: Callable[..., Any] | None = None


@dataclass(frozen=True, slots=True)
class IndicatorResult:
    """Aligned computation output: one value-list per output key."""

    values: dict[str, list] = field(default_factory=dict)

    def __getitem__(self, key: str) -> list:
        # Convenience: ``result['value']`` reads like a dict without
        # forcing callers to spell out ``.values['value']`` every time.
        return self.values[key]

    def __contains__(self, key: str) -> bool:
        return key in self.values

    def keys(self):
        return self.values.keys()


class IndicatorRegistry:
    """Thread-safe, insertion-ordered map from indicator name to spec.

    Last registration wins on duplicate ids. Discovery is supported through
    :meth:`all` (preserves the order in which indicators were registered,
    which the catalogue/openapi endpoints depend on).

    The container value type is ``Any`` so tests can register stubs; production
    stores :class:`IndicatorSpec`.
    """

    def __init__(self) -> None:
        self._specs: dict[str, Any] = {}
        self._legacy_aliases: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()

    def register(self, name: str, spec: Any) -> None:
        """Id-or-replace registration; safe to call concurrently."""
        with self._lock:
            self._specs[name] = spec

    def get(self, name: str) -> Any:
        """Return the spec for *name*; raise ``KeyError`` if unknown."""
        # Fast path: read without the lock; the dict swap is atomic in CPython
        # and a stale miss is recovered on retry.
        spec = self._specs.get(name)
        if spec is not None:
            return spec
        with self._lock:
            spec = self._specs.get(name)
            if spec is None:
                raise KeyError(f"unknown indicator: {name!r}")
            return spec

    def all(self) -> tuple[Any, ...]:
        """All registered specs in insertion order — for discovery/openapi."""
        with self._lock:
            return tuple(self._specs.values())

    def discard(self, name: str) -> None:
        """Remove *name* if present — used by tests to undo registrations."""
        with self._lock:
            self._specs.pop(name, None)

    def register_legacy_aliases(self, aliases: dict[str, dict[str, str]]) -> None:
        with self._lock:
            self._legacy_aliases.update(aliases)

    def get_legacy_aliases(self, indicator_id: str) -> dict[str, str]:
        with self._lock:
            return dict(self._legacy_aliases.get(indicator_id, {}))

    def compute(
        self, name: str, series: Any, **params: Any
    ) -> IndicatorResult:
        """Resolve *name* and delegate to the registered compute function.

        The compute function is called with ``(series, **params)``. If the
        result is already an :class:`IndicatorResult`, it is returned as-is;
        otherwise it is normalised into one (a list becomes the ``'value'``
        output; a dict becomes a 1:1 mapping of output names to value-lists).

        """
        spec = self.get(name)
        fn = spec.fn
        if fn is None:
            raise TypeError(
                f"indicator {name!r} is registered without a compute function"
            )
        raw = fn(series, **params)
        if isinstance(raw, IndicatorResult):
            return raw
        if isinstance(raw, dict):
            return IndicatorResult(values=dict(raw))
        return IndicatorResult(values={"value": raw})


# Module-level default registry — most callers want a single, process-wide
# instance populated by decorator-based self-registration at import time.
REGISTRY = IndicatorRegistry()
