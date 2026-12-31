"""Single source of truth for the allowed browser origin.

Read by the CORS middleware and the WebSocket origin check (``create_app``
in :mod:`tradex_interfaces.fastapi_app`); the app has no login, so this origin
is the only browser gate.

Precedence (highest first):

  1. ``state.ui_origin`` — set on ``app.state`` in :func:`create_app`, and
     overridable programmatically by a caller (tests, embedders, a future
     per-tenant config). This is the CSRF guard's historical behaviour,
     preserved exactly.
  2. ``TRADEX_UI_ORIGIN`` — the process environment, read at resolve time.
  3. :data:`DEFAULT_UI_ORIGIN` — the Vite dev-server origin.

Non-strings (including ``None``) and the empty string are treated as "not
configured" at every level, matching the ``getattr(...) or
os.environ.get(...) or DEFAULT`` chain the CSRF guard has always used.
Resolving per request is therefore never more permissive than the pre-existing
CSRF check: for any state/environment pair, :func:`resolve_ui_origin` returns
the same value that inline chain did.

``"*"`` is additionally refused (a warning is logged, and resolution falls
through to the next level). Starlette reads ``allow_origins=["*"]`` as "allow
every origin", so a wildcard reaching CORS would silently disable the origin
lock this module exists to enforce. Refusing it makes the policy strictly
tighter than before for that input, never looser, and keeps both consumers on
one concrete origin.

``app.state.ui_origin`` is deliberately NOT read at ``add_middleware`` time.
Starlette captures the allow-list when it builds the middleware stack (on the
first request) and ``add_middleware`` is not thread-safe once the app is
serving, so resolving any earlier would either miss a caller override or race.
The CORS path resolves inside the middleware constructor instead; see
``tradex_interfaces.fastapi_app._StateResolvedCORSMiddleware``.
"""
from __future__ import annotations

import logging
import os
from typing import Final

log = logging.getLogger(__name__)

#: Starlette's ``allow_origins`` treats a bare ``"*"`` as "allow every origin".
#: Accepted here only so it can be rejected — see :func:`_configured`.
_WILDCARD = "*"

#: Attribute on ``app.state`` holding the resolved origin.
UI_ORIGIN_STATE_ATTR: Final[str] = "ui_origin"

#: Environment variable consulted when ``app.state.ui_origin`` is unset.
UI_ORIGIN_ENV_VAR: Final[str] = "TRADEX_UI_ORIGIN"

#: Vite dev server default. Kept verbatim from the pre-unification policy.
DEFAULT_UI_ORIGIN: Final[str] = "http://localhost:5173"


def _configured(value: object, source: str) -> str | None:
    """Return *value* as a concrete origin string, or None if unusable.

    ``None``/non-str/empty fall through to the next precedence level. ``"*"``
    is rejected on purpose: handed to ``CORSMiddleware`` it would allow every
    origin, which is the fail-open direction.
    """
    if not isinstance(value, str) or not value:
        return None
    if value == _WILDCARD:
        log.warning(
            "ui_origin.wildcard_rejected source=%s; falling back to the next "
            "configured origin instead of allowing every origin",
            source,
        )
        return None
    return value


def resolve_ui_origin(state: object = None) -> str:
    """Single source of truth for the allowed browser origin.

    Precedence: ``state.ui_origin`` -> ``TRADEX_UI_ORIGIN`` -> default.

    Args:
        state: an ``app.state`` object (or anything exposing a ``ui_origin``
            attribute). ``None`` is accepted so callers without a state
            container can still fall back to the environment.

    Returns:
        The origin string, never empty. Never ``"*"``.
    """
    configured = _configured(
        getattr(state, UI_ORIGIN_STATE_ATTR, None), "app.state"
    )
    if configured is not None:
        return configured
    configured = _configured(os.environ.get(UI_ORIGIN_ENV_VAR), UI_ORIGIN_ENV_VAR)
    if configured is not None:
        return configured
    return DEFAULT_UI_ORIGIN


_LOOPBACK_TWIN = {"127.0.0.1": "localhost", "localhost": "127.0.0.1"}


#: Comma-separated extra page origins allowed beside the UI origin (a second
#: front end on another port). Each entry is a full origin; ``"*"`` is refused.
UI_EXTRA_ORIGINS_ENV_VAR: Final[str] = "TRADEX_UI_EXTRA_ORIGINS"


def _with_twin(origin: str) -> list[str]:
    from urllib.parse import urlsplit

    parts = urlsplit(origin)
    twin = _LOOPBACK_TWIN.get(parts.hostname or "")
    if twin is None:
        return [origin]
    port = f":{parts.port}" if parts.port else ""
    return [origin, f"{parts.scheme}://{twin}{port}"]


def allowed_ui_origins(state: object = None) -> list[str]:
    """The UI origin under both loopback names, then any extra named origins.

    ``http://localhost:3090`` and ``http://127.0.0.1:3090`` are the same dev
    server, but a browser sends whichever name was typed, and allowing only
    one left the other with a refused socket and no explanation. A
    non-loopback origin has no twin and stays the single allowed value.

    ``TRADEX_UI_EXTRA_ORIGINS`` adds further origins, comma-separated. Every
    entry is an exact origin: there is no wildcard and no pattern.
    """
    allowed = _with_twin(resolve_ui_origin(state))
    for raw in os.environ.get(UI_EXTRA_ORIGINS_ENV_VAR, "").split(","):
        extra = _configured(raw.strip().rstrip("/"), UI_EXTRA_ORIGINS_ENV_VAR)
        if extra is None:
            continue
        allowed += [o for o in _with_twin(extra) if o not in allowed]
    return allowed


__all__ = [
    "allowed_ui_origins",
    "DEFAULT_UI_ORIGIN",
    "UI_EXTRA_ORIGINS_ENV_VAR",
    "UI_ORIGIN_ENV_VAR",
    "UI_ORIGIN_STATE_ATTR",
    "resolve_ui_origin",
]
