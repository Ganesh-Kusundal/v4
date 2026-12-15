"""Route caches are bounded, shared across identical requests, and never cache failures."""

from __future__ import annotations

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_application.desk.indicators import Bar
from tradex_interfaces.routes import chart, lake_query, market_overview


def test_lake_cache_copies_results_skips_failures_and_is_bounded() -> None:
    calls: list[int] = []

    def ok() -> dict:
        calls.append(1)
        return {"ok": True, "rows": [1]}

    first = lake_query._cached_lake_call(("ok",), ok)
    first["extra"] = 2
    second = lake_query._cached_lake_call(("ok",), ok)
    assert len(calls) == 1
    assert second == {"ok": True, "rows": [1]}

    failures: list[int] = []

    def bad() -> dict:
        failures.append(1)
        return {"ok": False, "error": "boom"}

    lake_query._cached_lake_call(("bad",), bad)
    lake_query._cached_lake_call(("bad",), bad)
    assert len(failures) == 2

    for i in range(lake_query._LAKE_CACHE_MAXSIZE + 50):
        lake_query._cached_lake_call(("many", i), ok)
    assert len(lake_query._lake_result_cache._entries) <= lake_query._LAKE_CACHE_MAXSIZE
    assert lake_query._lake_flights.entries == {}

    lake_query._invalidate_lake_cache()
    assert lake_query._lake_result_cache._entries == {}


def test_lake_cache_expired_entry_is_recomputed() -> None:
    calls: list[int] = []

    def fn() -> dict:
        calls.append(1)
        return {"ok": True, "n": len(calls)}

    lake_query._cached_lake_call(("ttl",), fn, ttl_seconds=-1)
    lake_query._cached_lake_call(("ttl",), fn, ttl_seconds=-1)
    assert len(calls) == 2


def test_chart_symbols_cache_hits_and_preserves_wire_shape(monkeypatch) -> None:
    class Store:
        def __init__(self) -> None:
            self.symbol_reads = 0

        def symbols(self) -> list[str]:
            self.symbol_reads += 1
            return ["ACME", "OTHER"]

        def read(self, *, symbols: list[str]) -> pd.DataFrame:
            return pd.DataFrame(
                [
                    {"symbol": "ACME", "exchange": "BSE"},
                    {"symbol": "ACME", "exchange": "NFO"},
                ]
            )

    store = Store()
    monkeypatch.setattr(chart, "_get_store", lambda _base: store)
    app = FastAPI()
    app.include_router(chart.create_chart_router(None))
    client = TestClient(app)

    first = client.get("/api/charts/symbols", params={"q": "ac", "source": "datalake"})
    second = client.get("/api/charts/symbols", params={"q": " AC ", "source": "datalake"})
    assert first.status_code == 200
    assert second.json() == first.json()
    assert store.symbol_reads == 1
    assert first.json() == {
        "schema_version": "1.0.0",
        "symbols": [
            {"symbol": "ACME", "exchange": "BSE"},
            {"symbol": "ACME", "exchange": "NFO"},
        ],
        "source": "datalake",
    }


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
