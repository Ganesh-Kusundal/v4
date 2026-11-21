"""Single CorrelationId minting path and normalization helpers."""

from __future__ import annotations

import hashlib
from typing import Any

from tradex_domain.value_objects import CorrelationId


def mint_correlation_id(prefix: str, n: int) -> str:
    digest = hashlib.sha256(f"{prefix}:{n}".encode()).hexdigest()[:16]
    return f"{prefix}-{digest}"


def ensure_correlation_id(value: Any) -> CorrelationId | None:
    """Coerce a correlation id into a ``CorrelationId`` or ``None``."""
    if value is None:
        return None
    if isinstance(value, CorrelationId):
        return value
    text = str(value).strip()
    if not text:
        return None
    return CorrelationId(text)


def correlation_id_value(value: Any) -> str | None:
    """Return a string correlation id value, or ``None``."""
    cid = ensure_correlation_id(value)
    return None if cid is None else str(cid.value)
