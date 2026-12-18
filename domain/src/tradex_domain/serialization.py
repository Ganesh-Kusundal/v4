"""Generic domain serialization (D-10).

All v4 domain objects serialize to/from JSON-safe dicts via ``to_dict()`` /
``from_dict()``. The generic helpers handle Decimal, datetime/date, UUID,
enums, nested frozen dataclasses, tuples, lists, and dicts.

Conventions:
- ``Decimal`` -> ``str`` (lossless)
- ``datetime``/``date`` -> ``isoformat()``
- ``UUID`` -> ``str``
- ``StrEnum``/``Enum`` -> ``.value``
- dataclass -> ``{field: to_dict(value)}`` plus a ``__type__`` marker holding
  ``module.QualifiedName`` so ``from_dict()`` can rebuild concrete subclasses

Timestamp *parsing* (wire value -> ``datetime``) is centralised in
:func:`parse_timestamp`: one ordered format ladder serves the brokers, the
market-data catalog and ``from_dict()`` coercion, so the accepted shapes can
never drift apart.
"""

from __future__ import annotations

import functools
import importlib
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, get_args, get_origin, get_type_hints
from uuid import UUID

from tradex_domain.datetime_formats import DASHED_DATE, DASHED_DATETIME
from tradex_domain.errors import SDKError

_TYPE_KEY = "__type__"
_DOMAIN_PREFIX = "tradex_domain."


def parse_timestamp(value: str | int | float) -> datetime:
    """Parse a timestamp from various formats into a timezone-aware datetime.

    The single canonical timestamp entry point for the whole platform (REF-11):
    broker adapters (:func:`tradex_brokers.common.provider_common.parse_timestamp`
    is a thin wrapper kept for its public name), the market-data catalog, and
    :func:`from_dict` coercion all route through this ladder so the accepted
    wire shapes can never drift apart.

    Supports:
    - Unix epoch seconds (int/float)
    - Unix epoch milliseconds (int > 1e12)
    - ISO 8601 strings
    - Common broker date formats

    Parameters
    ----------
    value:
        The timestamp value.

    Returns
    -------
    datetime
        Timezone-aware datetime. Aware inputs keep their original offset;
        naive string hits are pinned to UTC; epoch inputs are UTC.

    Raises
    ------
    SDKError
        If the value cannot be parsed.
    """
    if isinstance(value, (int, float)):
        # Distinguish seconds from milliseconds
        if value > 1e12:
            value = value / 1000.0
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OSError, ValueError, OverflowError) as exc:
            raise SDKError(f"Cannot parse timestamp {value!r}") from exc

    if isinstance(value, str):
        value = value.strip()
        # Tolerant-parsing fallback ladder, tried in order. This is an ORDERED
        # LIST OF DISTINCT WIRE SHAPES, not duplicated literals: producers each
        # emit their own spelling for the same instant, and an entry may only
        # be dropped once that producer is proven never to send it. Collapsing
        # entries (or reordering them) would reject valid-but-unusual
        # responses. The first four are the ISO-8601 'T' variants; the
        # space-separated and date-only entries reuse the domain format
        # contracts so the wire shapes have exactly one spelling.
        for fmt in (
            "%Y-%m-%dT%H:%M:%S%z",  # ISO 8601, aware
            "%Y-%m-%dT%H:%M:%S.%f%z",  # ISO 8601, aware, microseconds
            "%Y-%m-%dT%H:%M:%S",  # ISO 8601, naive
            "%Y-%m-%dT%H:%M:%S.%f",  # ISO 8601, naive, microseconds
            DASHED_DATETIME,  # "%Y-%m-%d %H:%M:%S"  -- space-separated
            "%Y-%m-%d %H:%M:%S%z",  # space-separated, aware (no domain constant)
            DASHED_DATE,  # "%Y-%m-%d"  -- date only
            "%d-%m-%Y",  # day-first, European (no domain constant)
            "%d/%m/%Y",  # day-first, slashed (no domain constant)
        ):
            try:
                dt = datetime.strptime(value, fmt)  # noqa: DTZ007
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                return dt
            except ValueError:
                continue
        raise SDKError(f"Cannot parse timestamp string {value!r}")

    raise SDKError(f"Cannot parse timestamp of type {type(value).__name__}")


