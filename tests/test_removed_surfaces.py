"""Deleted packages must stay deleted.

Every path here was removed because it had no production caller. The guard
fails if one comes back, and it is the single place to add the next deletion.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def test_removed_trees_stay_removed() -> None:
    removed = [
        "research",
        "trading/tests/research",
        "market_data/tests/test_pit_universe_artifacts.py",
        # Wave 4c: Node backend + gateway shell deleted; the compat surface
        # is re-homed in interfaces (slimmed to health/brokers/news).
        "vibe-trading/backend",
        "vibe-trading/server.ts",
        "gateway",
    ]
    assert [path for path in removed if (_ROOT / path).exists()] == []


def test_pyproject_names_no_removed_member() -> None:
    for pyproject in ("pyproject.toml", "trading/pyproject.toml"):
        text = (_ROOT / pyproject).read_text(encoding="utf-8")
        for needle in ("research/tests", "research/src", "tradex-research", "tradex_research"):
            assert needle not in text, f"{pyproject} still names {needle}"


def test_pyproject_names_no_gateway_member() -> None:
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for needle in ("gateway/tests", "gateway/src", "tradex-gateway", "tradex_gateway"):
        assert needle not in text, f"pyproject.toml still names {needle}"


def test_no_route_outside_the_api_namespace() -> None:
    """One API surface: everything is under ``/api/``. The only exceptions are
    the two process probes and the metrics scrape. ``/v1/*``, ``/ws/stream``
    and the bare paths (``/orders``, ``/positions``, ...) are gone."""
    from tradex_interfaces.fastapi_app import create_app

    app = create_app(session=None)
    outside = sorted(p for p in app.openapi()["paths"] if not p.startswith("/api/"))
    assert outside == ["/health/live", "/health/ready", "/metrics"]
    sockets = {r.path for r in app.router.routes if type(r).__name__ == "APIWebSocketRoute"}
    assert sockets == {"/api/stream"}
