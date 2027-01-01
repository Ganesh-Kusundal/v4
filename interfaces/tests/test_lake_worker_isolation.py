"""Out-of-process LakeComputePort isolation, timeout recovery, and cache seam tests."""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Any

from duck_analytics.testing import DAYS, make_bars, write_partition
from fastapi.testclient import TestClient
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.lake import store
from tradex_interfaces.lake.worker import InProcessLakeAdapter, SubprocessLakeAdapter


def test_subprocess_adapter_runs_op_in_separate_pid(tmp_path, monkeypatch) -> None:
    write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", DAYS[0]))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    adapter = SubprocessLakeAdapter()
    try:
        ping = adapter.call("ping", {}, timeout_s=15.0)
        assert ping["ok"] is True, ping
        assert isinstance(ping["pid"], int)
        assert ping["pid"] != os.getpid()

        symbols = adapter.call("symbols", {}, timeout_s=15.0)
        assert symbols["ok"] is True, symbols
        assert symbols["symbols"] == ["TCS"]
        assert symbols["count"] == 1
    finally:
        adapter.close()


def test_subprocess_adapter_times_out_and_restarts_cleanly(tmp_path, monkeypatch) -> None:
    write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", DAYS[0]))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    adapter = SubprocessLakeAdapter()
    try:
        first = adapter.call("ping", {}, timeout_s=15.0)
        assert first["ok"] is True, first
        first_pid = first["pid"]
        assert first_pid != os.getpid()

        slow_sql = (
            "WITH RECURSIVE t(n) AS ("
            "SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 200000000"
            ") SELECT count(*) FROM t"
        )
        timed_out = adapter.call("query", {"sql": slow_sql, "limit": 10}, timeout_s=0.3)
        assert timed_out["ok"] is False, timed_out
        assert timed_out["error"] == "query_timeout", timed_out
        assert "timed out" in timed_out["detail"].lower()

        second = adapter.call("ping", {}, timeout_s=15.0)
        assert second["ok"] is True, second
        assert second["pid"] != os.getpid()
        assert second["pid"] != first_pid
    finally:
        adapter.close()


def test_cached_lake_call_hits_cache_without_calling_port_again() -> None:
    class _SpyPort:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def call(
            self, op: str, payload: dict[str, Any], *, timeout_s: float = 65.0
        ) -> dict[str, Any]:
            self.calls.append((op, dict(payload)))
            return {
                "ok": True,
                "source": "datalake",
                "dma": payload["dma"],
                "universe_count": 100,
                "data_max_date": "2026-08-12",
                "latest_breadth_date": "2026-08-12",
                "expected_last_closed_date": "2026-08-12",
                "has_gap": False,
                "rows": [],
            }

        def close(self) -> None:
            pass

    spy = _SpyPort()
    store.invalidate_lake_cache()
    store.set_lake_port(spy)
    try:
        client = TestClient(create_app(session=None))
        first = client.post("/api/lake/breadth", json={"dma": 50, "days": 10})
        second = client.post("/api/lake/breadth", json={"dma": 50, "days": 10})

        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert second.json() == first.json()
        assert len(spy.calls) == 1
        assert spy.calls[0] == ("breadth", {"dma": 50, "days": 10})
    finally:
        store.invalidate_lake_cache()
        store.set_lake_port(InProcessLakeAdapter())


def test_bars_route_serializes_request_cleanly_over_subprocess(tmp_path, monkeypatch) -> None:
    for day in DAYS:
        write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", day))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    adapter = SubprocessLakeAdapter()
    store.invalidate_lake_cache()
    store.set_lake_port(adapter)
    try:
        client = TestClient(create_app(session=None))
        resp = client.post(
            "/api/lake/bars",
            json={
                "timeframe": "1d",
                "start": "2026-08-05",
                "end": "2026-08-12",
                "symbols": ["TCS"],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["row_count"] == len(DAYS)
    finally:
        store.invalidate_lake_cache()
        adapter.close()
        store.set_lake_port(InProcessLakeAdapter())


def test_lifespan_closes_lake_port_and_restores_in_process() -> None:
    class _ClosablePort:
        def __init__(self) -> None:
            self.closed = False

        def call(
            self, op: str, payload: dict[str, Any], *, timeout_s: float = 65.0
        ) -> dict[str, Any]:
            return {"ok": True}

        def close(self) -> None:
            self.closed = True

    spy = _ClosablePort()
    store.set_lake_port(spy)
    try:
        with TestClient(create_app(session=None)):
            pass
        assert spy.closed is True
        assert isinstance(store.get_lake_port(), InProcessLakeAdapter)
    finally:
        store.set_lake_port(InProcessLakeAdapter())


def test_subprocess_adapter_propagates_post_spawn_datalake_root(tmp_path, monkeypatch) -> None:
    lake_a = tmp_path / "lake_a"
    lake_b = tmp_path / "lake_b"
    write_partition(lake_a / "ohlcv", "TCS", make_bars("TCS", DAYS[0]))
    write_partition(lake_b / "ohlcv", "INFY", make_bars("INFY", DAYS[0]))

    adapter = SubprocessLakeAdapter()
    try:
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(lake_a))
        first_ping = adapter.call("ping", {}, timeout_s=15.0)
        first_symbols = adapter.call("symbols", {}, timeout_s=15.0)
        assert first_symbols["ok"] is True, first_symbols
        assert first_symbols["symbols"] == ["TCS"]

        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(lake_b))
        second_ping = adapter.call("ping", {}, timeout_s=15.0)
        second_symbols = adapter.call("symbols", {}, timeout_s=15.0)
        assert second_ping["pid"] == first_ping["pid"]
        assert second_symbols["ok"] is True, second_symbols
        assert second_symbols["symbols"] == ["INFY"]
    finally:
        adapter.close()


