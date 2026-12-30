"""Route caches are bounded, shared across identical requests, and never cache failures."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_application.desk.indicators import Bar
from tradex_interfaces.lake import intraday
from tradex_interfaces.lake import store as lake_store
from tradex_interfaces.routes import lake_query, market_overview


def test_lake_cache_copies_results_skips_failures_and_is_bounded() -> None:
    calls: list[int] = []

    def ok() -> dict:
        calls.append(1)
        return {"ok": True, "rows": [1]}

    first = lake_store.cached_lake_call(("ok",), ok)
    first["extra"] = 2
    second = lake_store.cached_lake_call(("ok",), ok)
    assert len(calls) == 1
    assert second == {"ok": True, "rows": [1]}

    failures: list[int] = []

    def bad() -> dict:
        failures.append(1)
        return {"ok": False, "error": "boom"}

    lake_store.cached_lake_call(("bad",), bad)
    lake_store.cached_lake_call(("bad",), bad)
    assert len(failures) == 2

    for i in range(lake_store.CACHE_MAXSIZE + 50):
        lake_store.cached_lake_call(("many", i), ok)
    assert len(lake_store.result_cache._entries) <= lake_store.CACHE_MAXSIZE
    assert lake_store.flights.entries == {}

    lake_store.invalidate_lake_cache()
    assert lake_store.result_cache._entries == {}


def test_lake_cache_expired_entry_is_recomputed() -> None:
    calls: list[int] = []

    def fn() -> dict:
        calls.append(1)
        return {"ok": True, "n": len(calls)}

    lake_store.cached_lake_call(("ttl",), fn, ttl_seconds=-1)
    lake_store.cached_lake_call(("ttl",), fn, ttl_seconds=-1)
    assert len(calls) == 2


def test_live_sync_write_does_not_make_the_next_reader_wait() -> None:
    """Live sync writes every few seconds; clearing here made every page load slow."""
    lake_store.invalidate_lake_cache()
    lake_store.cached_lake_call(("live",), lambda: {"ok": True, "n": 1})
    lake_store.mark_lake_cache_stale()

    release = threading.Event()

    def slow() -> dict:
        release.wait(5.0)
        return {"ok": True, "n": 2}

    try:
        assert lake_store.cached_lake_call(("live",), slow) == {"ok": True, "n": 1}
    finally:
        release.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if lake_store.cached_lake_call(("live",), slow)["n"] == 2:
            break
        time.sleep(0.001)
    assert lake_store.cached_lake_call(("live",), slow)["n"] == 2


def test_screener_cache_keeps_different_requests_apart(monkeypatch) -> None:
    calls: list[dict] = []

    def fake(limit, min_price, min_avg_volume, **kwargs) -> dict:
        calls.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(intraday, "run_intraday_screener", fake)
    lake_store.invalidate_lake_cache()
    for body in (
        {"symbols": ["AAA"]},
        {"symbols": ["BBB"]},
        {"symbols": ["BBB"], "order_by": "pace"},
        {"symbols": ["BBB", "BBB"], "order_by": "pace"},
    ):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        asyncio.run(
            lake_query.lake_intraday_screener(
                lake_query.LakeIntradayScreenerRequest(**body), request
            )
        )
    assert len(calls) == 3
    lake_store.invalidate_lake_cache()


def test_market_overview_cache_hits_per_range_and_market() -> None:
    calls: list[tuple[str, int]] = []

    def loader(symbol: str, days: int) -> tuple[list[Bar], str]:
        calls.append((symbol, days))
        if symbol in ("NIFTY", "BANKNIFTY", "^NSEI", "^BSESN", "^NSEBANK"):
            return [
                Bar(
                    time=f"2026-09-{day:02d}",
                    open=100.0 + day,
                    high=101.0 + day,
                    low=99.0 + day,
                    close=100.5 + day,
                    volume=1000.0,
                )
                for day in range(1, 31)
            ], "datalake"
        if symbol == "INDIAVIX":
            return [
                Bar(
                    time=f"2026-09-{day:02d}",
                    open=15.0,
                    high=16.0,
                    low=14.0,
                    close=15.5,
                    volume=1000.0,
                )
                for day in range(1, 31)
            ], "datalake"
        return [], "unavailable"

    app = FastAPI()
    app.include_router(market_overview.create_market_overview_router(loader=loader))
    client = TestClient(app)

    first = client.get("/api/market/overview", params={"range": "1M", "market": "IN"})
    assert first.status_code == 200, first.text
    after_first = len(calls)
    second = client.get("/api/market/overview", params={"range": "1M", "market": "IN"})
    assert second.status_code == 200
    assert len(calls) == after_first
    assert second.json() == first.json()

    client.get("/api/market/overview", params={"range": "3M", "market": "IN"})
    assert len(calls) > after_first

    market_overview.mark_overview_cache_stale()
    third = client.get("/api/market/overview", params={"range": "1M", "market": "IN"})
    assert third.json() == first.json()
