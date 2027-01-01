"""Core route vs captured-golden parity for the lake query door (spec 0007 P1 slice 1).

Payloads were captured from the bridge ``cmd_query_sql`` against the same
fake ``QueryService`` fixture (``golden/query.json``) before the bridge was
deleted. The parity risk is payload shape and limit/guardrail mapping,
both of which live in ``lake_query._run_query``. Equality is exact dict
equality with no transport-specific fields.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_golden() -> dict:
    path = Path(__file__).resolve().parent / "golden" / "query.json"
    return json.loads(path.read_text(encoding="utf-8"))


class _FakeCatalog:
    def close(self) -> None:
        pass


class _FakeService:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[tuple[str, int]] = []

    def execute(
        self,
        sql: str,
        limit: int = 100,
        *,
        require_complete: bool = False,
        include_fingerprint: bool = True,
    ):
        self.calls.append((sql, limit))
        if self._error is not None:
            raise self._error
        return self._result


@pytest.fixture()
def _install(monkeypatch):
    def _do(service: _FakeService) -> _FakeService:
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.make_query_service",
            lambda *args, **kwargs: (_FakeCatalog(), service),
        )
        return service

    return _do


def _success_result() -> SimpleNamespace:
    return SimpleNamespace(
        columns=["n"],
        rows=[(i,) for i in range(600)],
        row_count=500,
        truncated=True,
        point_in_time_safe=True,
    )


class TestLakeQueryParity:
    def test_success_with_limit_truncation_matches_golden(self, _install):
        svc = _install(_FakeService(result=_success_result()))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query",
            json={"sql": "SELECT range AS n FROM range(600)", "limit": 9999},
        )
        route_body = resp.json()

        assert resp.status_code == 200
        assert route_body == _load_golden()["success"]
        assert route_body["truncated"] is True
        assert route_body["row_count"] == 500
        # The route clamps limit to 500 before hitting the service.
        assert svc.calls == [("SELECT range AS n FROM range(600)", 500)]

    def test_guardrail_refusal_matches_golden(self, _install):
        from duck_analytics.query import QueryNotAllowedError

        _install(_FakeService(error=QueryNotAllowedError("DROP TABLE is not allowed")))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query",
            json={"sql": "DROP TABLE ohlcv", "limit": 5},
        )
        route_body = resp.json()

        assert resp.status_code == 422
        assert route_body == _load_golden()["refusal"]
        assert route_body["ok"] is False
        assert route_body["error"] == "query_not_allowed"

    def test_empty_sql_matches_golden(self, _install):
        _install(_FakeService())

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "   ", "limit": 5}
        )
        route_body = resp.json()

        assert resp.status_code == 422
        assert route_body == _load_golden()["empty"]
        assert route_body["error"] == "sql_required"
