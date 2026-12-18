"""Export the committed OpenAPI schema snapshot (W4A T2).

Run as ``python -m tradex_interfaces.export_schema``: writes
``interfaces/contracts/schema.json`` from the FastAPI app's OpenAPI
document. ``test_schema_snapshot_matches`` regenerates and compares bytes,
so a model change without a regenerated snapshot fails the suite.

Placement note: the brief's ``contracts/schema.json`` root was OPEN; the
repo-root ``contracts/`` directory is outside every manifest directory, so
the snapshot lives under ``interfaces/`` (a W4A-owned directory) to keep
``check_ownership.py`` green without an INT ``NEW_DIRS`` grant.

W4A-owned routers that INT registers at the 4a merge (desk, options,
research, market overview, artifacts — created by W4A, registered by INT)
are included here ahead of that registration so the snapshot covers them
from the day they land; INT's include lines in ``fastapi_app`` (listed in
the W4A hand-off) make the runtime app match this document.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: ``interfaces/src/tradex_interfaces/export_schema.py`` -> ``interfaces/contracts/``.
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "schema.json"


def _extra_routers() -> list[Any]:
    """W4A routers not yet registered in ``fastapi_app`` (INT registers).

    Modules land task by task (T5 research, T7 desk/options, T8 overview/
    artifacts); a module that does not exist yet is simply not included, so
    this export works from the first commit and grows with the branch.
    """
    import importlib.util

    routers: list[Any] = []
    for name in ("desk", "options", "research", "market_overview", "artifacts"):
        module_name = f"tradex_interfaces.routes.{name}"
        if importlib.util.find_spec(module_name) is None:
            continue
        module = importlib.import_module(module_name)
        routers.append(module.router)
    return routers


def build_schema() -> dict[str, Any]:
    """The OpenAPI document: the INT-registered app plus W4A's pending routers.

    ``create_app`` now registers all five W4A routers itself, so re-including
    them here would duplicate every operation (FastAPI warns ``Duplicate
    Operation ID`` and the snapshot carries each route twice). Skip any extra
    router whose endpoints are already on the app; include only genuinely
    pending ones, which is what ``_extra_routers`` exists for.
    """
    from tradex_interfaces.fastapi_app import create_app

    app = create_app()
    # Key by (path, method) from the app's own OpenAPI document, not by
    # endpoint identity: factory-built routers (desk/research/
    # market_overview) mint fresh endpoint closures per call, and
    # ``app.routes`` may hold lazy ``_IncludedRouter`` wrappers without
    # ``path``. The document is the same surface ``include_router`` adds to.
    registered = {
        (path, method.upper())
        for path, item in app.openapi().get("paths", {}).items()
        for method in item
    }

    def _already_registered(router: Any) -> bool:
        return all(
            (route.path, method) in registered
            for route in router.routes
            for method in (getattr(route, "methods", None) or ())
        )

    for router in _extra_routers():
        if _already_registered(router):
            continue
        app.include_router(router)
    schema: dict[str, Any] = app.openapi()
    assert isinstance(schema, dict)
    return schema


def render_schema() -> str:
    """Deterministic rendering: sorted keys, trailing newline."""
    return json.dumps(build_schema(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_text(render_schema(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
