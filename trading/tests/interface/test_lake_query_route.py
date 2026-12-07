"""Lake query route tests (spec 0007 P1): core door mirrors the bridge contract."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import lake_query as lake_route  # noqa: E402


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
def _patch_service(monkeypatch):
    def _install(service: _FakeService) -> _FakeService:
        monkeypatch.setattr(
            lake_route,
            "_make_query_service",
            lambda: (_FakeCatalog(), service),
        )
        return service

    return _install


class TestLakeQueryRoute:
    def test_query_returns_bridge_shaped_success(self, _patch_service):
        from duck_analytics.query import QueryNotAllowedError  # noqa: F401  (importable in venv)

        svc = _patch_service(
            _FakeService(
                result=SimpleNamespace(
                    columns=["x"],
                    rows=[(1,)],
                    row_count=1,
                    truncated=False,
                    point_in_time_safe=True,
                )
            )
        )
        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "SELECT 1 AS x", "limit": 5}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["columns"] == ["x"]
        assert body["rows"] == [[1]]
        assert body["row_count"] == 1
        assert body["truncated"] is False
        assert body["point_in_time_safe"] is True
        assert svc.calls == [("SELECT 1 AS x", 5)]

    def test_guardrail_refusal_maps_to_query_not_allowed(self, _patch_service):
        from duck_analytics.query import QueryNotAllowedError

        _patch_service(_FakeService(error=QueryNotAllowedError("DROP TABLE is not allowed")))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "DROP TABLE ohlcv", "limit": 5}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "query_not_allowed"
        assert "DROP TABLE" in body["detail"]

    def test_empty_sql_is_sql_required(self, _patch_service):
        _patch_service(_FakeService())

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "  ", "limit": 5}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "sql_required"