def test_subprocess_adapter_close_unblocks_inflight_call_promptly(tmp_path, monkeypatch) -> None:
    write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", DAYS[0]))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    slow_sql = (
        "WITH RECURSIVE t(n) AS ("
        "SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 200000000"
        ") SELECT count(*) FROM t"
    )
    adapter = SubprocessLakeAdapter()
    started = threading.Event()
    outcome: dict[str, Any] = {}

    def _run_slow() -> None:
        started.set()
        outcome["result"] = adapter.call("query", {"sql": slow_sql, "limit": 10}, timeout_s=30.0)

    try:
        assert adapter.call("ping", {}, timeout_s=15.0)["ok"] is True
        worker = threading.Thread(target=_run_slow, daemon=True)
        worker.start()
        assert started.wait(timeout=2.0)
        time.sleep(0.2)

        t0 = time.monotonic()
        adapter.close()
        close_elapsed = time.monotonic() - t0
        assert close_elapsed < 1.0, f"close() blocked for {close_elapsed:.2f}s"

        worker.join(timeout=2.0)
        assert not worker.is_alive(), "in-flight call thread stayed blocked after close()"
        assert outcome["result"]["ok"] is False
        assert outcome["result"]["error"] == "query_failed"
        assert "closed" in outcome["result"]["detail"].lower()

        after = adapter.call("ping", {}, timeout_s=5.0)
        assert after["ok"] is False
        assert after["error"] == "query_failed"
        assert "closed" in after["detail"].lower()
    finally:
        adapter.close()


def test_subprocess_adapter_recovers_after_worker_sigkill(tmp_path, monkeypatch) -> None:
    write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", DAYS[0]))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))

    slow_sql = (
        "WITH RECURSIVE t(n) AS ("
        "SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 200000000"
        ") SELECT count(*) FROM t"
    )
    adapter = SubprocessLakeAdapter()
    try:
        first = adapter.call("ping", {}, timeout_s=15.0)
        assert first["ok"] is True, first
        first_pid = first["pid"]

        # Mid-flight SIGKILL returns query_failed instead of raising or hanging.
        started = threading.Event()
        outcome: dict[str, Any] = {}

        def _run_slow() -> None:
            started.set()
            outcome["result"] = adapter.call(
                "query", {"sql": slow_sql, "limit": 10}, timeout_s=15.0
            )

        t = threading.Thread(target=_run_slow, daemon=True)
        t.start()
        assert started.wait(timeout=2.0)
        time.sleep(0.2)
        os.kill(first_pid, signal.SIGKILL)
        t.join(timeout=3.0)
        assert not t.is_alive(), "call thread hung after worker SIGKILL"
        assert outcome["result"]["ok"] is False
        assert outcome["result"]["error"] == "query_failed"

        second = adapter.call("ping", {}, timeout_s=15.0)
        assert second["ok"] is True, second
        assert second["pid"] != os.getpid()
        assert second["pid"] != first_pid
    finally:
        adapter.close()


def test_breadth_cache_hit_does_not_stall_behind_blocked_lake_pool() -> None:
    both_blocked = threading.Event()
    release_block = threading.Event()
    blocked_lock = threading.Lock()
    blocked_count = 0

    class _BlockingMissPort:
        def call(
            self, op: str, payload: dict[str, Any], *, timeout_s: float = 65.0
        ) -> dict[str, Any]:
            nonlocal blocked_count
            if payload.get("dma") in (20, 30):
                with blocked_lock:
                    blocked_count += 1
                    if blocked_count == 2:
                        both_blocked.set()
                release_block.wait(timeout=5.0)
            return {
                "ok": True,
                "source": "datalake",
                "dma": payload["dma"],
                "universe_count": 100,
                "data_max_date": "2026-08-12",
                "latest_breadth_date": "2026-08-12",
                "expected_last_closed_date": "2026-08-12",
                "has_gap": False,
                "rows": [],
            }

        def close(self) -> None:
            pass

    store.invalidate_lake_cache()
    store.set_lake_port(_BlockingMissPort())
    client = TestClient(create_app(session=None))
    miss_threads: list[threading.Thread] = []
    try:
        # Warm dma=50 cache entry.
        warm = client.post("/api/lake/breadth", json={"dma": 50, "days": 10})
        assert warm.status_code == 200, warm.text

        # Occupy both lake-query worker slots with slow misses.
        for dma in (20, 30):
            t = threading.Thread(
                target=lambda d=dma: client.post("/api/lake/breadth", json={"dma": d, "days": 10}),
                daemon=True,
            )
            t.start()
            miss_threads.append(t)
        assert both_blocked.wait(timeout=2.0), "expected both lake-query workers to be blocked"

        t0 = time.monotonic()
        hit = client.post("/api/lake/breadth", json={"dma": 50, "days": 10})
        elapsed = time.monotonic() - t0
        assert hit.status_code == 200, hit.text
        assert hit.json() == warm.json()
        assert elapsed < 0.5, f"cache hit stalled behind blocked pool ({elapsed:.2f}s)"
    finally:
        release_block.set()
        for t in miss_threads:
            t.join(timeout=3.0)
        store.invalidate_lake_cache()
        store.set_lake_port(InProcessLakeAdapter())