class Serializable:
    """Mixin giving any frozen dataclass ``to_dict()``/``from_dict()`` (D-10)."""

    __slots__ = ()

    def to_dict(self) -> dict[str, object]:
        return to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Any:
        return from_dict(cls, data)


def to_dict(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, BaseException):
        # Exceptions are not dataclasses but DO ride inside events
        # (``ErrorOccurred.error``). They serialize as a marker plus their
        # ``args``; ``_coerce`` rebuilds them on the way back.
        return {
            _TYPE_KEY: f"{type(value).__module__}.{type(value).__qualname__}",
            "args": [to_dict(arg) for arg in value.args],
        }
    if isinstance(value, tuple):
        return [to_dict(item) for item in value]
    if isinstance(value, list):
        return [to_dict(item) for item in value]
    if isinstance(value, dict):
        return {str(k): to_dict(v) for k, v in value.items()}
    if is_dataclass(value):
        out: dict[str, object] = {f.name: to_dict(getattr(value, f.name)) for f in fields(value)}
        out[_TYPE_KEY] = f"{type(value).__module__}.{type(value).__qualname__}"
        return out
    raise SDKError(f"cannot serialize {type(value).__name__}")


def _coerce(annotation: Any, value: Any) -> Any:
    if value is None:
        return None
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is tuple:
        if args and args[-1] is Ellipsis:
            item_type = args[0]
            return tuple(_coerce(item_type, v) for v in value)
        return tuple(_coerce(t, v) for t, v in zip(args, value, strict=False))
    if origin is list:
        (item_type,) = args if args else (Any,)
        return [_coerce(item_type, v) for v in value]
    if origin is dict:
        key_type, value_type = args if args else (Any, Any)
        return {_coerce(key_type, k): _coerce(value_type, v) for k, v in value.items()}
    if origin is not None:  # Union[...] / Optional[...]
        non_none = [a for a in args if a is not type(None)]
        for arg in non_none:
            try:
                return _coerce(arg, value)
            except (TypeError, ValueError):
                continue
        return value
    if annotation is Any or annotation is object:
        return _revive_untyped(value)
    if isinstance(annotation, type) and issubclass(annotation, BaseException):
        revived = _revive_exception(value)
        if revived is not None:
            return revived
        if isinstance(value, dict) and _TYPE_KEY in value:
            # The class is gone from this build: keep the field an Exception
            # (its declared contract) with the marker preserved in the text.
            try:
                return annotation(  # type: ignore[operator]
                    f"{value.get(_TYPE_KEY)}: {value.get('args')}"
                )
            except Exception:  # noqa: BLE001 — fall through to the raw value
                pass
        return value
    if annotation is Decimal:
        return Decimal(str(value))
    if annotation is datetime:
        # Route through the canonical timestamp entry point so from_dict()
        # accepts exactly the same wire shapes as every other parser.
        return parse_timestamp(value)
    if annotation is date:
        return date.fromisoformat(value)
    if annotation is UUID:
        return UUID(str(value))
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return annotation(value)
    if is_dataclass(annotation):
        return from_dict(annotation, value)  # type: ignore[arg-type]
    if annotation in (str, int, float, bool):
        return annotation(value)
    return value


def _resolve_type(marker: str) -> type | None:
    """Resolve a ``module.QualifiedName`` marker back to a class.

    Only ``tradex_domain.``-prefixed markers are accepted.
    """
    if not marker.startswith(_DOMAIN_PREFIX):
        return None
    try:
        module_name, _, qualname = marker.rpartition(".")
        obj: object = importlib.import_module(module_name)
        for part in qualname.split("."):
            obj = getattr(obj, part)
        return obj if isinstance(obj, type) else None
    except (AttributeError, ImportError, ValueError):
        return None


