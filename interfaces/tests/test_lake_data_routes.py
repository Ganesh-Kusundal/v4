"""The plain data routes over the lake: schema, symbols, date range, bars.

Runs against a real (temporary) parquet lake, not a fake service, so the SQL,
the partition scoping and the response shapes are all exercised.
"""

from __future__ import annotations

import pytest
from duck_analytics.testing import DAYS, make_bars, write_partition
from fastapi.testclient import TestClient
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes import lake_query as lake_route


@pytest.fixture()
def client(tmp_path, monkeypatch):
    for day in DAYS:  # six sessions in August 2026, 30 one-minute bars each
        write_partition(tmp_path / "ohlcv", "RELIANCE", make_bars("RELIANCE", day))
        write_partition(tmp_path / "ohlcv", "TCS", make_bars("TCS", day))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    lake_route._lake_result_cache.clear()
    return TestClient(create_app(session=None))


def test_symbols_lists_what_the_lake_holds(client):
    body = client.get("/api/lake/symbols").json()
    assert body["ok"] is True
    assert body["symbols"] == ["RELIANCE", "TCS"]
    assert body["count"] == 2


def test_schema_names_the_columns_and_refuses_an_unknown_view(client):
    body = client.get("/api/lake/schema").json()
    names = {c["name"] for c in body["columns"]}
    assert {"symbol", "timestamp", "open", "high", "low", "close", "volume"} <= names
    assert client.get("/api/lake/schema", params={"view": "pg_tables"}).status_code == 422


def test_date_range_for_a_symbol_and_404_for_one_the_lake_lacks(client):
    body = client.get("/api/lake/date-range/tcs").json()  # case-insensitive
    assert body["symbol"] == "TCS"
    assert body["start"].startswith("2026-08-05") and body["end"].startswith("2026-08-12")
    resp = client.get("/api/lake/date-range/NOPE")
    assert resp.status_code == 404, resp.text
    assert resp.json()["error"] == "no_matching_existing_symbols"
    assert client.get("/api/lake/date-range/..%2F..%2Fetc").status_code == 404
    assert client.get("/api/lake/date-range/sym*").status_code == 404


def test_bars_rolls_one_minute_bars_up_to_the_asked_timeframe(client):
    resp = client.post(
        "/api/lake/bars",
        json={"timeframe": "1d", "start": "2026-08-05", "end": "2026-08-12", "symbols": ["tcs"]},
    )
    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert body["columns"][:2] == ["symbol", "bucket"]
    assert body["row_count"] == len(DAYS)  # one daily bar per session
    assert {row[0] for row in body["rows"]} == {"TCS"}
    assert all(row[body["columns"].index("n_bars")] == 30 for row in body["rows"])

    five = client.post(
        "/api/lake/bars",
        json={"timeframe": "5m", "start": "2026-08-05", "end": "2026-08-05",
              "symbols": ["TCS", "RELIANCE"]},
    ).json()
    assert five["row_count"] == 12  # 30 minutes -> six 5-minute bars, two symbols


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"timeframe": "7m", "start": "2026-08-05", "end": "2026-08-06", "symbols": ["TCS"]}, 422),
        ({"timeframe": "1d", "start": "2026-08-06", "end": "2026-08-05", "symbols": ["TCS"]}, 422),
        ({"timeframe": "1d", "start": "x' OR '1'='1", "end": "2026-08-06", "symbols": ["T"]}, 422),
        ({"timeframe": "1d", "start": "2026-08-05", "end": "2026-08-06", "symbols": []}, 422),
        ({"timeframe": "1d", "start": "2026-08-05", "end": "2026-08-06", "symbols": ["../x"]}, 404),
        ({"timeframe": "1d", "start": "2026-08-05", "end": "2026-08-06", "symbols": ["NOPE"]}, 404),
    ],
)
def test_bars_refuses_bad_requests_as_the_callers_error(client, payload, status):
    resp = client.post("/api/lake/bars", json=payload)
    assert resp.status_code == status, resp.text
    assert resp.json()["ok"] is False
