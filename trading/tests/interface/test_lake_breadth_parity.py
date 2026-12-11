"""Core route vs captured-golden parity for market breadth (spec 0007 P1 slice 2).

Payloads were captured from the bridge ``cmd_market_breadth`` under this
exact fixture (``golden/breadth.json``, dates normalized to ``<TODAY>``)
before the bridge was deleted. Equality is exact dict equality: the core
handler must mirror the bridge payload verbatim. Seed dates derive from
today so the recent-month window always sees the fixture.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb
import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import lake_query as lake_route  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_golden(name: str) -> dict:
    """Load a captured bridge payload, denormalizing the date placeholder."""
    path = Path(__file__).resolve().parent / "golden" / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    today = date.today().isoformat()

    def restore(value):
        if isinstance(value, dict):
            return {k: restore(v) for k, v in value.items()}
        if isinstance(value, list):
            return [restore(v) for v in value]
        if isinstance(value, str):
            return value.replace("<TODAY>", today)
        return value

    return restore(data)


def _seed_lake(tmp_path: Path) -> tuple[Path, str]:
    """Seed 60 symbols x 70 sessions ending today so dma=5/days=1 is in-window."""
    data_root = tmp_path / "data"
    ohlcv = data_root / "ohlcv"
    end = date.today()
    start = end - timedelta(days=69)
    session_dates = [start + timedelta(days=i) for i in range(70)]
    for s in range(60):
        symbol = f"S{s:03d}"
        rows = []
        for i, session_date in enumerate(session_dates):
            close = 100.0 + s + i * (0.5 if s % 2 == 0 else -0.25)
            rows.append(
                (
                    symbol,
                    datetime.combine(session_date, time(9, 15)),
                    close,
                    close,
                    close,
                    close,
                    1000,
                    session_date.year,
                    session_date.month,
                )
            )
        symbol_dir = ohlcv / f"symbol={symbol}"
        for year in {d.year for d in session_dates}:
            for month in {d.month for d in session_dates if d.year == year}:
                month_rows = [r for r in rows if r[0] == symbol and r[7] == year and r[8] == month]
                if not month_rows:
                    continue
                month_dir = symbol_dir / f"year={year}" / f"month={month:02d}"
                month_dir.mkdir(parents=True, exist_ok=True)
                con = duckdb.connect()
                try:
                    con.execute(
                        "CREATE TABLE bars (symbol VARCHAR, timestamp TIMESTAMP, "
                        "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, "
                        "volume BIGINT, year INTEGER, month INTEGER)"
                    )
                    con.executemany(
                        "INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        month_rows,
                    )
                    con.execute(
                        "COPY bars TO ? (FORMAT PARQUET)",
                        [str(month_dir / "bars.parquet")],
                    )
                finally:
                    con.close()
    return ohlcv, end.isoformat()


@pytest.fixture()
def _patched_lake(monkeypatch, tmp_path):
    ohlcv, expected_last = _seed_lake(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(data_root))
    monkeypatch.setattr(
        lake_route,
        "_gap_metadata",
        lambda _max_date_str: (expected_last, True),
        raising=False,
    )
    return ohlcv, expected_last


class TestLakeBreadthParity:
    def test_breadth_matches_golden_on_same_fixture(self, _patched_lake):
        _ohlcv, expected_last = _patched_lake
        golden = _load_golden("breadth")

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/breadth", json={"dma": 5, "days": 1}
        )
        route_body = resp.json()

        assert resp.status_code == 200
        assert route_body == golden["breadth"]
        assert route_body["ok"] is True
        assert route_body["dma"] == 5
        assert route_body["universe_count"] == 60
        assert route_body["has_gap"] is True
        assert route_body["expected_last_closed_date"] == expected_last
        assert route_body["rows"]
        row = route_body["rows"][0]
        for field in ("advances", "declines", "pct_above_dma", "total_symbols"):
            assert field in row

    def test_empty_lake_matches_golden(self, _patched_lake, monkeypatch, tmp_path):
        _ohlcv, _expected_last = _patched_lake
        golden = _load_golden("breadth")
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))

        resp = TestClient(create_app(session=None)).post(
            "/api/lake/breadth", json={"dma": 20, "days": 3}
        )
        route_body = resp.json()

        assert resp.status_code == 404
        assert route_body == golden["empty"]
        assert route_body["ok"] is False
        assert route_body["error"] == "empty_datalake"
        assert route_body["rows"] == []