def _resolve_marker(marker: str) -> type | None:
    """Resolve a ``__type__`` marker for codec-internal revival.

    Wider than :func:`_resolve_type`: ``Any``-typed fields and exception-typed
    fields carry markers for classes outside ``tradex_domain`` (``BarFrame``
    lives in ``tradex_market_data``; ``ValueError`` is a builtin). Only
    ``tradex_`` workspace modules and ``builtins`` are accepted, and the
    caller still decides what may be instantiated (dataclass or exception).
    """
    module_name, _, qualname = marker.rpartition(".")
    if not (module_name.startswith("tradex_") or module_name == "builtins"):
        return None
    try:
        obj: object = importlib.import_module(module_name)
        for part in qualname.split("."):
            obj = getattr(obj, part)
        return obj if isinstance(obj, type) else None
    except (AttributeError, ImportError, ValueError):
        return None


def _marker_target(value: Any) -> type | None:
    """Return the class a marker dict names, or ``None`` for plain data."""
    if not isinstance(value, dict):
        return None
    marker = value.get(_TYPE_KEY)
    if not isinstance(marker, str):
        return None
    return _resolve_marker(marker)


def _build_exception(cls: type, data: dict[str, Any]) -> BaseException | None:
    try:
        return cls(*data.get("args", ()))  # type: ignore[operator]
    except Exception:  # noqa: BLE001 — a bad payload must not brick the read
        return None


def _revive_untyped(value: Any) -> Any:
    """Rebuild a marked value whose field gave no type to coerce against.

    ``to_dict`` marks every dataclass it meets, so an ``Any``/``object`` field
    round-trips as a marker dict. Resolving it here keeps ``from_dict``
    symmetric with ``to_dict``; anything that does not resolve to an
    instantiable dataclass or exception is returned untouched.
    """
    target = _marker_target(value)
    if target is None:
        return value
    if is_dataclass(target):
        return from_dict(target, value)
    if issubclass(target, BaseException):
        revived = _build_exception(target, value)
        if revived is not None:
            return revived
    return value


def _revive_exception(value: Any) -> BaseException | None:
    """Rebuild an exception for an exception-typed field, or ``None``.

    A marker that cannot be resolved or constructed degrades to ``None`` so
    the caller can keep the raw value — a diagnostic field must not brick a
    replay over a class this build no longer carries.
    """
    target = _marker_target(value)
    if target is None or not issubclass(target, BaseException):
        return None
    return _build_exception(target, value)


def from_dict(cls: type, data: dict[str, Any]) -> Any:
    """Rebuild a frozen dataclass from a dict produced by :func:`to_dict`.

    If the dict carries a ``__type__`` marker for a concrete subclass of ``cls``
    (e.g. ``Equity`` when ``cls`` is the abstract ``Instrument``), that subclass
    is instantiated instead of the base type.
    """
    if not is_dataclass(cls):
        raise SDKError(f"from_dict requires a dataclass, got {cls.__name__}")
    target: type = cls
    marker = data.get(_TYPE_KEY)
    if isinstance(marker, str):
        resolved = _resolve_type(marker)
        if resolved is not None and is_dataclass(resolved) and issubclass(resolved, cls):
            target = resolved
    kwargs: dict[str, Any] = {}
    for f in fields(target):
        if f.name not in data:
            continue
        kwargs[f.name] = _coerce(_hints(target).get(f.name, f.type), data[f.name])
    return target(**kwargs)


@functools.cache
def _hints(cls: type) -> dict[str, Any]:
    """Cached resolved type hints."""
    return get_type_hints(cls)


__all__ = ["Serializable", "from_dict", "parse_timestamp", "to_dict"]
