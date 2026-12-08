"""Route-vs-bridge parity for the intraday screener family (spec 0007 P1 slice 4).

Both transports share one temporary hive lake: bridge ``PROJECT_ROOT`` and
core ``TRADEX_DATALAKE_ROOT`` aligned to the same temp ``data`` root, dates
relative to today (90 sessions ending today, so the recent-month windows
and 13-month 52-week pass see the fixture), one identical
``_gap_metadata`` patch, and a SHA256 fingerprint over the seeded parquet
bytes. The fixture seeds 32 symbols (at least 25 for the backtest coverage
gate) with distinct scores and multi-bar sessions so scan-window picks are
deterministic. ``cmd_intraday_screener`` does not use the shared
``_build_intraday_screener_ctes`` builder; run/backtest do. Equality is
exact dict equality per command with no excluded fields.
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
from tradex_interfaces.routes import lake_query as lake_route  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
SESSIONS = 90
SYMBOLS = 32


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
    volume: int,
    today_bump: float = 0.0,
) -> None:
    rows = []
    for d in range(sessions):
        session_date = start + timedelta(days=d)
        close = base_price + d * drift
        # Vary the second bar by day parity so scan-window volumes differ
        # per session, and scale by symbol so rel_vol is distinct per
        # symbol-day (exact 1.0 ties flip rank order across transports).
        second_volume = volume + (d % 5) * 7919 + (int(symbol[1:]) % 7) * 104729
        for minute in (0, 30):
            ts = datetime.combine(session_date, time(9, 15 + minute))
            bar_close = close if minute == 0 else close + (d + 1) * 0.01
            if d == sessions - 1:
                bar_close += today_bump
            elif minute == 30:
                # Distinct pre_ret per symbol-day so the secondary rank key
                # separates symbols whose rounded rel_vol ties.
                bar_close += ((int(symbol[1:]) * 37 + d * 11) % 13) * 0.11
            rows.append(
                (
                    symbol,
                    ts,
                    close,
                    bar_close + 0.5,
                    bar_close - 0.5,
                    bar_close,
                    volume if minute == 0 else second_volume,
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


def _seed_lake(tmp_path: Path) -> tuple[Path, str, str]:
    ohlcv = tmp_path / "data" / "ohlcv"
    end = date.today()
    start = end - timedelta(days=SESSIONS - 1)
    for s in range(SYMBOLS):
        # Distinct day changes keep rank_score ties from flipping LIMIT
        # membership across transports; volumes also distinct per symbol.
        _seed_symbol(
            ohlcv,
            f"S{s:03d}",
            start,
            SESSIONS,
            base_price=100.0 + s,
            drift=0.40 - s * 0.017,
            volume=60_000 + s * 7919,
            today_bump=(SYMBOLS - s) * 0.37 + s * s * 0.001,
        )
    return ohlcv, _lake_fingerprint(ohlcv), end.isoformat()


@pytest.fixture()
def _patched_lake(monkeypatch, tmp_path):
    bridge = _load_bridge()
    ohlcv, fingerprint, expected_last = _seed_lake(tmp_path)
    assert len(fingerprint) == 64
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(bridge, "PROJECT_ROOT", tmp_path)

    def fake_gap_metadata(max_date_str):
        return expected_last, max_date_str is None or max_date_str < expected_last

    monkeypatch.setattr(bridge, "_gap_metadata", fake_gap_metadata, raising=False)
    monkeypatch.setattr(lake_route, "_gap_metadata", fake_gap_metadata, raising=False)
    return bridge, ohlcv, fingerprint, expected_last


def _route(client, path: str, payload: dict) -> dict:
    resp = client.post(path, json=payload)
    assert resp.status_code == 200
    return resp.json()


class TestLakeIntradayScreenerParity:
    def test_intraday_screener_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, expected_last = _patched_lake
        payload = {"limit": 10, "min_price": 20, "min_avg_volume": 50_000}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener",
            payload,
        )
        bridge_body = bridge.cmd_intraday_screener(payload)
        assert route_body == bridge_body
        assert route_body["ok"] is True
        assert route_body["universe_count"] == SYMBOLS
        assert route_body["data_max_date"] == expected_last
        assert route_body["expected_last_closed_date"] == expected_last
        assert route_body["rows"]
        row = route_body["rows"][0]
        for field in (
            "symbol",
            "last_date",
            "last_close",
            "day_change_pct",
            "avg_daily_volume",
            "atr14",
            "high_52w",
            "low_52w",
            "near_52w_extreme",
        ):
            assert field in row

    def test_intraday_screener_empty_matches_bridge(self, _patched_lake, monkeypatch, tmp_path):
        bridge, _ohlcv, _fp, expected_last = _patched_lake
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))
        monkeypatch.setattr(bridge, "PROJECT_ROOT", empty_root)
        payload = {"limit": 10, "min_price": 20, "min_avg_volume": 50_000}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener",
            payload,
        )
        assert route_body == bridge.cmd_intraday_screener(payload)
        assert route_body["ok"] is False
        assert route_body["error"] == "empty_datalake"
        assert route_body["data_max_date"] is None
        assert route_body["expected_last_closed_date"] == expected_last
        assert route_body["has_gap"] is True
        assert route_body["rows"] == []


class TestLakeRunIntradayScreenerParity:
    def test_run_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, expected_last = _patched_lake
        payload = {"scan_time": "09:45", "max_picks": 5, "min_price": 50}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/run",
            payload,
        )
        assert route_body == bridge.cmd_run_intraday_screener(payload)
        assert route_body["ok"] is True
        assert route_body["as_of_date"] == expected_last
        assert route_body["expected_last_closed_date"] == expected_last
        assert route_body["rows"]

    def test_run_empty_shape_is_minimal_and_matches(self, _patched_lake, monkeypatch, tmp_path):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))
        monkeypatch.setattr(bridge, "PROJECT_ROOT", empty_root)
        payload = {"scan_time": "09:45", "max_picks": 5, "min_price": 50}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/run",
            payload,
        )
        assert route_body == bridge.cmd_run_intraday_screener(payload)
        assert route_body == {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": 0,
            "rows": [],
        }


class TestLakeBacktestIntradayScreenerParity:
    def test_backtest_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, expected_last = _patched_lake
        payload = {
            "scan_time": "09:45",
            "entry_time": "09:45",
            "exit_time": "15:15",
            "lookback_days": 10,
            "top_k_per_day": 3,
            "min_price": 50,
            "vol_lookback_days": 5,
        }
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/backtest",
            payload,
        )
        assert route_body == bridge.cmd_backtest_intraday_screener(payload)
        assert route_body["ok"] is True
        assert route_body["expected_last_closed_date"] == expected_last
        assert route_body["period"]["trading_days_evaluated"] >= 1
        assert route_body["metrics"]["trade_count"] >= 1

    def test_look_ahead_bias_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        payload = {"scan_time": "09:50", "entry_time": "09:45", "exit_time": "15:15"}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/backtest",
            payload,
        )
        assert route_body == bridge.cmd_backtest_intraday_screener(payload)
        assert route_body["error"] == "look_ahead_bias"

    def test_invalid_window_matches_bridge(self, _patched_lake):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        payload = {"scan_time": "09:45", "entry_time": "15:15", "exit_time": "09:50"}
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/backtest",
            payload,
        )
        assert route_body == bridge.cmd_backtest_intraday_screener(payload)
        assert route_body["error"] == "invalid_window"

    def test_backtest_empty_shape_matches_bridge(self, _patched_lake, monkeypatch, tmp_path):
        bridge, _ohlcv, _fp, _expected = _patched_lake
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(empty_root / "data"))
        monkeypatch.setattr(bridge, "PROJECT_ROOT", empty_root)
        payload = {
            "scan_time": "09:45",
            "entry_time": "09:50",
            "exit_time": "15:15",
            "lookback_days": 10,
            "top_k_per_day": 3,
            "min_price": 50,
        }
        route_body = _route(
            TestClient(create_app(session=None)),
            "/api/lake/intraday-screener/backtest",
            payload,
        )
        assert route_body == bridge.cmd_backtest_intraday_screener(payload)
        assert route_body == {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": 0,
        }
