"""Core route vs captured-golden parity for the lake gap-sync door (spec 0007 P1 slice 6).

Payloads were captured from the bridge ``cmd_gap_sync`` against the same
fake broker/service fixture (``golden/gap_sync.json``, window dates
normalized to ``<DATE>``) before the bridge was deleted, so the assertion
is exact payload parity for the report shapes the BFF consumes. The core
also exposes an async job wrapper (``POST /api/lake/gap-sync`` start plus
``GET /api/lake/gap-sync/status``) because a full converge can run for
minutes; job tests pin single-flight, synchronous dry-run, and the
clamps the bridge applies.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_domain.instruments import Equity  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import lake_query as lake_route  # noqa: E402
from tradex_market_data.sync_service import SyncLocked  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_golden() -> dict:
    path = Path(__file__).resolve().parent / "golden" / "gap_sync.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _without_window(body: dict) -> dict:
    return {k: v for k, v in body.items() if k not in ("window_start", "window_end")}


class _FakeBroker:
    def __init__(self) -> None:
        self.connected = False

    def connect(self) -> None:
        self.connected = True


class _FakeSyncService:
    def __init__(self) -> None:
        self.scan_result = SimpleNamespace(
            gaps=[
                (Equity.of("NSE", "AAA"), []),
                (Equity.of("NSE", "BBB"), []),
            ]
        )
        self.report = SimpleNamespace(
            requested=10,
            fetched=9,
            written=9,
            converged=True,
            skipped=["CCC"],
            failed={"DDD": "boom"},
            elapsed_s=12.345,
        )
        self.error: Exception | None = None
        self.scan_calls: list[tuple] = []
        self.converge_calls: list[tuple] = []
        self.configs: list = []
        self.gate: threading.Event | None = None

    def scan(self, instruments, start, end, *, holidays=None):
        self.scan_calls.append((list(instruments), start, end, holidays))
        if self.error is not None:
            raise self.error
        return self.scan_result

    def converge(self, instruments, start, end, *, holidays=None):
        self.converge_calls.append((list(instruments), start, end, holidays))
        if self.gate is not None:
            self.gate.wait(timeout=10)
        if self.error is not None:
            raise self.error
        return self.report


@pytest.fixture()
def _patch_both(tmp_path, monkeypatch):
    broker = _FakeBroker()
    svc = _FakeSyncService()
    store_dir = tmp_path / "data"
    (store_dir / "ohlcv" / "symbol=AAA").mkdir(parents=True)
    (store_dir / "ohlcv" / "symbol=BBB").mkdir(parents=True)
    (store_dir / "ohlcv" / "symbol=CCC").mkdir(parents=True)
    # The route takes the lake's sync lock: keep it off the real lake.
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(store_dir))

    class _FakeStorage:
        def __init__(self, base_path):
            self.base_path = Path(base_path)

    def _make_service(_broker, _store, config):
        svc.configs.append(config)
        return svc

    def _discover(symbols_filter):
        names = ["AAA", "BBB", "CCC"]
        if symbols_filter:
            wanted = {s.strip().upper() for s in symbols_filter if s.strip()}
            names = [n for n in names if n in wanted]
        return [Equity.of("NSE", n) for n in names]

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.budget_seconds = kwargs.get("budget_seconds")

    def _install(brokers: dict, available: bool = True) -> None:
        # The core route resolves its imports lazily inside _run_gap_sync,
        # so patch the source modules (and the route module for helpers).
        monkeypatch.setattr("tradex_config.env.load_env_file", lambda *a, **k: ())
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.discover_existing_instruments", _discover
        )
        monkeypatch.setattr(lake_route, "ParquetStorage", _FakeStorage, raising=False)
        monkeypatch.setattr(lake_route, "SyncService", _make_service, raising=False)
        monkeypatch.setattr(lake_route, "SyncConfig", _FakeConfig, raising=False)

        def _build(candidate):
            if candidate in brokers:
                return brokers[candidate]
            raise RuntimeError(f"no creds for {candidate}")

        from tradex_runtime import live as runtime_live

        monkeypatch.setattr(runtime_live, "build_broker_from_env", _build, raising=False)

        def _resolve(b, instruments):
            kept = [i for i in instruments if i.symbol != "CCC"]
            return SimpleNamespace(
                ok=kept,
                quarantine=["CCC"],
                renamed=[("OLD", "BBB")],
            )

        monkeypatch.setattr(
            "tradex_market_data.symbol_resolve.resolve_universe_symbols",
            _resolve,
            raising=False,
        )
        # The core route imports PaperBroker lazily from tradex_brokers,
        # so patching the package attribute covers the dry-run path.
        monkeypatch.setattr("tradex_brokers.PaperBroker", _FakeBroker, raising=False)
        # The core route imports the sync classes inside the function, so
        # patch the source modules for it.
        monkeypatch.setattr(
            "tradex_market_data.parquet_storage.ParquetStorage",
            _FakeStorage,
            raising=False,
        )
        monkeypatch.setattr(
            "tradex_market_data.sync_service.SyncService", _make_service, raising=False
        )
        monkeypatch.setattr(
            "tradex_market_data.sync_service.SyncConfig", _FakeConfig, raising=False
        )
        lake_route._reset_gap_sync_job_for_tests()
        return _discover

    return _install, broker, svc


def _client() -> TestClient:
    return TestClient(create_app(session=None))


class TestGapSyncParity:
    def test_dry_run_matches_golden(self, _patch_both):
        install, broker, svc = _patch_both
        install({})
        golden = _load_golden()["dry_run"]

        resp = _client().post("/api/lake/gap-sync", json={"dry_run": True})
        route_body = resp.json()

        assert resp.status_code == 200
        for key in (
            "ok",
            "dry_run",
            "existing_symbols_checked",
            "gapped_symbols_count",
            "gapped_symbols_sample",
        ):
            assert route_body[key] == golden[key], key
        assert route_body["ok"] is True
        assert route_body["gapped_symbols_count"] == 2
        assert route_body["gapped_symbols_sample"] == ["AAA", "BBB"]
        assert route_body["existing_symbols_checked"] == 3

    def test_no_matching_symbols_matches_golden(self, _patch_both):
        install, broker, svc = _patch_both
        install({})

        resp = _client().post("/api/lake/gap-sync", json={"symbols": ["ZZZ"], "dry_run": True})
        assert resp.status_code == 404
        assert resp.json() == _load_golden()["no_symbols"]
        assert resp.json()["error"] == "no_matching_existing_symbols"

    def test_broker_unavailable_matches_golden(self, _patch_both):
        install, broker, svc = _patch_both
        install({})
        golden = _load_golden()["broker_unavailable"]

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()

        assert resp.status_code == 503
        assert route_body["error"] == golden["error"] == "broker_unavailable"
        assert route_body["detail"] == golden["detail"]
        assert "dhan:" in route_body["detail"]
        assert "upstox:" in route_body["detail"]

    def test_converge_report_matches_golden(self, _patch_both):
        install, broker, svc = _patch_both
        install({"dhan": broker})

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()

        assert route_body == _load_golden()["converge"]
        assert route_body["ok"] is True
        assert route_body["broker"] == "dhan"
        assert route_body["existing_symbols_checked"] == 3
        assert route_body["resolved_symbols"] == 2
        assert route_body["quarantined_count"] == 1
        assert route_body["renamed_count"] == 1
        assert route_body["requested"] == 10
        assert route_body["written"] == 9
        assert route_body["converged"] is True
        assert route_body["skipped_count"] == 1
        assert route_body["failed_count"] == 1

    def test_sync_locked_matches_golden(self, _patch_both):
        install, broker, svc = _patch_both
        install({"dhan": broker})
        svc.error = SyncLocked("another sync holds the lock")

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()

        assert route_body == _load_golden()["sync_locked"]
        assert route_body["error"] == "sync_locked"


class TestGapSyncJob:
    def test_async_start_status_and_single_flight(self, _patch_both):
        install, broker, svc = _patch_both
        install({"dhan": broker})
        svc.gate = threading.Event()

        client = _client()
        started = client.post("/api/lake/gap-sync", json={"wait": False}).json()
        assert started["started"] is True
        assert started["already_running"] is False
        assert started["gap_sync_status"]["status"] == "running"

        again = client.post("/api/lake/gap-sync", json={"wait": False}).json()
        assert again["started"] is False
        assert again["already_running"] is True
        assert len(svc.converge_calls) == 1

        status = client.get("/api/lake/gap-sync/status").json()
        assert status["gap_sync_status"]["status"] == "running"

        svc.gate.set()
        deadline = time.time() + 5
        final = None
        while time.time() < deadline:
            final = client.get("/api/lake/gap-sync/status").json()
            if final["gap_sync_status"]["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        assert final["gap_sync_status"]["status"] == "completed"
        assert final["gap_sync_status"]["last_report"]["converged"] is True
        assert final["gap_sync_status"]["last_error"] is None

    def test_sync_true_waits_for_report(self, _patch_both):
        install, broker, svc = _patch_both
        install({"dhan": broker})

        client = _client()
        body = client.post("/api/lake/gap-sync", json={"wait": True}).json()
        assert body["ok"] is True
        assert body["written"] == 9
        status = client.get("/api/lake/gap-sync/status").json()
        assert status["gap_sync_status"]["status"] == "completed"
        assert status["gap_sync_status"]["last_report"]["written"] == 9

    def test_clamps_match_bridge(self, _patch_both):
        install, broker, svc = _patch_both
        install({"dhan": broker})

        resp = _client().post(
            "/api/lake/gap-sync",
            json={"wait": True, "lookback_days": 9999, "budget_seconds": 1},
        )
        assert resp.json()["ok"] is True
        _instruments, start, end, _holidays = svc.converge_calls[0]
        assert (end - start).days == 90
        assert svc.configs[-1].budget_seconds == 10
