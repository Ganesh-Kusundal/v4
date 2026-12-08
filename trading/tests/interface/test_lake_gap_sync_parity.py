"""Route-vs-bridge parity for the lake gap-sync door (spec 0007 P1 slice 6).

The bridge ``cmd_gap_sync`` is invoked in-process exactly like the other
lake parity suites. Both sides are patched to the same fake broker, sync
service, universe loader, storage, and env loader, so the assertion is
payload parity for the report shapes the BFF consumes. The core also
exposes an async job wrapper (``POST /api/lake/gap-sync`` start plus
``GET /api/lake/gap-sync/status``) because a full converge can run for
minutes; job tests pin single-flight, synchronous dry-run, and the
clamps the bridge applies.
"""

from __future__ import annotations

import importlib.util
import sys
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


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "duckdb_bridge", REPO_ROOT / "scripts" / "duckdb_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("duckdb_bridge", module)
    spec.loader.exec_module(module)
    return module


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
    bridge = _load_bridge()
    broker = _FakeBroker()
    svc = _FakeSyncService()
    store_dir = tmp_path / "data"
    (store_dir / "ohlcv" / "symbol=AAA").mkdir(parents=True)
    (store_dir / "ohlcv" / "symbol=BBB").mkdir(parents=True)
    (store_dir / "ohlcv" / "symbol=CCC").mkdir(parents=True)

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
        # Patch the bridge module attributes AND the source modules it
        # imported at load time (the bridge binds the real classes at
        # import, so module attributes on the bridge are the only handle
        # that matters for cmd_gap_sync, while the core route resolves
        # its imports lazily inside _run_gap_sync).
        for mod in (bridge, lake_route):
            monkeypatch.setattr(mod, "_load_env_local", lambda: None, raising=False)
            monkeypatch.setattr(
                mod, "_discover_existing_instruments", _discover, raising=False
            )
            monkeypatch.setattr(
                mod, "ParquetStorage", _FakeStorage, raising=False
            )
            monkeypatch.setattr(
                mod, "SyncService", _make_service, raising=False
            )
            monkeypatch.setattr(mod, "SyncConfig", _FakeConfig, raising=False)

        def _build(candidate):
            if candidate in brokers:
                return brokers[candidate]
            raise RuntimeError(f"no creds for {candidate}")

        from tradex_runtime import live as runtime_live

        monkeypatch.setattr(
            runtime_live, "build_broker_from_env", _build, raising=False
        )
        monkeypatch.setattr(
            bridge.__dict__.get("build_broker_from_env", runtime_live),
            "build_broker_from_env",
            _build,
            raising=False,
        )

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
        # The bridge resolves PaperBroker through a lazy import from
        # tradex_brokers, so patching the package attribute covers it;
        # the core route imports it lazily too.
        monkeypatch.setattr("tradex_brokers.PaperBroker", _FakeBroker, raising=False)
        # cmd_gap_sync in the bridge calls SyncService/ParquetStorage
        # imported at module load; those names live on the bridge module
        # itself, covered above. The core route imports inside the
        # function, so patch the source modules for it.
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

    return _install, bridge, broker, svc


def _client() -> TestClient:
    return TestClient(create_app(session=None))


class TestGapSyncParity:
    def test_dry_run_matches_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({})

        resp = _client().post("/api/lake/gap-sync", json={"dry_run": True})
        route_body = resp.json()
        bridge_body = bridge.cmd_gap_sync({"dry_run": True})

        assert resp.status_code == 200
        for key in (
            "ok",
            "dry_run",
            "existing_symbols_checked",
            "gapped_symbols_count",
            "gapped_symbols_sample",
        ):
            assert route_body[key] == bridge_body[key], key
        assert route_body["ok"] is True
        assert route_body["gapped_symbols_count"] == 2
        assert route_body["gapped_symbols_sample"] == ["AAA", "BBB"]
        assert route_body["existing_symbols_checked"] == 3

    def test_no_matching_symbols_matches_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({})

        resp = _client().post(
            "/api/lake/gap-sync", json={"symbols": ["ZZZ"], "dry_run": True}
        )
        assert resp.json() == bridge.cmd_gap_sync(
            {"symbols": ["ZZZ"], "dry_run": True}
        )
        assert resp.json()["error"] == "no_matching_existing_symbols"

    def test_broker_unavailable_matches_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({})

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()
        bridge_body = bridge.cmd_gap_sync({})

        assert resp.status_code == 200
        assert route_body["error"] == bridge_body["error"] == "broker_unavailable"
        assert route_body["detail"] == bridge_body["detail"]
        assert "dhan:" in route_body["detail"]
        assert "upstox:" in route_body["detail"]

    def test_converge_report_matches_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({"dhan": broker})

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()
        bridge_body = bridge.cmd_gap_sync({})

        assert route_body == bridge_body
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

    def test_sync_locked_matches_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({"dhan": broker})
        svc.error = SyncLocked("another sync holds the lock")

        resp = _client().post("/api/lake/gap-sync", json={})
        route_body = resp.json()
        bridge_body = bridge.cmd_gap_sync({})

        assert route_body == bridge_body
        assert route_body["error"] == "sync_locked"


class TestGapSyncJob:
    def test_async_start_status_and_single_flight(self, _patch_both):
        install, bridge, broker, svc = _patch_both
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
        install, bridge, broker, svc = _patch_both
        install({"dhan": broker})

        client = _client()
        body = client.post("/api/lake/gap-sync", json={"wait": True}).json()
        assert body["ok"] is True
        assert body["written"] == 9
        status = client.get("/api/lake/gap-sync/status").json()
        assert status["gap_sync_status"]["status"] == "completed"
        assert status["gap_sync_status"]["last_report"]["written"] == 9

    def test_clamps_match_bridge(self, _patch_both):
        install, bridge, broker, svc = _patch_both
        install({"dhan": broker})

        resp = _client().post(
            "/api/lake/gap-sync",
            json={"wait": True, "lookback_days": 9999, "budget_seconds": 1},
        )
        assert resp.json()["ok"] is True
        _instruments, start, end, _holidays = svc.converge_calls[0]
        assert (end - start).days == 90
        assert svc.configs[-1].budget_seconds == 10
