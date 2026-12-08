"""Route-vs-bridge parity for the lake query door (spec 0007 P1 slice 1).

The bridge is invoked in-process by importing ``scripts/duckdb_bridge.py``
and calling ``cmd_query_sql`` directly, with both sides patched to the same
fake ``QueryService`` fixture. Spawning the script as a subprocess from
pytest would couple this suite to repo layout and interpreter paths for no
extra signal: the parity risk is payload shape and limit/guardrail mapping,
both of which live in ``cmd_query_sql`` and ``lake_query._run_query``.
Equality is asserted modulo fields that are transport-specific by design
(none today; both sides return the identical dict shape).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import lake_query as lake_route  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "duckdb_bridge", REPO_ROOT / "scripts" / "duckdb_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("duckdb_bridge", module)
    spec.loader.exec_module(module)
    return module


class _FakeCatalog:
    def close(self) -> None:
        pass


class _FakeService:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[tuple[str, int]] = []

    def execute(self, sql: str, limit: int = 100):
        self.calls.append((sql, limit))
        if self._error is not None:
            raise self._error
        return self._result


@pytest.fixture()
def _patch_both(monkeypatch):
    bridge = _load_bridge()

    def _install(service: _FakeService) -> _FakeService:
        monkeypatch.setattr(
            lake_route, "_make_query_service", lambda: (_FakeCatalog(), service)
        )
        monkeypatch.setattr(
            bridge, "_make_query_service", lambda: (_FakeCatalog(), service)
        )
        return service

    return _install, bridge


def _success_result() -> SimpleNamespace:
    return SimpleNamespace(
        columns=["n"],
        rows=[(i,) for i in range(600)],
        row_count=500,
        truncated=True,
        point_in_time_safe=True,
    )


class TestLakeQueryParity:
    def test_success_with_limit_truncation_matches_bridge(self, _patch_both):
        install, bridge = _patch_both
        svc = install(_FakeService(result=_success_result()))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query",
            json={"sql": "SELECT range AS n FROM range(600)", "limit": 9999},
        )
        route_body = resp.json()
        bridge_body = bridge.cmd_query_sql(
            {"sql": "SELECT range AS n FROM range(600)", "limit": 9999}
        )

        assert resp.status_code == 200
        assert route_body == bridge_body
        assert route_body["truncated"] is True
        assert route_body["row_count"] == 500
        # Both transports clamp limit to 500 before hitting the service.
        assert svc.calls == [
            ("SELECT range AS n FROM range(600)", 500),
            ("SELECT range AS n FROM range(600)", 500),
        ]

    def test_guardrail_refusal_matches_bridge(self, _patch_both):
        from duck_analytics.query import QueryNotAllowedError

        install, bridge = _patch_both
        install(_FakeService(error=QueryNotAllowedError("DROP TABLE is not allowed")))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query",
            json={"sql": "DROP TABLE ohlcv", "limit": 5},
        )
        route_body = resp.json()
        bridge_body = bridge.cmd_query_sql({"sql": "DROP TABLE ohlcv", "limit": 5})

        assert resp.status_code == 200
        assert route_body == bridge_body
        assert route_body["ok"] is False
        assert route_body["error"] == "query_not_allowed"

    def test_empty_sql_matches_bridge(self, _patch_both):
        install, bridge = _patch_both
        install(_FakeService())

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "   ", "limit": 5}
        )
        route_body = resp.json()
        bridge_body = bridge.cmd_query_sql({"sql": "   ", "limit": 5})

        assert resp.status_code == 200
        assert route_body == bridge_body
        assert route_body["error"] == "sql_required"
