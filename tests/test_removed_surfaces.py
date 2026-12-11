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


#: ``/v1/*`` paths the slimmed compat router (wave 4c) no longer serves.
#: The kept surface is exactly ``/v1/health``, ``/v1/brokers`` and
#: ``/v1/news``; everything else moved to core routes or is gone. The old
#: standalone compat app's own ``/metrics`` is gone with it (core
#: ``/metrics`` remains and is not a compat path).
_DELETED_V1_PREFIXES = (
    "/v1/quote",
    "/v1/quotes",
    "/v1/history",
    "/v1/depth",
    "/v1/option-chain",
    "/v1/futures",
    "/v1/expired",
    "/v1/portfolio",
    "/v1/fundamentals",
    "/v1/instruments",
    "/v1/metrics",
    "/v1/stream",
)


def test_slimmed_v1_surface_stays_slimmed() -> None:
    from tradex_interfaces.fastapi_app import create_app

    app = create_app(session=None)
    paths = set(app.openapi()["paths"])
    assert {"/v1/health", "/v1/brokers", "/v1/news"} <= paths
    offenders = sorted(
        path for path in paths if path.startswith(_DELETED_V1_PREFIXES)
    )
    assert offenders == [], f"deleted /v1 surface re-registered: {offenders}"
