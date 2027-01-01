"""Lake query route tests (spec 0007 P1): core door mirrors the bridge contract."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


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
def _patch_service(monkeypatch):
    def _install(service: _FakeService) -> _FakeService:
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.make_query_service",
            lambda *args, **kwargs: (_FakeCatalog(), service),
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

        assert resp.status_code == 422
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "query_not_allowed"
        assert "DROP TABLE" in body["detail"]

    def test_empty_sql_is_sql_required(self, _patch_service):
        _patch_service(_FakeService())

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/query", json={"sql": "  ", "limit": 5}
        )

        assert resp.status_code == 422
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "sql_required"

    def test_breadth_and_screener_timeout_return_504_not_500(self, monkeypatch):
        from duck_analytics import QueryTimeoutError
        from tradex_interfaces.lake import store

        store.result_cache.clear()
        timeout_svc = _FakeService(error=QueryTimeoutError("query timed out after 30s"))
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.recent_parquet_files",
            lambda *args, **kwargs: (["/lake/symbol=TCS/year=2026/month=01/data.parquet"], 100),
        )
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.service_for_files",
            lambda files: (_FakeCatalog(), timeout_svc),
        )
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.make_query_service",
            lambda *args, **kwargs: (_FakeCatalog(), timeout_svc),
        )
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.latest_lake_date",
            lambda *args, **kwargs: ("2026-01-15", 100),
        )
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.gap_metadata",
            lambda *args, **kwargs: ("2026-01-15", False),
        )

        with TestClient(create_app(session=None)) as client:
            for path, payload in (
                ("/api/lake/breadth", {"dma": 50, "days": 10}),
                ("/api/lake/intraday-screener", {"limit": 10}),
                ("/api/lake/momentum", {"lookback_days": 63, "limit": 10}),
                ("/api/lake/query", {"sql": "SELECT 1", "limit": 5}),
            ):
                resp = client.post(path, json=payload)
                assert resp.status_code == 504, (path, resp.status_code, resp.text)
                body = resp.json()
                assert body["ok"] is False
                assert body["error"] == "query_timeout"
                assert "timed out" in body["detail"]

        # Cache must not be poisoned by timeout errors.
        store.result_cache.clear()

    def test_lake_pool_lazily_recreates_after_shutdown(self):
        import asyncio
        import threading

        from tradex_interfaces.lake import store

        first_thread = asyncio.run(store.run_in_lake_pool(lambda: threading.current_thread().name))
        assert first_thread.startswith("lake-query")
        store.shutdown_lake_pool()
        second_thread = asyncio.run(store.run_in_lake_pool(lambda: threading.current_thread().name))
        assert second_thread.startswith("lake-query")
        store.shutdown_lake_pool()
