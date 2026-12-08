"""Route-vs-bridge parity for lake candles (spec 0007 P1 slice 5).

Both transports share one temporary hive lake: bridge ``PROJECT_ROOT`` and
core ``TRADEX_DATALAKE_ROOT`` aligned to the same temp ``data`` root, dates
relative to today, one identical ``_gap_metadata`` patch (unused by the
candles handler, kept aligned for fixture symmetry), and a SHA256
fingerprint over the seeded parquet bytes. Bucket origin finding: at HEAD
the bridge SQL anchors intraday buckets at ``1970-01-01 09:15:00``, which
matches the domain grid in ``duck_analytics.resample.SESSION_OPEN_ORIGIN``
(Inc4b harmonization already landed in the bridge). This port copies that
origin verbatim; no semantic change. Equality is exact dict equality.
Daily candles go through the guardrailed QueryService on both sides, so
the fixture must use ``data.parquet`` partition filenames.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb
import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
SESSIONS = 90


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "duckdb_bridge", REPO_ROOT / "scripts" / "duckdb_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("duckdb_bridge", module)
    spec.loader.exec_module(module)
    return module


def _seed_symbol(
    ohlcv: Path,
    symbol: str,
    start: date,
    sessions: int,
    *,
    base_price: float,
    drift: float,
) -> None:
    rows = []
    for d in range(sessions):
        session_date = start + timedelta(days=d)
        close = base_price + d * drift
        for hhmm in ((9, 15), (9, 22), (9, 37), (10, 0)):
            ts = datetime.combine(session_date, time(*hhmm))
            rows.append(
                (
                    symbol,
                    ts,
                    close,
                    close + 0.5,
                    close - 0.5,
                    close,
                    1000 + d,
                    session_date.year,
                    session_date.month,
                )
            )
    symbol_dir = ohlcv / f"symbol={symbol}"
    by_month: dict[tuple[int, int], list[tuple]] = {}
    for row in rows:
        by_month.setdefault((row[7], row[8]), []).append(row)
    for (year, month), month_rows in sorted(by_month.items()):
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
                "INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", month_rows
            )
            con.execute(
                "COPY bars TO ? (FORMAT PARQUET)",
                [str(month_dir / "data.parquet")],
            )
        finally:
            con.close()


def _lake_fingerprint(ohlcv: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(ohlcv.rglob("*.parquet")):
        digest.update(path.relative_to(ohlcv).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


@pytest.fixture()
def _patched_lake(monkeypatch, tmp_path):
    bridge = _load_bridge()
    ohlcv = tmp_path / "data" / "ohlcv"
    end = date.today()
    start = end - timedelta(days=SESSIONS - 1)
    _seed_symbol(ohlcv, "TCS", start, SESSIONS, base_price=100.0, drift=0.37)
    fingerprint = _lake_fingerprint(ohlcv)
    assert len(fingerprint) == 64
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(bridge, "PROJECT_ROOT", tmp_path)
    return bridge, ohlcv, fingerprint, end.isoformat()


def _assert_parity(client, bridge, payload: dict) -> dict:
    resp = client.post("/api/lake/candles", json=payload)
    route_body = resp.json()
    bridge_body = bridge.cmd_get_candles(payload)
    assert resp.status_code == 200
    assert route_body == bridge_body
    return route_body


class TestLakeCandlesParity:
    @pytest.mark.parametrize("interval", ["1m", "5m", "15m"])
    def test_intraday_intervals_match_bridge(self, _patched_lake, interval):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "NSE:TCS.NS", "days": 2, "interval": interval},
        )
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["symbol"] == "TCS"
        assert body["interval"] == interval
        assert body["bars"]
        # Bucket labels floor from the 09:15 session-open origin, so every
        # minute component aligns to the interval grid past 09:15.
        for bar in body["bars"]:
            minute = int(bar["time"][-2:])
            assert (minute - 15) % {"1m": 1, "5m": 5, "15m": 15}[interval] == 0

    def test_daily_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, expected_last = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "TCS", "days": 10, "interval": "1d"},
        )
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["interval"] == "1d"
        assert body["bars"]
        assert body["bars"][-1]["time"] == expected_last
        assert all(len(bar["time"]) == 10 for bar in body["bars"])

    def test_other_interval_forced_daily_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "BSE:TCS.BO", "days": 5, "interval": "1h"},
        )
        assert body["interval"] == "1d"
        assert body["bars"]

    @pytest.mark.parametrize(
        "payload",
        [
            {"symbol": "bad symbol!", "days": 5, "interval": "5m"},
            {"symbol": "", "days": 5, "interval": "1d"},
            {"symbol": "NSE:NOPE", "days": 5, "interval": "15m"},
            {"symbol": "IDX:ZZZZ", "days": 5, "interval": "1d"},
        ],
    )
    def test_unavailable_shapes_match_bridge(self, _patched_lake, payload):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)), bridge, payload
        )
        assert body["ok"] is True
        assert body["source"] == "unavailable"
        assert body["bars"] == []

    def test_intraday_clamp_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "TCS", "days": 9999, "interval": "5m"},
        )
        assert body["ok"] is True
        # days clamped to 30, bars capped at min(1500, 30 * 75) = 1500.
        assert len(body["bars"]) <= 1500

    def test_daily_clamp_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "TCS", "days": 99999, "interval": "1d"},
        )
        assert body["ok"] is True
        assert len(body["bars"]) <= 500

    def test_empty_lake_matches_bridge(self, _patched_lake, monkeypatch, tmp_path):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))
        monkeypatch.setattr(bridge, "PROJECT_ROOT", empty_root)
        body = _assert_parity(
            TestClient(create_app(session=None)),
            bridge,
            {"symbol": "TCS", "days": 5, "interval": "1m"},
        )
        assert body["ok"] is True
        assert body["source"] == "unavailable"
        assert body["bars"] == []
