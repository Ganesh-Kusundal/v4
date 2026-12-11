"""Core simulate route contract (spec 0007 P2 Task 2).

Seeds the shared simulator fixture into a temp hive lake, then asserts the
route payload equals the TS-captured golden for the default case, plus
the validation and short-window error surfaces the BFF maps to 400s.
"""

from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path

import duckdb
import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402

HERE = Path(__file__).resolve().parent


def _seed_fixture_lake(tmp_path: Path) -> Path:
    fixture = json.loads((HERE / "golden" / "simulate_fixture.json").read_text())
    ohlcv = tmp_path / "data" / "ohlcv"
    symbol = "FIXTURE"
    rows = []
    for bar in fixture["bars"]:
        day = datetime.strptime(bar["time"], "%Y-%m-%d").date()
        ts = datetime.combine(day, time(9, 15))
        rows.append(
            (
                symbol,
                ts,
                bar["open"],
                bar["high"],
                bar["low"],
                bar["close"],
                1000,
                day.year,
                day.month,
            )
        )
    by_month: dict[tuple[int, int], list[tuple]] = {}
    for row in rows:
        by_month.setdefault((row[7], row[8]), []).append(row)
    for (year, month), month_rows in sorted(by_month.items()):
        month_dir = ohlcv / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}"
        month_dir.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TABLE bars (symbol VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, "
                "volume BIGINT, year INTEGER, month INTEGER)"
            )
            con.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", month_rows)
            con.execute("COPY bars TO ? (FORMAT PARQUET)", [str(month_dir / "data.parquet")])
        finally:
            con.close()
    return tmp_path / "data"


@pytest.fixture()
def _lake(monkeypatch, tmp_path):
    data_root = _seed_fixture_lake(tmp_path)
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(data_root))
    return data_root


def _client() -> TestClient:
    return TestClient(create_app(session=None))


class TestLakeSimulateRoute:
    def test_default_case_matches_golden(self, _lake):
        golden = json.loads((HERE / "golden" / "simulate.json").read_text())["sma_default"]

        resp = _client().post(
            "/api/lake/simulate",
            json={"symbol": "FIXTURE.NS", "strategy": "sma_crossover"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["source"] == "datalake"
        assert body["via"] == "core"
        assert body["metrics"] == golden["metrics"]
        assert body["equity_curve"] == golden["equity_curve"]
        assert body["trades"] == golden["trades"]
        assert body["monthly_returns"] == golden["monthly_returns"]
        assert body["start_date"] == golden["start_date"]
        assert body["end_date"] == golden["end_date"]
        assert body["trading_days"] == golden["trading_days"]
        assert body["params"]["strategy"] == "sma_crossover"
        assert body["params"]["fast_period"] == 15
        assert body["params"]["slow_period"] == 45

    def test_unknown_symbol_is_unavailable(self, _lake):
        resp = _client().post("/api/lake/simulate", json={"symbol": "NOPE.NS"})
        assert resp.status_code == 404
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "lake_unavailable"

    def test_inverted_dates_are_400(self, _lake):
        resp = _client().post(
            "/api/lake/simulate",
            json={"symbol": "FIXTURE.NS", "start_date": "2026-05-01", "end_date": "2026-01-01"},
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["message"] == "Start date must be earlier than end date."

    def test_date_range_window_matches_pure_simulate(self, _lake):
        from tradex_interfaces.routes.lake_simulator import simulate

        fixture = json.loads((HERE / "golden" / "simulate_fixture.json").read_text())
        bars = [dict(b, volume=1000) for b in fixture["bars"]]
        in_window = [b for b in bars if "2026-03-02" <= b["time"] <= "2026-04-30"]
        params = dict(fixture["cases"]["sma_default"])
        params["symbol"] = "FIXTURE.NS"
        expected = simulate(in_window, params)

        resp = _client().post(
            "/api/lake/simulate",
            json={
                "symbol": "FIXTURE.NS",
                "strategy": "sma_crossover",
                "start_date": "2026-03-02",
                "end_date": "2026-04-30",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["metrics"] == expected["metrics"]
        assert body["trading_days"] == expected["trading_days"]
        assert body["start_date"] == "2026-03-02"
        assert body["end_date"] == "2026-04-30"
